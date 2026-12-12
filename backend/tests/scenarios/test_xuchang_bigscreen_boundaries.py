"""大屏行政区边界资产与地图展示契约测试。"""

from __future__ import annotations

import json
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[3] / "frontend"


def test_xuchang_standard_district_boundaries_are_complete():
    data = json.loads((FRONTEND / "public/geo/xuchang_districts.json").read_text())
    districts = {
        feature["properties"]["name"]: feature
        for feature in data["features"]
    }
    assert set(districts) == {"魏都区", "建安区", "鄢陵县", "襄城县", "禹州市", "长葛市"}
    assert all(feature["properties"]["level"] == "district" for feature in districts.values())
    assert all(feature["geometry"]["coordinates"] for feature in districts.values())


def test_alert_capture_uses_only_current_hour_layers():
    screenshot = (FRONTEND.parent / "backend/app/scenarios/xuchang_town_high_value/screenshot.py").read_text()
    assert 'CAPTURE_LAYERS = ["national", "townships", "shengkong", "office"]' in screenshot
    # 两轮各自传入图层，且只保留快照里数据时间等于目标小时的图层：
    # 早报不含省控，省控补报在 :19 快照落盘后截图，绝不展示上一小时点位。
    assert '"layers": ",".join(effective_layers)' in screenshot
    assert "current_layers(" in screenshot and "stale_layers" in screenshot
    assert "_wait_for_current_layers(" in screenshot
    # 画布尺寸与前端 CAPTURE_CANVAS 一致，2.5D 取景后市界完整不裁边
    assert '{"width": 1600, "height": 1200}' in screenshot
    # headless 浏览器需软件 WebGL 支撑 2.5D 视角；高德在 Linux/软件渲染器下
    # 会降级 2D，须经 init script 强制 WebGL 并掩盖渲染器字符串，且须在页面脚本前注入
    assert "--enable-unsafe-swiftshader" in screenshot
    assert "window.forceWebGL = true" in screenshot
    assert "page.add_init_script(CAPTURE_WEBGL_ENV)" in screenshot
    # 前端取景失败（WebGL 降级 2D）时截图脚本显式报错，不发降级平面图
    assert "captureError" in screenshot


def test_map_renders_district_borders_and_light_blue_city_fill():
    panel = (FRONTEND / "src/components/xuchang/bigscreen/StationMapPanel.vue").read_text()
    assert "xuchang_districts.json" in panel
    assert "fillColor: '#75c9f2', fillOpacity: 0.22" in panel
    assert "strokeColor: '#a5dce4', strokeWeight: 1.4" in panel


def test_capture_frames_city_boundary_in_2_5d_view():
    """推送截图要求 2.5D 视角且市界完整不裁边。"""
    panel = (FRONTEND / "src/components/xuchang/bigscreen/StationMapPanel.vue").read_text()
    assert "fitCaptureBounds()" in panel
    # 2.5D 透视投影非线性，无法解析解算 zoom：以市界边界点实际投影为准
    # 二分搜索取景 zoom，再把投影包围盒移中，二者交替迭代至收敛
    assert "setZoomAndCenter" in panel and "Math.log2" in panel
    assert "projectedBoundaryBox" in panel and "boundaryInsideFrame" in panel
    assert "searchZoom()" in panel and "recenter()" in panel
    assert "CAPTURE_CANVAS" in panel and "CAPTURE_PAD" in panel
    # setPitch 须立即生效：动画过渡会被紧随的 setZoomAndCenter 打断而静默失效
    assert "map.setPitch(CAPTURE_PITCH, true)" in panel
    # 截图标题带数据时刻
    assert "captureTimeLabel" in panel
    # 取景须等市界加载完成，且 ready 在取景后才发出（截图页以 ready 判定可截图）
    assert "await boundaryLoaded" in panel
    assert "captureFramed" in panel
    # 取景后等卫星瓦片重载完成，不发空白底图
    assert "waitForMapTilesSettled" in panel
    # WebGL 降级 2D（setPitch 不存在）时经 captureError 显式失败，不发平面图
    assert "emitCaptureError" in panel
    # 2.5D 切换按钮仅保留为交互控件，capture 模式不显示
    assert 'v-if="pitchAvailable && !capture"' in panel
    capture_block = panel.split("if (props.capture) {")[1].split("await nextTick()")[0]
    assert "fitCaptureBounds()" in capture_block
    assert "toggleViewMode()" not in capture_block
