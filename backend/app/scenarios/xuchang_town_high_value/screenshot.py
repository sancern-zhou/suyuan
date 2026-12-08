"""用独立浏览器截取大屏全部站点小时地图，禁止复用 Agent 活动标签页。"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import structlog

from config.settings import settings
from app.utils.path_config import format_agent_path, get_data_registry

logger = structlog.get_logger()


def _hour_key(value: Any) -> str:
    return str(value or "").replace("T", " ")[:16]


CAPTURE_LAYERS = ["national", "townships", "shengkong", "office"]

# 截图页按小时口径读取快照里的这些图层；顺序与页面可见图层一致。
SNAPSHOT_DIR = "xuchang_screen_snapshot"
SNAPSHOT_FILE = "snapshot.json"
SNAPSHOT_LAYER_FIELDS = {
    "national": "national_hour",
    "townships": "townships_hour",
    "shengkong": "shengkong_hour",
    "office": "office_hour",
}


def _snapshot_layer_times() -> dict[str, str]:
    """读取大屏快照各图层的实际数据小时，供截图前核对。"""
    path = get_data_registry() / SNAPSHOT_DIR / SNAPSHOT_FILE
    try:
        snapshot = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    stations = snapshot.get("stations") or {}
    times: dict[str, str] = {}
    for layer, field in SNAPSHOT_LAYER_FIELDS.items():
        for item in stations.get(field) or []:
            value = item.get("data_time") or item.get("dataTime")
            if value:
                times[layer] = str(value)
                break
    return times


def current_layers(
    hour: datetime, requested: list[str], layer_times: dict[str, str]
) -> tuple[list[str], list[str]]:
    """返回（目标小时图层, 数据时间不匹配的图层），顺序保留调用方意图。"""
    target = _hour_key(hour)
    current: list[str] = []
    stale: list[str] = []
    for layer in requested:
        if layer not in SNAPSHOT_LAYER_FIELDS:
            continue
        if _hour_key(layer_times.get(layer)) == target:
            current.append(layer)
        else:
            stale.append(layer)
    return current, stale


def _wait_for_current_layers(
    hour: datetime, requested: list[str], wait_seconds: float, poll_seconds: float = 3.0
) -> tuple[list[str], list[str], dict[str, str]]:
    """等快照刷新到目标小时；省控补报在 :19 触发，等待 :19 快照落盘后截图。"""
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while True:
        layer_times = _snapshot_layer_times()
        current, stale = current_layers(hour, requested, layer_times)
        if not stale or time.monotonic() >= deadline:
            return current, stale, layer_times
        time.sleep(poll_seconds)


# 高德 JSAPI 2.0 的能力检测在 headless Linux 下会把地图降级为 2D 栅格渲染（pitch 失效、
# 小数 zoom 被吸附到整级导致市界裁边），2.5D 截图必须绕过两道检测：
# 1) 平台白名单：Linux 被归为 "other"，除非 window.forceWebGL = true 否则一律 2D；
# 2) 软件渲染器黑名单：UNMASKED_RENDERER 含 "SwiftShader" 直接判定不支持 WebGL。
# 截图环境为 Chromium + SwiftShader 软件 WebGL（实测可正常渲染 3D），这里把渲染器
# 字符串掩盖为常见独显，并显式强制 WebGL。
CAPTURE_WEBGL_ENV = """
(() => {
  window.forceWebGL = true;
  const FAKE_RENDERER = 'ANGLE (Intel, Intel(R) UHD Graphics 630 Direct3D11 vs_5_0 ps_5_0, D3D11)';
  const patch = (proto) => {
    if (!proto || proto.__spoofed) return;
    proto.__spoofed = true;
    const orig = proto.getParameter;
    proto.getParameter = function (p) {
      if (p === 0x9246 || p === this.RENDERER) return FAKE_RENDERER;
      if (p === 0x9245 || p === this.VENDOR) return 'Google Inc. (Intel)';
      return orig.call(this, p);
    };
  };
  patch(window.WebGLRenderingContext && WebGLRenderingContext.prototype);
  patch(window.WebGL2RenderingContext && WebGL2RenderingContext.prototype);
})();
"""


def capture_township_hour_map(
    hour: datetime,
    groups: list[dict[str, Any]],
    rows: list[dict[str, Any]],
    layers: list[str] | None = None,
    variant: str = "",
    wait_seconds: float = 0,
    required_layers: list[str] | None = None,
) -> str:
    """截取指定因子最新小时地图；时间不匹配的图层不画，绝不发旧图。

    ``layers`` 指定本轮要展示的图层（早报不含省控），``variant`` 让两轮截图
    落不同文件，避免省控补报覆盖早报消息引用的图片。``wait_seconds`` 用于
    省控补报：省控 :17 才入库，等 :19 快照刷新到当前小时后再截图。
    """
    if not groups:
        raise ValueError("missing alert group")
    pollutant = str(groups[0]["pollutant"])
    metric = {"PM2.5": "pm25", "PM10": "pm10"}.get(pollutant)
    if not metric:
        raise ValueError("unsupported pollutant")
    requested_layers = [item for item in (layers or CAPTURE_LAYERS) if item in SNAPSHOT_LAYER_FIELDS]
    effective_layers, stale_layers, layer_times = _wait_for_current_layers(
        hour, requested_layers, wait_seconds
    )
    # 未更新到当前小时的图层直接不画，绝不把上一小时点位混进图里；乡镇层是
    # 底图与时间校验基准，缺失则整张图不可信，直接失败不发。
    if stale_layers:
        logger.warning(
            "town_high_value_capture_stale_layers_dropped",
            stale=stale_layers, expected=_hour_key(hour), snapshot=layer_times,
        )
    missing_required = [item for item in (required_layers or []) if item not in effective_layers]
    if missing_required:
        raise RuntimeError(
            "dashboard required layer is not current: "
            f"missing={missing_required} expected={_hour_key(hour)} snapshot={layer_times}"
        )
    if "townships" not in effective_layers:
        raise RuntimeError("township hour map is not current")
    from playwright.sync_api import sync_playwright

    base = os.getenv(
        "TOWN_HIGH_VALUE_DASHBOARD_URL", "http://127.0.0.1:5174/suyuan/bigscreen"
    )
    query = {
        "capture": "1", "township_granularity": "hour",
        "layers": ",".join(effective_layers), "metric": metric,
    }
    # 告警高值站传给截图页，地图上加"高值"角标，方便用户在图中定位告警站点
    highlight_names = sorted({
        str(item.get("station_name") or "").strip()
        for group in groups for item in (group.get("stations") or [])
        if str(item.get("station_name") or "").strip()
    })
    if highlight_names:
        query["highlight"] = ",".join(highlight_names)
    token = getattr(settings, "dashboard_access_token", "")
    if token:
        query["access_token"] = token
    url = f"{base}{'&' if '?' in base else '?'}{urlencode(query)}"
    suffix = f"-{variant}" if variant else ""
    output = (
        get_data_registry() / "xuchang_town_high_value" / "maps"
        / f"{hour:%Y%m%d%H}-{metric}{suffix}.png"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True,
            # 2.5D 视角需要 WebGL：headless 下依赖 SwiftShader 软件渲染。
            # 新版 Chromium（≥137）要求显式允许软件 WebGL 才不降级 2D，
            # 旧版本会忽略该参数。
            args=["--no-sandbox", "--enable-unsafe-swiftshader"],
        )
        try:
            context = browser.new_context(
                # 画布尺寸与 StationMapPanel 的 CAPTURE_CANVAS 保持一致：
                # 2.5D 视角按市界投影实测取景（像素级留白），市界完整不裁边
                viewport={"width": 1600, "height": 1200}, device_scale_factor=1
            )
            page = context.new_page()
            # 须在页面脚本执行前注入：高德能力检测在 JSAPI 主脚本加载时一次性完成
            page.add_init_script(CAPTURE_WEBGL_ENV)
            page.set_default_timeout(90_000)
            page.goto(url, wait_until="domcontentloaded", timeout=90_000)
            page.wait_for_function(
                "() => window.__XUCHANG_BIGSCREEN_CAPTURE__?.ready === true",
                timeout=90_000,
            )
            state = page.evaluate("() => window.__XUCHANG_BIGSCREEN_CAPTURE__")
            if state.get("page") != "bigscreen" or state.get("townshipGranularity") != "hour":
                raise RuntimeError("dashboard capture state mismatch")
            # 前端取景失败（如 WebGL 不可用降级 2D）时显式失败，不能把
            # 降级/未取景的平面图推给用户
            if state.get("captureError"):
                raise RuntimeError(f"dashboard capture view failed: {state['captureError']}")
            if state.get("metric") != metric or state.get("layers") != effective_layers:
                raise RuntimeError("dashboard capture layer mismatch")
            if not state.get("townshipCount"):
                raise RuntimeError("township hour map is empty")
            if _hour_key(state.get("townshipDataTime")) != _hour_key(hour):
                raise RuntimeError("township hour map data time mismatch")
            page.add_style_tag(content="*{animation:none!important;transition:none!important}")
            page.wait_for_timeout(1500)
            page.locator('[data-testid="bigscreen-capture-root"]').screenshot(
                path=str(output), animations="disabled"
            )
            context.close()
        finally:
            browser.close()
    if not output.is_file() or output.stat().st_size == 0:
        raise RuntimeError("dashboard screenshot is empty")
    return format_agent_path(output)
