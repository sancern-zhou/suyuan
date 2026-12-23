"""微信群 RPA 推送 agent（wechatauto-replica 驱动个人微信 4.x）。

一个 agent 轮询多个后端的待发队列（许昌站点告警、江苏智能事件派单……），各后端
交替取消息，由同一个微信会话按顺序发进指定群。仅发不收；依赖个人微信 4.x 电脑版
已登录，主窗隐藏到托盘时会在实发前自动恢复。企业微信不参与识别。部署与配置见 README.md。

为什么是一个进程轮询多个后端，而不是每个后端各跑一个 agent：发送靠真鼠标键盘和
剪贴板，两个 agent 会抢同一个微信窗口，撞上时会把一方的文案粘进另一方的群；单实例
锁和看门狗也只认一个 agent。

用法：
    python agent.py                     # 常驻轮询全部后端（Ctrl+C 退出）
    python agent.py --once              # 各后端跑一轮后退出
    python agent.py --dry-run           # 轮询但只打印不实发（验证链路；不占单实例锁）
    python agent.py --backend 名称 …    # 只处理这一个后端
    python agent.py --backend 名称 --test "文本"       # 手动发一条到该后端的默认群
    python agent.py --backend 名称 --test-file x.docx  # 手动发一份文件到该后端的默认群
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import sys
import time
import tomllib
from datetime import datetime
from pathlib import Path

import httpx

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.toml"
DATA_DIR = BASE_DIR / "data"
LOG_PATH = DATA_DIR / "agent.log"
SENT_MARKERS_PATH = DATA_DIR / "sent_markers.json"
# 存活心跳：每轮轮询、每条消息处理前 touch，供看门狗识别"进程在但已冻结"
LIVENESS_PATH = DATA_DIR / "agent_liveness"

# 本地已发送标记上限：防止 ack 丢失导致重复发送，同时控制文件体积
SENT_MARKERS_LIMIT = 500

# 登录自启快捷方式的文件名（control.py 用；可在 config.toml [agent] 段改）
DEFAULT_STARTUP_SHORTCUT = "微信群推送agent-看门狗.lnk"

# 单实例守卫：双 agent 会同时拉取同一消息导致重复发群，用本地端口占位互斥
INSTANCE_LOCK_PORT = 47615

# 「发送未确认」后的消息库回读查证节奏（微信落库是异步的，读到第一下没有
# 不等于没发出去）；与 wechatauto 自身 verify 机制的默认节奏一致
DB_VERIFY_TIMEOUT_SECONDS = 8.0
DB_VERIFY_INTERVAL_SECONDS = 1.5
# 查证回读的窗口大小：水位过滤后逐字比对只需覆盖最新几行
DB_VERIFY_READ_LIMIT = 5

# 连接级失败（超时、连不上）后的暂停时长：第一次 30 秒，连续失败 60 秒封顶。
# 这类失败每次都要白等一个 http 超时，同进程里其他后端的轮询会被拖着一起慢；
# 封顶压低是因为它同时决定后端恢复后最多晚多久被重新轮询到
BACKOFF_BASE_SECONDS = 30
BACKOFF_MAX_SECONDS = 60

# 图片按 content-type 落本地临时文件的扩展名映射
_MEDIA_EXTS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}
MEDIA_FETCH_RETRIES = 2


def safe_attachment_filename(item: dict, index: int) -> str:
    """从附件记录取展示文件名并净化，保留原扩展名供微信识别文件类型。"""
    raw = str(item.get("filename") or "").strip()
    if not raw:
        raw = Path(str(item.get("path") or "").replace("\\", "/")).name
    name = Path(raw.replace("\\", "/")).name
    name = re.sub(r'["\r\n\t]+', "", name).strip(" .")
    if not name:
        name = f"attachment_{index}.docx"
    return name[:120]


def log(message: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}"
    try:
        # pythonw（无控制台）自启时 sys.stdout 为 None，日志只落文件
        if sys.stdout is not None:
            print(line, flush=True)
    except (OSError, ValueError):
        pass
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def touch_liveness() -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        LIVENESS_PATH.touch()
    except OSError:
        pass


def log_exception() -> None:
    import traceback

    for line in traceback.format_exc().splitlines():
        log(f"    {line}")


class ConfigError(RuntimeError):
    pass


def load_config() -> dict:
    if not CONFIG_PATH.exists():
        raise ConfigError(
            f"缺少配置文件 {CONFIG_PATH}，请复制 config.example.toml 为 config.toml 并填写"
        )
    raw = tomllib.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    wechat = raw.get("wechat") or {}
    agent = raw.get("agent") or {}
    enable_ocr = wechat.get("enable_ocr", True)
    if not isinstance(enable_ocr, bool):
        raise ConfigError("config.toml [wechat].enable_ocr 应为布尔值 true/false")

    backends_raw = raw.get("backend")
    if not isinstance(backends_raw, list) or not backends_raw:
        raise ConfigError(
            "config.toml 缺少 [[backend]]：每个后端一段（base_url / token / prefix / group_name），至少配一段"
        )
    backends: list[dict] = []
    names: set[str] = set()
    for index, item in enumerate(backends_raw):
        position = f"第 {index + 1} 个 [[backend]]"
        if not isinstance(item, dict):
            raise ConfigError(f"{position} 写法有误：应为 [[backend]] 段")
        name = str(item.get("name") or "").strip()
        if not name:
            raise ConfigError(f"{position} 缺少 name（日志与 --backend 用它指代这个后端）")
        if name in names:
            raise ConfigError(f"[[backend]] name 重复：{name}")
        names.add(name)
        base_url = str(item.get("base_url") or "").rstrip("/")
        token = str(item.get("token") or "")
        prefix = str(item.get("prefix") or "").rstrip("/")
        group_name = str(item.get("group_name") or "").strip()
        if not base_url.startswith("http"):
            raise ConfigError(f"后端「{name}」的 base_url 未填写（如 http://host:port/suyuan/）")
        if not token or token == "change-me":
            raise ConfigError(f"后端「{name}」的 token 未填写（与后端环境里的推送令牌一致）")
        if not prefix.startswith("/"):
            raise ConfigError(f"后端「{name}」的 prefix 未填写（推送接口前缀，如 /api/demo-wechat-push）")
        if not group_name:
            raise ConfigError(f"后端「{name}」的 group_name 未填写（默认微信群名）")
        backends.append(
            {
                "name": name,
                "base_url": base_url,
                "token": token,
                "prefix": prefix,
                "group_name": group_name,
                "message_prefix": str(item.get("message_prefix") or ""),
                "agent_id": socket.gethostname(),
            }
        )

    return {
        "backends": backends,
        "enable_ocr": enable_ocr,
        "poll_interval_seconds": float(agent.get("poll_interval_seconds", 15)),
        "send_retry": int(agent.get("send_retry", 2)),
        "send_retry_delay_seconds": float(agent.get("send_retry_delay_seconds", 3)),
        "http_timeout_seconds": float(agent.get("http_timeout_seconds", 10)),
        "autostart_shortcut": str(
            agent.get("autostart_shortcut") or DEFAULT_STARTUP_SHORTCUT
        ).strip(),
    }


def restrict_backends(cfg: dict, name: str) -> dict:
    """只保留名为 name 的后端（原地修改并返回 cfg）；名字不存在时报错并列出可用的。"""
    chosen = [backend for backend in cfg["backends"] if backend["name"] == name]
    if not chosen:
        available = "、".join(backend["name"] for backend in cfg["backends"])
        raise ConfigError(f"config.toml 里没有名为「{name}」的后端（已配置：{available}）")
    cfg["backends"] = chosen
    return cfg


def ensure_winsdk_shim() -> None:
    """winsdk 在 Python 3.11+ 无预编译 wheel，用 winrt 新包做同名转发。

    wechatauto 的 OCR 兜底（UIA 偶发失败时顶上）需要 winsdk；缺它时每次
    兜底都会 ModuleNotFoundError，表现为发送偶发失败/附图丢失。
    """
    try:
        import winsdk  # noqa: F401
        return
    except ImportError:
        pass
    shim_dir = BASE_DIR / "winsdk_shim"
    if (shim_dir / "winsdk").is_dir() and str(shim_dir) not in sys.path:
        sys.path.insert(0, str(shim_dir))


def apply_ocr_setting(cfg: dict) -> None:
    """按 config.toml 的 enable_ocr 设置 wechatauto 的 OCR 总闸，须在任何发送前调用。

    个别机器的 WinRT OCR（BitmapDecoder.create_async）会无限阻塞事件循环，
    OCR 兜底一旦触发 agent 就冻结到看门狗强杀重启。enable_ocr=false 直接关掉
    兜底：发送只走 UIA，失败按重试与回执正常处理，不再有挂死路径。本机是否
    挂起用 run-environment-check.bat 的「OCR 兜底」节确认（超时即此症）。
    """
    if cfg.get("enable_ocr", True):
        return
    from wechatauto.param import WxParam

    WxParam.ENABLE_OCR = False
    log("OCR 兜底已停用（enable_ocr=false）：发送仅用 UIA，失败走重试与回执")


class WeChatSender:
    """wechatauto-replica 驱动（仅限个人微信 4.x，明确排除企业微信）。

    长驻复用同一个 GUI 实例；每次实发前严格识别 Weixin.exe 主窗，隐藏到
    托盘时先恢复。上游 quick_send 每次新建实例且只找可见窗口，会漏掉隐藏
    主窗，并可能因“企业微信”也含“微信”而误选，故不在这里使用。

    会话切换由上游 send_msg/send_image/send_file 按 who 参数动态执行
    （搜索框定位群名），同一群连续发送时复用会话跳过重搜——所以不同后端
    的消息交替发送时，目标群不同才会多一次会话切换。
    """

    def __init__(self) -> None:
        ensure_winsdk_shim()
        try:
            from wechat_gui import PersonalWeChatGUI
        except ImportError as exc:
            raise RuntimeError(
                "未安装 wechatauto-replica，请先运行 install.bat"
            ) from exc
        self._gui_class = PersonalWeChatGUI
        self._gui = None

    def _get_gui(self):
        if self._gui is None:
            self._gui = self._gui_class(event_logger=log)
        else:
            self._gui.prepare_for_send()
        return self._gui

    @staticmethod
    def _result_field(result, field: str):
        """安全读取 WxResponse 字段。

        绝不能写 `result or {}`：WxResponse 是 dict 子类但重写了 __bool__，
        失败响应布尔值为 False，会被短路成空 dict，字段一律读空——
        2026-12-23 重复发送事故即此（未确认判定恒为 False，查证分支从未执行）。
        """
        if result is None:
            return None
        try:
            return result.get(field)
        except AttributeError:
            return None

    @staticmethod
    def _check_result(result, action: str) -> None:
        status = str(WeChatSender._result_field(result, "status") or "")
        if "成功" not in status and "ok" not in status.lower():
            raise RuntimeError(f"{action}未确认：{result}")

    @staticmethod
    def _unconfirmed(result) -> bool:
        """wechatauto 的「回车已按下、结果未确认」失败。

        该失败表示消息可能已进群（输入与提交都执行了，只是界面上确认不到），
        库方明确要求调用方不得盲目重发。重复告警事故（2026-12-12/13/23）即
        agent 把它当普通失败重发所致。
        """
        message = str(WeChatSender._result_field(result, "message") or "")
        return "结果未确认" in message

    def _snapshot_watermark(self, gui, group_name: str):
        """发送前拍微信本地消息库的落库水位，供未确认时的查证排除旧消息。

        拍不到（DB 不可用/新会话）返回 None，查证退回不带水位模式；异常不外抛，
        不影响正常发送。
        """
        try:
            return gui._send_watermark(group_name)
        except Exception as exc:
            log(f"[warn] 发送前落库水位获取失败（查证退回无水位模式）：{exc!r}")
            return None

    def _verify_delivered(self, gui, group_name: str, text: str, mark) -> bool:
        """回读微信本地消息库确认这条文本真的进群了，按查证节奏轮询到超时。

        不用 wechatauto 自带的 _verify_sent：它按 real_sender_id==2 判自发，
        本机 4.2.0.12 的群聊库里自发消息是 real_sender_id=1（2026-12-13 实测），
        沿用会永远失配。这里只依赖「发送前水位 + 正文逐字相等」：水位过滤后
        新增的行里出现逐字相同的告警正文，只可能是这次发送落库的。
        """
        try:
            db = gui._get_db()
        except Exception as exc:
            log(f"[warn] 发送查证无法打开消息库（按未送达处理）：{exc!r}")
            return False

        def landed_once() -> bool:
            if mark is None:
                # 无水位（发送前就没读到库）：退化成最新几行逐字查找。
                # 唯一误判可能是群里本就躺着一条逐字相同的消息，此时按成功
                # 处理也不损失信息（内容已在群里）。
                uname_rows = self._recent_rows_any(db, group_name)
            else:
                uname_rows = self._recent_rows_after(db, mark)
            return any((row.get("content") or "") == text for row in uname_rows)

        deadline = time.time() + DB_VERIFY_TIMEOUT_SECONDS
        while True:
            try:
                if landed_once():
                    return True
            except Exception as exc:
                log(f"[warn] 发送查证回读异常（按未送达处理）：{exc!r}")
                return False
            left = deadline - time.time()
            if left <= 0:
                return False
            time.sleep(min(DB_VERIFY_INTERVAL_SECONDS, left))

    @staticmethod
    def _recent_rows_any(db, group_name: str) -> list[dict]:
        """无水位模式：解析目标会话后回读最新几行（解析失败返回空）。"""
        try:
            hits = db.search_contact(group_name)
            if not hits:
                return []
            return db.get_messages(hits[0]["username"], limit=DB_VERIFY_READ_LIMIT)
        except Exception:
            return []

    @staticmethod
    def _recent_rows_after(db, mark: dict) -> list[dict]:
        """带水位模式：只回读水位对应会话的新增行（库不可用返回空）。"""
        rows = db.get_messages(mark["username"], limit=DB_VERIFY_READ_LIMIT)
        fresh: list[dict] = []
        for row in rows:
            seq = int(row.get("sort_seq") or 0)
            if seq < mark["seq"]:
                continue  # 比水位旧的一定不是这次发的
            if (seq, int(row.get("local_id") or 0)) in mark["ids"]:
                continue  # 水位里已存在的行
            fresh.append(row)
        return fresh

    def send_text(self, group_name: str, text: str) -> None:
        gui = self._get_gui()
        mark = self._snapshot_watermark(gui, group_name)
        result = gui.send_msg(text, group_name)
        status = str(self._result_field(result, "status") or "")
        if "成功" in status or "ok" in status.lower():
            return
        if self._unconfirmed(result):
            if self._verify_delivered(gui, group_name, text, mark):
                log("发送未确认但消息库回读查证已落库，按成功处理（不重发）")
                return
            raise RuntimeError(f"发送未确认且查证未落库，可安全重试：{result}")
        raise RuntimeError(f"发送未确认：{result}")

    def send_image(self, group_name: str, image_path: str) -> None:
        self._check_result(
            self._get_gui().send_image(image_path, group_name), "图片发送"
        )

    def send_file(self, group_name: str, file_path: str) -> None:
        self._check_result(
            self._get_gui().send_file(file_path, group_name), "文件发送"
        )


def http_headers(backend: dict) -> dict:
    return {"Authorization": f"Bearer {backend['token']}"}


def endpoint(backend: dict, path: str) -> str:
    """拼接某个后端推送接口的地址：base_url + prefix + path。"""
    return f"{backend['base_url']}{backend['prefix']}/{path}"


def status_url(backend: dict) -> str:
    """只读状态接口（积压、失败归档、agent 心跳）；control.py 与自检共用。"""
    return endpoint(backend, "status")


def fetch_pending(cfg: dict, backend: dict, state: dict) -> list[dict] | None:
    """拉取一个后端的待发消息；失败返回 None。

    连接级失败（超时、连不上）后给该后端记一段暂停期（见 BACKOFF_*），
    run_round 在暂停期内不再去拉它。401/403 这类立刻返回的错误不暂停——
    每轮照常报错，配置修好马上生效。
    """
    name = backend["name"]
    try:
        response = httpx.get(
            endpoint(backend, "pending"),
            params={
                "limit": 10,
                "agent_id": backend["agent_id"],
                "caps": "attachments",
            },
            headers=http_headers(backend),
            timeout=cfg["http_timeout_seconds"],
        )
    except httpx.HTTPError as exc:
        failures = state["failures"] + 1
        delay = min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * failures)
        state["failures"] = failures
        state["retry_after"] = time.time() + delay
        log(f"[warn] [{name}] 后端不可达：{exc}（{int(delay)} 秒后重试）")
        return None
    if state["failures"]:
        log(f"[info] [{name}] 后端恢复")
        state["failures"] = 0
        state["retry_after"] = 0.0
    if response.status_code == 403:
        log(f"[error] [{name}] 后端返回 403：未启用推送接口（检查后端的推送令牌与前缀配置）")
        return None
    if response.status_code == 401:
        log(f"[error] [{name}] 后端返回 401：token 不正确，检查 config.toml 里这个后端的 token")
        return None
    if response.status_code != 200:
        log(f"[warn] [{name}] 拉取待发消息失败：HTTP {response.status_code}")
        return None
    try:
        return response.json().get("messages") or []
    except ValueError:
        log(f"[warn] [{name}] 待发响应不是合法 JSON：{response.text[:200]!r}")
        return None


def ack(cfg: dict, backend: dict, message_id: str, status: str, detail: str | None = None) -> bool:
    name = backend["name"]
    try:
        response = httpx.post(
            endpoint(backend, "ack"),
            json={
                "id": message_id,
                "status": status,
                "detail": detail,
                "agent_id": backend["agent_id"],
            },
            headers=http_headers(backend),
            timeout=cfg["http_timeout_seconds"],
        )
    except httpx.HTTPError as exc:
        log(f"[warn] [{name}] 回执失败（{message_id} {status}）：{exc}")
        return False
    if response.status_code != 200:
        log(f"[warn] [{name}] 回执被拒（{message_id} {status}）：HTTP {response.status_code}")
        return False
    log(f"[info] [{name}] 回执成功：{message_id} -> {response.json().get('result')}")
    return True


def load_markers() -> dict:
    try:
        data = json.loads(SENT_MARKERS_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("markers"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"markers": {}}


def save_markers(markers: dict) -> None:
    items = sorted(markers["markers"].items(), key=lambda kv: kv[1], reverse=True)
    markers["markers"] = dict(items[:SENT_MARKERS_LIMIT])
    SENT_MARKERS_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp_path = SENT_MARKERS_PATH.with_suffix(".tmp")
    temp_path.write_text(
        json.dumps(markers, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    temp_path.replace(SENT_MARKERS_PATH)


def send_with_retry(cfg: dict, sender: WeChatSender, group_name: str, text: str) -> str | None:
    """成功返回 None；重试耗尽返回最后一次错误信息。"""
    last_error = "未知错误"
    for attempt in range(1 + cfg["send_retry"]):
        try:
            sender.send_text(group_name, text)
            return None
        except Exception as exc:
            last_error = str(exc)
            log(f"[warn] 发送失败（第 {attempt + 1} 次）：{last_error}")
            if attempt < cfg["send_retry"]:
                time.sleep(cfg["send_retry_delay_seconds"])
    return last_error


def fetch_media(cfg: dict, backend: dict, message_id: str, index: int) -> Path | None:
    """下载消息附图到本地临时文件；重试耗尽返回 None。

    图片体积大于文本响应，公网链路单独放宽超时；断网时仍受重试次数约束。
    """
    url = endpoint(backend, f"media/{message_id}/{index}")
    timeout = max(30.0, float(cfg["http_timeout_seconds"]))
    for attempt in range(1 + MEDIA_FETCH_RETRIES):
        try:
            response = httpx.get(url, headers=http_headers(backend), timeout=timeout)
            if response.status_code == 200:
                ext = _MEDIA_EXTS.get(
                    response.headers.get("content-type", "").split(";")[0].strip(),
                    ".png",
                )
                cache_dir = DATA_DIR / "media_cache"
                cache_dir.mkdir(parents=True, exist_ok=True)
                local_path = cache_dir / f"{message_id}_{index}{ext}"
                local_path.write_bytes(response.content)
                return local_path
            log(
                f"[warn] [{backend['name']}] 附图下载失败（{message_id}#{index} 第 {attempt + 1} 次）："
                f"HTTP {response.status_code}"
            )
        except (httpx.HTTPError, OSError) as exc:
            log(f"[warn] [{backend['name']}] 附图下载失败（{message_id}#{index} 第 {attempt + 1} 次）：{exc}")
        if attempt < MEDIA_FETCH_RETRIES:
            time.sleep(2)
    return None


def send_image_with_retry(
    cfg: dict, sender: WeChatSender, group_name: str, image_path: str
) -> str | None:
    """附图发送带轮内重试（UIA 偶发失败/OCR 兜底抖动时第二次常成功）。"""
    last_error = "未知错误"
    for attempt in range(1 + cfg["send_retry"]):
        try:
            sender.send_image(group_name, image_path)
            return None
        except Exception as exc:
            last_error = str(exc)
            log(f"[warn] 附图发送失败（第 {attempt + 1} 次）：{last_error}")
            if attempt < cfg["send_retry"]:
                time.sleep(cfg["send_retry_delay_seconds"])
    return last_error


def fetch_attachment(
    cfg: dict, backend: dict, message_id: str, index: int, item: dict
) -> Path | None:
    """下载报告等文档附件到本地缓存；扩展名来自附件文件名，不默认图片后缀。"""
    url = endpoint(backend, f"attachment/{message_id}/{index}")
    timeout = max(30.0, float(cfg["http_timeout_seconds"]))
    cache_dir = DATA_DIR / "media_cache" / f"{message_id}_{index}"
    cache_dir.mkdir(parents=True, exist_ok=True)
    # 目录承担唯一性，文件名保持后端给的展示名，微信群里的文件消息显示原名。
    local_path = cache_dir / safe_attachment_filename(item, index)
    temp_path = local_path.with_name(local_path.name + ".part")
    for attempt in range(1 + MEDIA_FETCH_RETRIES):
        try:
            with httpx.stream(
                "GET", url, headers=http_headers(backend), timeout=timeout
            ) as response:
                if response.status_code != 200:
                    log(
                        f"[warn] [{backend['name']}] 附件下载失败（{message_id}#{index} 第 {attempt + 1} 次）："
                        f"HTTP {response.status_code}"
                    )
                else:
                    with temp_path.open("wb") as handle:
                        for chunk in response.iter_bytes():
                            if chunk:
                                handle.write(chunk)
                    temp_path.replace(local_path)
                    return local_path
        except (httpx.HTTPError, OSError) as exc:
            log(f"[warn] [{backend['name']}] 附件下载失败（{message_id}#{index} 第 {attempt + 1} 次）：{exc}")
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        if attempt < MEDIA_FETCH_RETRIES:
            time.sleep(2)
    return None


def send_file_with_retry(
    cfg: dict, sender: WeChatSender, group_name: str, file_path: str
) -> str | None:
    """文档附件发送带轮内重试；与图片同为剪贴板文件通路，失败不重发文本。"""
    last_error = "未知错误"
    for attempt in range(1 + cfg["send_retry"]):
        try:
            sender.send_file(group_name, file_path)
            return None
        except Exception as exc:
            last_error = str(exc)
            log(f"[warn] 附件发送失败（第 {attempt + 1} 次）：{last_error}")
            if attempt < cfg["send_retry"]:
                time.sleep(cfg["send_retry_delay_seconds"])
    return last_error


def handle_message(
    cfg: dict,
    backend: dict,
    msg: dict,
    markers: dict,
    sender: WeChatSender | None,
    dry_run: bool,
) -> None:
    """处理一条待发消息：实发文本与附图附件，或回执失败。"""
    name = backend["name"]
    message_id = str(msg.get("id") or "")
    raw_text = str(msg.get("text") or "")
    # 场景前缀由后端写在文案首行（如【污染原因分析】）；仅当文案不带
    # 场景前缀时才叠加该后端配置的 message_prefix，避免双前缀刷屏
    if backend["message_prefix"] and not raw_text.startswith("【"):
        text = f"{backend['message_prefix']}{raw_text}"
    else:
        text = raw_text
    # 目标群：消息自带 target_group 时按它切换会话（如江苏按站点解析出的运维单位群），
    # 未带时发该后端的默认群
    target_group = str(msg.get("target_group") or "").strip() or backend["group_name"]
    if not message_id or not raw_text:
        log(f"[warn] [{name}] 跳过异常消息：{msg}")
        return
    # 标记按「后端:消息 id」记：不同后端的消息 id 互不相干，不能串
    marker = f"{name}:{message_id}"
    if marker in markers["markers"]:
        # 上轮已实发但 ack 未达：只补回执，绝不重发
        log(f"[info] [{name}] {message_id} 本地已发送，补回执")
        ack(cfg, backend, message_id, "sent", detail="本地已发送标记补回执")
        return
    media = msg.get("media") or []
    attachments = msg.get("attachments") or []
    if dry_run:
        suffix = f"（附图 {len(media)} 张，附件 {len(attachments)} 份）" if media or attachments else ""
        log(f"[dry-run] [{name}] 将发到「{target_group}」：{text[:80]}...{suffix}")
        return
    if sender is None:
        return  # 微信不可用：消息留在队列，下轮再试
    error = send_with_retry(cfg, sender, target_group, text)
    if error is not None:
        ack(cfg, backend, message_id, "failed", detail=error)
        return
    log(f"[info] [{name}] 已发送消息 {message_id} 到「{target_group}」")
    # 文本发出后立即落本地标记：进程在附图阶段被杀/崩溃时，重启后只补
    # ack 不再重发文本（避免群里出现重复通报）
    markers["markers"][marker] = datetime.now().isoformat(timespec="seconds")
    save_markers(markers)
    # 逐张发附图、逐份发文档附件：单项失败只记录，不重发整条消息
    # （避免文案重复刷群）
    failed_media: list[int] = []
    for index in range(len(media)):
        # 附图下载（每张最多 2×30s）+发送（3 次重试）也较长，逐张打心跳
        touch_liveness()
        local_path = fetch_media(cfg, backend, message_id, index)
        if local_path is None:
            failed_media.append(index)
            continue
        error = send_image_with_retry(cfg, sender, target_group, str(local_path))
        if error is None:
            log(f"[info] [{name}] 已发送附图 {message_id}#{index}")
        else:
            failed_media.append(index)
    failed_attachments: list[str] = []
    for index, item in enumerate(attachments):
        if not isinstance(item, dict):
            failed_attachments.append(f"#{index}")
            continue
        touch_liveness()
        local_path = fetch_attachment(cfg, backend, message_id, index, item)
        if local_path is None:
            failed_attachments.append(safe_attachment_filename(item, index))
            continue
        error = send_file_with_retry(cfg, sender, target_group, str(local_path))
        if error is None:
            log(f"[info] [{name}] 已发送附件 {message_id}#{index} {local_path.name}")
        else:
            failed_attachments.append(local_path.name)
    detail_parts: list[str] = []
    if media:
        media_detail = f"附图 {len(media) - len(failed_media)}/{len(media)} 张成功"
        if failed_media:
            media_detail += f"（失败序号：{','.join(map(str, failed_media))}）"
        detail_parts.append(media_detail)
    if attachments:
        attachment_detail = (
            f"附件 {len(attachments) - len(failed_attachments)}/{len(attachments)} 份成功"
        )
        if failed_attachments:
            attachment_detail += f"（失败：{'、'.join(failed_attachments)}）"
        detail_parts.append(attachment_detail)
    detail = "；".join(detail_parts) if detail_parts else None
    if detail and (failed_media or failed_attachments):
        log(f"[warn] [{name}] {message_id} {detail}")
    ack(cfg, backend, message_id, "sent", detail=detail)


def run_round(
    cfg: dict,
    markers: dict,
    sender: WeChatSender | None,
    dry_run: bool,
    states: dict,
    start: int = 0,
) -> None:
    """一轮：每个后端各取一批待发，再按后端交替逐条处理。

    交替而不是逐个清空：单个后端一批最多 10 条、带附图附件时每条要发好几秒，
    先清空一边会让另一边的消息白等。start 是本轮先轮询的后端下标，主循环逐轮
    后移，不固定偏向第一个。
    """
    backends = cfg["backends"]
    offset = start % len(backends)
    batches: list[tuple[dict, list[dict]]] = []
    for backend in backends[offset:] + backends[:offset]:
        state = states[backend["name"]]
        if time.time() < state["retry_after"]:
            continue  # 连接失败后的暂停期：不等它，其他后端照常轮询
        messages = fetch_pending(cfg, backend, state)
        if messages:
            batches.append((backend, list(messages)))
    if dry_run:
        for backend, messages in batches:
            for msg in messages:
                handle_message(cfg, backend, msg, markers, None, True)
        return
    while batches:
        still_queued: list[tuple[dict, list[dict]]] = []
        for backend, messages in batches:
            if not messages:
                continue
            # 长积压时整轮可能远超看门狗检查周期：逐条打心跳，
            # 冻结判定只针对"单条消息处理内"超过阈值的情况
            touch_liveness()
            message = messages.pop(0)
            try:
                handle_message(cfg, backend, message, markers, sender, False)
            except Exception:
                # 一条消息的意外异常不能拖累同一轮里其他后端的消息；它留在后端
                # 队列里，下一轮照常重试
                shown = message.get("id") if isinstance(message, dict) else repr(message)[:80]
                log(f"[warn] [{backend['name']}] 消息 {shown} 处理异常，留在队列下一轮重试")
                log_exception()
            if messages:
                still_queued.append((backend, messages))
        batches = still_queued


def ensure_sender(cfg: dict, sender: WeChatSender | None) -> WeChatSender | None:
    if sender is not None:
        return sender
    try:
        return WeChatSender()
    except RuntimeError as exc:
        log(f"[warn] {exc}")
        return None


def acquire_instance_lock() -> socket.socket | None:
    """占本地端口做进程互斥：双 agent 会同时拉取同一消息导致重复发群。"""
    guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        guard.bind(("127.0.0.1", INSTANCE_LOCK_PORT))
        guard.listen(1)
        return guard
    except OSError:
        guard.close()
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="微信群 RPA 推送 agent（一个 agent 轮询多个后端）")
    parser.add_argument("--once", action="store_true", help="各后端跑一轮后退出")
    parser.add_argument("--dry-run", action="store_true", help="只打印不实发、不回执（不占单实例锁）")
    parser.add_argument(
        "--backend",
        metavar="NAME",
        help="只处理这个名字的后端（config.toml 的 [[backend]].name）；--test/--test-file 在配了多个后端时必填",
    )
    parser.add_argument("--test", metavar="TEXT", help="手动发一条文本到后端的默认群后退出")
    parser.add_argument(
        "--test-file", metavar="PATH", help="手动向后端的默认群发送一份文件后退出（验收文件发送链路）"
    )
    args = parser.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

    guard: socket.socket | None = None
    if not args.dry_run:
        guard = acquire_instance_lock()
        if guard is None:
            log(f"[error] 已有 agent 实例在运行（端口 {INSTANCE_LOCK_PORT} 被占用），本进程退出")
            return 3

    try:
        cfg = load_config()
    except (ConfigError, tomllib.TOMLDecodeError) as exc:
        print(f"[错误] config.toml：{exc}", file=sys.stderr)
        return 1
    if args.backend:
        try:
            cfg = restrict_backends(cfg, args.backend)
        except ConfigError as exc:
            print(f"[错误] {exc}", file=sys.stderr)
            return 1
    if (args.test or args.test_file) and len(cfg["backends"]) > 1:
        print(
            "[错误] 配了多个后端：--test / --test-file 必须用 --backend 指定发到哪一个后端的默认群",
            file=sys.stderr,
        )
        return 1

    log(
        f"agent 启动：{len(cfg['backends'])} 个后端，poll={cfg['poll_interval_seconds']}s "
        f"agent_id={cfg['backends'][0]['agent_id']}"
    )
    for backend in cfg["backends"]:
        log(
            f"  后端 [{backend['name']}] {backend['base_url']}{backend['prefix']}，"
            f"默认群「{backend['group_name']}」"
        )
    apply_ocr_setting(cfg)

    if args.test:
        backend = cfg["backends"][0]
        try:
            sender = WeChatSender()
            sender.send_text(backend["group_name"], args.test)
        except RuntimeError as exc:
            print(f"[错误] {exc}", file=sys.stderr)
            return 1
        log(f"测试消息已发送到「{backend['group_name']}」（后端 {backend['name']}），请在微信里确认")
        return 0

    if args.test_file:
        backend = cfg["backends"][0]
        file_path = Path(args.test_file).expanduser().resolve()
        if not file_path.is_file():
            print(f"[错误] 文件不存在：{file_path}", file=sys.stderr)
            return 1
        try:
            sender = WeChatSender()
            sender.send_file(backend["group_name"], str(file_path))
        except (RuntimeError, OSError) as exc:
            print(f"[错误] {exc}", file=sys.stderr)
            return 1
        log(f"测试文件已发送到「{backend['group_name']}」（后端 {backend['name']}）：{file_path.name}")
        return 0

    markers = load_markers()
    states = {
        backend["name"]: {"failures": 0, "retry_after": 0.0} for backend in cfg["backends"]
    }
    sender: WeChatSender | None = None
    rounds = 0
    while True:
        touch_liveness()
        if not args.dry_run:
            sender = ensure_sender(cfg, sender)
        try:
            run_round(cfg, markers, sender, args.dry_run, states, start=rounds)
        except Exception:
            log("[warn] 本轮执行异常，继续下一轮")
            log_exception()
        if args.once or args.dry_run:
            return 0
        rounds += 1
        time.sleep(cfg["poll_interval_seconds"])


if __name__ == "__main__":
    raise SystemExit(main())
