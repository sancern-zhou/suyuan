"""推送告警的附图：事件时间线 + 目标污染物（含同区对比/互证污染物）时序图。

用无头 Chrome 打开前端构建产物里的 ``shot.html``（与工作台同一套时间线组件），
传入事件、审核记录与证据包后分别截取事件带与小时曲线。任何失败都返回空列表，
推送文案照常发出。
"""
from __future__ import annotations

import asyncio
import functools
import json
import os
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from structlog import get_logger

from app.utils.path_config import PROJECT_ROOT, format_agent_path, get_data_registry

logger = get_logger(__name__)

SHOTS_SUBDIR = ("jiangsu_smart_events", "push_shots")
CHROME_CHANNEL = "chrome"
RENDER_TIMEOUT_MS = 20000


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002 - 静默访问日志
        return


class _DistServer:
    """临时静态服务器：只服务前端构建产物目录，供无头浏览器加载 shot.html。"""

    def __init__(self, directory: Path):
        handler = functools.partial(_QuietHandler, directory=str(directory))
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


def dist_dir() -> Path:
    override = str(os.getenv("JIANGSU_PUSH_SHOTS_DIST") or "").strip()
    return Path(override) if override else PROJECT_ROOT / "frontend" / "dist"


def _render_sync(payload: dict, out_dir: Path, stem: str) -> list[Path]:
    from playwright.sync_api import sync_playwright

    dist = dist_dir()
    if not (dist / "shot.html").is_file():
        raise FileNotFoundError(f"shot page missing under {dist}")
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with _DistServer(dist) as server:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(
                headless=True, channel=CHROME_CHANNEL, args=["--no-sandbox", "--disable-gpu"]
            )
            try:
                context = browser.new_context(
                    viewport={"width": 1220, "height": 1500}, device_scale_factor=2
                )
                page = context.new_page()
                page.set_default_timeout(RENDER_TIMEOUT_MS)
                page.goto(server.base_url + "/shot.html")
                page.wait_for_function("window.suyuanShotReady === true")
                page.evaluate("(value) => window.renderSuyuanShot(value)", payload)
                page.wait_for_selector(".sev-events")
                # 有同区对比时打开，时序图带上同城比对/互证污染物
                peer = page.locator("button", has_text="同区对比")
                if peer.count() and peer.first.get_attribute("aria-pressed") == "false":
                    peer.first.click()
                # 推送只给目标污染物与对比/互证曲线：关掉气象走势行
                for _ in range(6):
                    extra = [
                        button for button in page.locator('.sev-controls button[aria-pressed="true"]').all()
                        if (button.inner_text() or "").strip() not in ("同区对比", "内容浮窗")
                    ]
                    if not extra:
                        break
                    extra[0].click()
                    page.wait_for_timeout(150)
                page.evaluate("() => (document.fonts ? document.fonts.ready.then(() => true) : true)")
                # 等浮窗高度回填（ResizeObserver）与 ECharts 首帧动画
                page.wait_for_timeout(1000)
                timeline_path = out_dir / f"{stem}-timeline.png"
                timeline_path.write_bytes(page.locator(".sev-events").screenshot())
                written.append(timeline_path)
                plot = page.locator(".fault-plot")
                if plot.count():
                    series_path = out_dir / f"{stem}-series.png"
                    plot.first.screenshot(path=str(series_path))
                    written.append(series_path)
            finally:
                browser.close()
    return written


def _clean(value):
    """事件/审核/证据包里有非 JSON 类型时就地转字符串，避免 evaluate 序列化失败。"""
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


async def render_push_shots(service, event: dict, stem: str) -> list[str]:
    """渲染本事件的推送截图，返回可写入推送队列 media 的项目相对路径；失败返回 []。"""
    event_id = str(event.get("event_id") or "")
    if not event_id or not stem:
        return []

    def load_inputs():
        from app.services.jiangsu_smart_event_workbench import WORKBENCH_REVIEW_COLUMNS
        from app.services.task_review import load_reviews

        package = service.packages.read_evidence_package(
            format_agent_path(service._evidence_package_path(event_id)), event_id
        )
        review = None
        review_id = event.get("review_id")
        if review_id:
            review = load_reviews([review_id], columns=WORKBENCH_REVIEW_COLUMNS).get(review_id)
        return package, review

    try:
        package, review = await asyncio.to_thread(load_inputs)
        payload = _clean({"event": event, "review": review, "evidencePackage": package})
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in event_id)
        out_dir = get_data_registry().joinpath(*SHOTS_SUBDIR, safe)
        paths = await asyncio.to_thread(_render_sync, payload, out_dir, stem)
        return [format_agent_path(path) for path in paths]
    except Exception as exc:  # noqa: BLE001 - 截图失败不阻断推送
        logger.warning("jiangsu_smart_event_push_shots_failed", event_id=event_id, error=str(exc)[:200])
        return []
