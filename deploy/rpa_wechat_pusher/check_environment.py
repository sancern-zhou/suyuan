# -*- coding: utf-8 -*-
"""离线便携包环境自检。

只读检查：不发送微信消息、不回执、不改后端队列状态（后端只调只读的 /status）。
双击 run-environment-check.bat，或：runtime\\python.exe -I check_environment.py
退出码 0 = 没有 FAIL（可以有 WARN）；1 = 存在 FAIL，按 FAIL 行处理后再测。
"""

from __future__ import annotations

import ctypes
import importlib
import importlib.metadata
import os
import platform
import re
import socket
import struct
import subprocess
import sys
import time
import traceback
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNTIME_DIR = ROOT / "runtime"
CONFIG_PATH = ROOT / "config.toml"
MANIFEST_PATH = ROOT / "MANIFEST.sha256"
TESTED_WECHAT_VERSION = "4.2.0.13"  # 4.2.0.12 起同系列线上发送通过
# 后端心跳比本机轮询间隔新得多，说明有 agent 正在拉同一后端
FRESH_HEARTBEAT_SECONDS = 120
# OCR 实测子进程硬超时：正常识别约 2 秒；个别机器 BitmapDecoder 无限阻塞，
# 进程级超时是唯一可靠兜底（进程内实测会把整个自检一起挂死）
OCR_PROBE_TIMEOUT_SECONDS = 30
# comtypes 的 typelib 生成缓存目录：按本机 typelib 现场生成，不参与完整性校验
COMTYPES_GEN_PREFIX = "runtime/Lib/site-packages/comtypes/gen/"
WHITELIST_HINT = (
    "把 runtime\\pythonw.exe、runtime\\python.exe、本目录和微信安装目录加入安全软件白名单"
)

# 发送链路用到的原生/第三方模块：失败 = agent 跑不起来
REQUIRED_PROBES = (
    "httpx",
    "psutil",
    "pyperclip",
    "colorama",
    "numpy",
    "Pillow",
    "cryptography",
    "zstandard",
    "pywin32",
    "uiautomation",
    "comtypes",
    "wechatauto",
    "winsdk",
)
# wechatauto 朋友圈/媒体功能的依赖，推送链路不调用：失败只告警
OPTIONAL_PROBES = ("opencv", "pyautogui", "imageio-ffmpeg")

SECURITY_SOFTWARE = {
    "360": {"zhudongfangyu.exe", "360tray.exe", "360safe.exe", "360sd.exe"},
    "火绒": {"hipstray.exe", "hipsmain.exe", "hipsdaemon.exe"},
    "腾讯电脑管家": {"qqpctray.exe", "qqpcrtp.exe"},
}
CJK_FONTS = ("msyh.ttc", "msyhbd.ttc", "simhei.ttf", "simsun.ttc", "Deng.ttf", "msjh.ttc")
NATIVE_HINT = "（pyd/dll 加载失败通常是 VC++ 运行库或系统组件缺失；先看「包完整性」一节）"

FAILS = 0
WARNS = 0


def emit(text: str = "") -> None:
    # 导入 wechatauto 时它会替换 sys.stdout，此前攒在块缓冲里的输出会丢：逐行立即 flush
    print(text, flush=True)


def report(level: str, title: str, detail: str = "") -> None:
    global FAILS, WARNS
    if level == "FAIL":
        FAILS += 1
    elif level == "WARN":
        WARNS += 1
    emit(f"[{level}] {title}" + (f"：{detail}" if detail else ""))


def section(title: str) -> None:
    emit(f"\n== {title} ==")


def run_section(title: str, func, *args):
    """跑一节检查；检查自身的意外异常记为 FAIL，不让它中断后面的检查。"""
    section(title)
    try:
        return func(*args)
    except Exception:
        report("FAIL", f"{title}检查出错", "".join(traceback.format_exception_only(sys.exception())))
        return None


def probe(title: str, func, warn_only: bool = False) -> None:
    """跑一项检查。func 返回说明文字；抛异常按级别记 FAIL 或 WARN，不让单项中断整体。"""
    try:
        detail = func()
    except Exception as exc:  # 自检要跑完，异常转成结论
        text = f"{type(exc).__name__}: {exc}"
        if isinstance(exc, (ImportError, OSError)) and "DLL" in str(exc):
            text += NATIVE_HINT
        report("WARN" if warn_only else "FAIL", title, text)
        return
    report("PASS", title, detail)


# ---------------------------------------------------------------------------
# 各项检查
# ---------------------------------------------------------------------------

def check_runtime() -> None:
    bits = struct.calcsize("P") * 8
    if bits != 64:
        report("FAIL", "Python 位数", f"{bits} 位；微信 4.x 是 64 位进程，必须用 64 位 Python")
    if Path(sys.executable).resolve().parent != RUNTIME_DIR.resolve():
        report("WARN", "未使用包内 runtime", f"当前解释器 {sys.executable}，结果不代表 agent 的实际环境")
    if not (RUNTIME_DIR / "pythonw.exe").is_file():
        report("FAIL", "runtime\\pythonw.exe 缺失", "看门狗靠它无窗口拉起 agent；请重新解压安装包")
    report("PASS", "Python", f"{platform.python_version()} {bits} 位，解释器 {sys.executable}")


def check_layout() -> None:
    missing = [
        name
        for name in (
            "agent.py",
            "watchdog.py",
            "wechat_gui.py",
            "wechat_window.py",
            "config.example.toml",
            os.path.join("winsdk_shim", "winsdk", "__init__.py"),
        )
        if not (ROOT / name).is_file()
    ]
    if missing:
        report("FAIL", "包内文件缺失", "、".join(missing))

    def import_sources() -> str:
        import agent  # noqa: F401
        import control  # noqa: F401
        import watchdog  # noqa: F401

        return "agent.py / watchdog.py / control.py"

    probe("包内源码可导入", import_sources)


def check_integrity() -> None:
    import hashlib

    if not MANIFEST_PATH.is_file():
        report("WARN", "缺少 MANIFEST.sha256", "跳过包完整性校验")
        return
    missing: list[str] = []
    changed: list[str] = []
    count = 0
    skipped = 0
    for line in MANIFEST_PATH.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        digest, _, rel = line.partition(" ")
        rel = rel.lstrip("*").strip()
        if rel.replace("\\", "/").startswith(COMTYPES_GEN_PREFIX):
            # comtypes 按本机 typelib 现生成的缓存：跑一次自检/agent 就会重写，
            # 与构建机哈希必然不一致；损坏或缺失它也会自动重建，不纳入校验
            skipped += 1
            continue
        count += 1
        path = ROOT / rel
        if not path.is_file():
            missing.append(rel)
            continue
        with path.open("rb") as handle:
            if hashlib.file_digest(handle, "sha256").hexdigest() != digest:
                changed.append(rel)
    if not missing and not changed:
        report("PASS", "包完整性", f"{count} 个文件与构建清单一致（另跳过 {skipped} 个 comtypes 运行时缓存）")
        return
    if missing:
        report(
            "FAIL",
            f"{len(missing)} 个文件缺失",
            "常见于杀毒软件误隔离或解压不完整；加白名单后重新解压。例如：" + "、".join(missing[:5]),
        )
    if changed:
        report(
            "FAIL",
            f"{len(changed)} 个文件被改动",
            "与构建清单不一致；除非是手工改过源码，否则请重新解压。例如：" + "、".join(changed[:5]),
        )


def _version(distribution: str) -> str:
    return f"{distribution} {importlib.metadata.version(distribution)}"


def _pillow() -> str:
    import PIL
    from PIL import Image, ImageGrab

    Image.new("RGB", (4, 4)).getpixel((0, 0))
    # 截屏只取尺寸不落盘：OCR 兜底靠它抓屏
    width, height = ImageGrab.grab().size
    return f"Pillow {PIL.__version__}，截屏 {width}x{height}"


def _pywin32() -> str:
    import pythoncom
    import pywintypes  # noqa: F401
    import win32api  # noqa: F401
    import win32clipboard  # noqa: F401
    import win32con  # noqa: F401
    import win32crypt  # noqa: F401
    import win32gui
    import win32process  # noqa: F401
    import win32ui  # noqa: F401

    win32gui.GetDesktopWindow()
    return _version("pywin32") + "，窗口/剪贴板/COM 模块可用"


def _uiautomation() -> str:
    import uiautomation as auto

    # 与 wechatauto 驱动初始化相同的调用；只读 UIA 根节点，不触碰微信窗口
    auto.InitializeUIAutomationInCurrentThread()
    name = auto.GetRootControl().Name
    return f"uiautomation {importlib.metadata.version('uiautomation')}，UIA 已初始化，桌面根节点「{name}」可访问"


def _comtypes() -> str:
    import comtypes
    import comtypes.client

    comtypes.client.GetModule("UIAutomationCore.dll")
    return f"comtypes {comtypes.__version__}，UIAutomationCore 类型库可用"


def _wechatauto() -> str:
    import logging

    import wechatauto
    from wechatauto.guia import WeChatGUI  # noqa: F401
    from wechatauto.uia_driver import WeChatUIA  # noqa: F401

    # wechatauto 把根 logger 设成 DEBUG，不压一下 httpx 每次请求都会在这里刷一行
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return f"wechatauto-replica {wechatauto.__version__} 导入正常"


def _winsdk() -> str:
    import agent

    agent.ensure_winsdk_shim()
    import winsdk.windows.graphics.imaging  # noqa: F401
    import winsdk.windows.media.ocr  # noqa: F401
    import winsdk.windows.storage  # noqa: F401

    return "winsdk_shim → winrt 转发正常"


def _opencv() -> str:
    import cv2
    import numpy as np

    gray = cv2.cvtColor(np.zeros((4, 4, 3), dtype=np.uint8), cv2.COLOR_BGR2GRAY)
    return f"opencv {cv2.__version__}，图像转换 {gray.shape}"


def _pyautogui() -> str:
    import pyautogui

    return f"pyautogui {pyautogui.__version__}，屏幕 {pyautogui.size()}"


def _ffmpeg() -> str:
    import imageio_ffmpeg

    exe = Path(imageio_ffmpeg.get_ffmpeg_exe())
    if not exe.is_file():
        raise FileNotFoundError(str(exe))
    return f"imageio-ffmpeg {importlib.metadata.version('imageio-ffmpeg')}，{exe.name}"


PROBES = {
    "httpx": lambda: _version("httpx"),
    "psutil": lambda: _version("psutil"),
    "pyperclip": lambda: _version("pyperclip"),
    "colorama": lambda: _version("colorama"),
    "numpy": lambda: _version("numpy"),
    "Pillow": _pillow,
    "cryptography": lambda: _version("cryptography"),
    "zstandard": lambda: _version("zstandard"),
    "pywin32": _pywin32,
    "uiautomation": _uiautomation,
    "comtypes": _comtypes,
    "wechatauto": _wechatauto,
    "winsdk": _winsdk,
    "opencv": _opencv,
    "pyautogui": _pyautogui,
    "imageio-ffmpeg": _ffmpeg,
}


def check_imports() -> None:
    for name in REQUIRED_PROBES:
        probe(name, PROBES[name])
    for name in OPTIONAL_PROBES:
        probe(f"{name}（推送链路不依赖）", PROBES[name], warn_only=True)


def _ocr_probe_child(font_path: str) -> int:
    """--ocr-probe 子进程模式：只实测 WinRT OCR 全链路，结果标记打在 stderr。

    不走 wechatauto 的 ScreenOCR 封装：它把一切异常吞成空结果，且自带的 8 秒
    wait_for 在调用阻塞事件循环时永远不触发（BitmapDecoder.create_async 即此
    症）。直接跑同一条 WinRT 调用链才能测出真实挂点；标记打 stderr 是因为
    wechatauto 导入会替换 sys.stdout（见 emit 的注释），stderr 不受影响。
    """
    import asyncio
    import tempfile

    from PIL import Image, ImageDraw, ImageFont

    import agent

    agent.ensure_winsdk_shim()
    from winsdk.windows.graphics.imaging import BitmapDecoder
    from winsdk.windows.media.ocr import OcrEngine
    from winsdk.windows.storage import StorageFile

    image = Image.new("RGB", (640, 140), "white")
    draw = ImageDraw.Draw(image)
    draw.text((30, 30), "微信 告警推送", font=ImageFont.truetype(font_path, 56), fill="black")

    async def _run() -> list[str]:
        fd, tmp = tempfile.mkstemp(suffix=".png", prefix="wechat_pusher_ocr_probe_")
        os.close(fd)
        try:
            image.save(tmp)
            f = await StorageFile.get_file_from_path_async(tmp)
            s = await f.open_async(0)
            try:
                dec = await BitmapDecoder.create_async(s)
                bmp = await dec.get_software_bitmap_async()
                eng = OcrEngine.try_create_from_user_profile_languages()
                if eng is None:
                    return []
                res = await eng.recognize_async(bmp)
                return [line.text for line in res.lines]
            finally:
                s.close()
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass

    try:
        lines = asyncio.run(asyncio.wait_for(_run(), timeout=OCR_PROBE_TIMEOUT_SECONDS))
    except Exception as exc:
        print(f"OCR_PROBE_ERROR {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1
    joined = "".join("".join(line.split()) for line in lines)
    if "微信" in joined:
        print(f"OCR_PROBE_OK {joined[:24]}", file=sys.stderr, flush=True)
        return 0
    print(f"OCR_PROBE_EMPTY {joined[:24]!r}", file=sys.stderr, flush=True)
    return 0


def check_ocr(cfg: dict | None) -> None:
    """OCR 兜底实测：独立子进程跑 WinRT OCR，进程级硬超时兜底。

    OCR 失败时不报错、只返回空，所以必须真识别一次才能判断可用；而个别机器
    该调用链无限阻塞（线上实测），故自检自身必须与 OCR 隔离在两个进程里。
    config.toml 设了 enable_ocr=false（OCR 兜底停用）时跳过实测。
    """
    if cfg is not None and not cfg.get("enable_ocr", True):
        report("PASS", "中文 OCR 兜底", "enable_ocr=false：OCR 兜底已停用，发送仅用 UIA，跳过实测")
        return
    if cfg is None:
        report("WARN", "中文 OCR 兜底", "config.toml 未就绪，跳过实测")
        return
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    font = next((fonts / name for name in CJK_FONTS if (fonts / name).is_file()), None)
    if font is None:
        report("WARN", "未找到中文字体", "跳过 OCR 实测。中文 OCR 语言通常随中文语言包安装，见下方提示")
        return
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve()), "--ocr-probe", str(font)],
            capture_output=True,
            timeout=OCR_PROBE_TIMEOUT_SECONDS,
        )
        stderr = proc.stderr.decode("utf-8", errors="replace")
    except subprocess.TimeoutExpired:
        report(
            "WARN",
            "OCR 兜底实测超时",
            f"WinRT OCR 调用在本机挂起（子进程 {OCR_PROBE_TIMEOUT_SECONDS} 秒无结果）。"
            "UIA 偶发失败触发兜底时 agent 会冻结到看门狗强杀重启；建议在 config.toml 的 "
            "[wechat] 段加 enable_ocr = false 后 run-restart.bat，发送改用纯 UIA，其余行为不变",
        )
        return
    except OSError as exc:
        report("WARN", "OCR 兜底子进程启动失败", f"{type(exc).__name__}: {exc}")
        return
    for line in stderr.splitlines():
        line = line.strip()
        if line.startswith("OCR_PROBE_OK"):
            report("PASS", "中文 OCR 兜底", "识别出 " + line[len("OCR_PROBE_OK"):].strip())
            return
        if line.startswith("OCR_PROBE_EMPTY"):
            report(
                "WARN",
                "OCR 实测未识别出测试文字",
                f"结果 {line[len('OCR_PROBE_EMPTY'):].strip()}。UIA 偶发失败时的 OCR 兜底不可用，"
                "发送成功率下降：设置 → 时间和语言 → 语言 → 添加「中文(简体)」并安装其光学字符识别",
            )
            return
        if line.startswith("OCR_PROBE_ERROR"):
            report("WARN", "OCR 兜底实测失败", line[len("OCR_PROBE_ERROR"):].strip() + NATIVE_HINT)
            return
    tail = "；".join(stderr.splitlines()[-3:]) or "（无输出）"
    report("WARN", "OCR 兜底实测无结论", f"子进程退出码 {proc.returncode}：{tail}")


def _file_version(path: str) -> str | None:
    version = ctypes.windll.version
    size = version.GetFileVersionInfoSizeW(path, None)
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(path, 0, size, data):
        return None
    pointer = ctypes.c_void_p()
    length = wintypes.UINT()
    if not version.VerQueryValueW(data, "\\", ctypes.byref(pointer), ctypes.byref(length)):
        return None
    words = ctypes.cast(pointer, ctypes.POINTER(ctypes.c_uint32))[:4]
    if words[0] != 0xFEEF04BD:  # VS_FIXEDFILEINFO 的签名；对不上说明读到的不是版本信息
        return None
    ms, ls = words[2], words[3]  # 偏移 0、4 是签名和结构版本，文件版本在 8、12
    return ".".join(str(part) for part in (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF))


def _running_names() -> set[str]:
    import psutil

    return {(proc.info["name"] or "").lower() for proc in psutil.process_iter(["name"])}


def check_wechat() -> None:
    import psutil

    from wechat_window import Win32WindowApi, select_personal_wechat_main

    processes = [
        proc
        for proc in psutil.process_iter(["name", "exe"])
        if (proc.info["name"] or "").lower() == "weixin.exe"
    ]
    if not processes:
        report("FAIL", "个人微信未运行", "请先登录微信电脑版 4.x（进程名 Weixin.exe），再重新自检")
        return
    versions = sorted(
        {_file_version(proc.info["exe"]) for proc in processes if proc.info["exe"]} - {None}
    )
    tested_series = TESTED_WECHAT_VERSION.rsplit(".", 1)[0] + "."  # 4.2.：小版本升级不影响适配
    if versions and all(not version.startswith(tested_series) for version in versions):
        report(
            "WARN",
            "微信版本 " + "、".join(versions) + " 未实测",
            f"实测通过的是 {TESTED_WECHAT_VERSION}；其他版本先用 run-test.bat 向文件传输助手验证，"
            "并在微信设置里关闭自动升级",
        )
    else:
        report("PASS", "个人微信进程", f"Weixin.exe x{len(processes)}，版本 {'、'.join(versions) or '未知'}")

    # 只读枚举：不恢复、不置前（恢复发生在 agent 实际发送前）
    windows = Win32WindowApi().list_windows()
    if select_personal_wechat_main(windows):
        report("PASS", "个人微信主窗口", "可见，可直接用于发送")
    elif select_personal_wechat_main(windows, visible_only=False):
        report("PASS", "个人微信主窗口", "已最小化或隐藏到托盘，agent 发送前会自动恢复")
    else:
        report("FAIL", "未找到个人微信主窗口", "微信可能停在登录页；登录后保持微信在后台即可")


def check_desktop() -> None:
    names = _running_names()
    session_id = wintypes.DWORD()
    ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session_id))
    if session_id.value == 0:
        report("FAIL", "运行在 Session 0", "agent 需要交互桌面会话，不能作为 Windows 服务运行")
    if "logonui.exe" in names:
        report("WARN", "桌面当前已锁定", "锁屏状态下无法向微信注入输入；解锁后 agent 会自动补发积压消息")
    else:
        report("PASS", "桌面会话", f"未锁屏，会话 {session_id.value}")
    if os.environ.get("SESSIONNAME", "").lower().startswith("rdp"):
        report(
            "WARN",
            "当前是远程桌面会话",
            "断开 RDP 连接会停掉 UI 自动化；需要无人值守时用 tscon 把会话切回控制台再断开（见 README）",
        )
    for label, exes in SECURITY_SOFTWARE.items():
        if not exes & names:
            continue
        consequence = (
            "wechatauto 会写微信进程内存来激活无障碍树，容易被判为威胁强杀，agent 会反复消失"
            if label == "360"
            else "若 agent 反复消失（data\\watchdog.log 有反复拉起记录），说明被它查杀了"
        )
        report("WARN", f"检测到 {label}", f"{consequence}；{WHITELIST_HINT}")


def _power_index(subgroup: str, setting: str) -> tuple[int | None, int | None]:
    """电源设置当前的（接电秒数, 电池秒数）；解析不了返回 (None, None)。"""
    out = subprocess.run(
        ["powercfg", "/query", "SCHEME_CURRENT", subgroup, setting],
        capture_output=True,
        timeout=15,
    ).stdout.decode("mbcs", "replace")
    values = [int(item, 16) for item in re.findall(r"0x([0-9a-fA-F]{8})", out)]
    if len(values) < 2:
        return None, None
    return values[-2], values[-1]  # 输出末两行依次是交流、直流电源设置索引


def check_power() -> None:
    try:
        ac, dc = _power_index("SUB_SLEEP", "STANDBYIDLE")
    except (OSError, subprocess.SubprocessError) as exc:
        report("WARN", "电源计划读取失败", f"{type(exc).__name__}；请手工确认电源计划不会睡眠")
        return
    if ac is None:
        report("WARN", "电源计划解析失败", "请手工确认电源计划「睡眠」时间为从不")
        return
    timers = [f"{label}{value // 60} 分钟" for label, value in (("接电 ", ac), ("用电池 ", dc)) if value]
    if timers:
        report(
            "WARN",
            "电源计划会自动睡眠",
            f"{'、'.join(timers)}后睡眠；电脑睡眠后 agent 停摆、微信掉线。把睡眠设为从不（关屏幕不影响发送）",
        )
    else:
        report("PASS", "电源计划", "接电与电池下均不自动睡眠")


def check_config() -> dict | None:
    """配置校验直接走 agent.load_config()：自检放行的就是 agent 实际加载的那份。"""
    import agent

    if not CONFIG_PATH.is_file():
        report("FAIL", "缺少 config.toml", "把 config.example.toml 复制为 config.toml 并填写（edit-config.bat）")
        return None
    try:
        cfg = agent.load_config()
    except (ValueError, agent.ConfigError, OSError) as exc:
        report("FAIL", "config.toml 不可用", f"{type(exc).__name__}: {exc}")
        return None
    for backend in cfg["backends"]:
        token = backend["token"]
        masked = f"{token[:4]}…（共 {len(token)} 位）" if len(token) > 8 else "***"
        report(
            "PASS",
            f"后端 [{backend['name']}] 配置",
            f"{backend['base_url']}{backend['prefix']}，token {masked}，默认群「{backend['group_name']}」",
        )
        if backend["group_name"] == "filehelper":
            report(
                "WARN",
                f"后端 [{backend['name']}] 默认群仍是 filehelper（文件传输助手）",
                "这是验证配置：确认发送正常后把 group_name 改成真实群名，再 run-restart.bat 重启。"
                "常驻时用 filehelper，这个后端的消息只会发给你自己",
            )
    report(
        "PASS",
        "config.toml",
        f"共 {len(cfg['backends'])} 个后端，OCR 兜底{'启用' if cfg['enable_ocr'] else '停用'}",
    )
    return cfg


def check_local_processes() -> bool:
    """返回本目录的 agent 是否在运行。"""
    import control

    agents = control.find_processes("agent")
    watchdogs = control.find_processes("watchdog")
    if agents:
        pids = "、".join(str(proc.pid) for proc in agents)
        report("PASS", "本机 agent 已在运行", f"PID {pids}；修改 config.toml 后要 run-restart.bat 才生效")
    elif watchdogs:
        report("WARN", "看门狗在运行但 agent 不在", "看门狗 10 分钟内会自动拉起；要立刻生效用 run-start.bat")
    else:
        report("PASS", "本目录的 agent 未运行", "首次部署的正常状态；自检通过后用 run-start.bat 启动")
    guard = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    import agent

    port = agent.INSTANCE_LOCK_PORT
    try:
        guard.bind(("127.0.0.1", port))
        report("PASS", f"单实例端口 {port} 空闲")
    except OSError:
        if agents:
            report("PASS", f"单实例端口 {port}", "已被本机 agent 占用（正常）")
        else:
            report("WARN", f"单实例端口 {port} 被占用", "本目录没有 agent 在跑：要么是本机其他目录的另一套 agent，"
                  "要么是别的程序占了端口；agent 启动会立即退出")
    finally:
        guard.close()
    return bool(agents)


def check_backend(cfg: dict, local_agent_running: bool) -> None:
    """逐个后端查只读状态接口：可达性、鉴权、积压，以及是否已有别的 agent 在轮询。"""
    import agent

    for backend in cfg["backends"]:
        _check_one_backend(agent, backend, local_agent_running)


def _check_one_backend(agent, backend: dict, local_agent_running: bool) -> None:
    import httpx

    name = backend["name"]
    where = f"{backend['base_url']}{backend['prefix']}"

    # 公网入口偶发 502（线上常态抖动，agent 自己也会逐次重试）：隔几秒重试，别把一次抖动判成失败
    response = None
    error = ""
    for attempt in range(4):
        try:
            response = httpx.get(
                agent.status_url(backend),
                headers=agent.http_headers(backend),
                timeout=10,
            )
            error = ""
            if response.status_code == 200:
                break
        except httpx.HTTPError as exc:
            error = type(exc).__name__
        if attempt < 3:
            time.sleep(3)
    if response is None:
        report("FAIL", f"后端 [{name}] 不可达", f"{where}：{error}（连续 4 次失败；检查网络、VPN、代理）")
        return
    hints = {
        401: "token 不正确，核对 config.toml 里这个后端的 token 与后端配置的推送令牌",
        403: "后端未启用推送接口（后端未配置推送令牌/接口前缀，或改完没重启 web）",
    }
    if response.status_code != 200:
        transient = "；入口持续抖动，过几分钟重新自检，并确认后端 web/worker 都在运行" if response.status_code >= 500 else ""
        report("FAIL", f"后端 [{name}] 返回 {response.status_code}", hints.get(response.status_code, "稍后重试") + transient)
        return
    data = response.json()
    heartbeat = data.get("agent") or {}
    seen = str(heartbeat.get("last_seen_at") or "")
    agent_id = str((heartbeat.get("agent") or {}).get("agent_id") or "")
    summary = f"待发 {data.get('pending_count')} 条，失败归档 {data.get('failed_count')} 条，最近心跳 {seen or '无'}"
    try:
        age = (datetime.now() - datetime.fromisoformat(seen)).total_seconds()
    except ValueError:
        age = None
    if age is not None and age < -FRESH_HEARTBEAT_SECONDS:
        report("WARN", f"后端 [{name}] 时钟与本地不一致", f"心跳时间 {seen} 晚于本机 {-int(age)} 秒，无法据此判断是否有别的 agent 在轮询；{summary}")
        return
    age = max(0.0, age) if age is not None else None
    if age is not None and age < FRESH_HEARTBEAT_SECONDS:
        if local_agent_running:
            report("PASS", f"后端 [{name}] 可达", summary + "（本机 agent 心跳正常）")
        elif agent_id and agent_id.lower() != socket.gethostname().lower():
            report(
                "WARN",
                f"后端 [{name}] 显示另一台电脑的 agent 仍在轮询",
                f"agent_id={agent_id}，{int(age)} 秒前。同一后端同一时刻只能有一个 agent："
                "两台同时运行会重复发群或互相抢消息。先在旧电脑运行 run-stop.bat（并卸载其登录自启），再启动本机",
            )
        else:
            report(
                "WARN",
                f"后端 [{name}] 显示有 agent 在轮询，但本目录没有 agent 在跑",
                f"{int(age)} 秒前，agent_id={agent_id or '（旧版 agent 未上报）'}；"
                "是本机其他目录或旧电脑上的实例，请先停掉它再启动本目录的 agent",
            )
    else:
        report("PASS", f"后端 [{name}] 可达", summary + "；当前没有 agent 在轮询")
        if data.get("pending_count"):
            emit(f"[INFO] 启动后积压的 {data.get('pending_count')} 条会依次补发进群")


def check_writable() -> None:
    data_dir = ROOT / "data"
    try:
        data_dir.mkdir(exist_ok=True)
        probe_file = data_dir / ".write_test"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink()
        report("PASS", "本目录可写", "日志、心跳、发送标记都落在 data/")
    except OSError as exc:
        report("FAIL", "本目录不可写", f"{type(exc).__name__}: {exc}；把整个目录放到当前用户可写的位置")

    def layout_state() -> str:
        from wechatauto.guia import _layout_path

        if Path(_layout_path()).is_file():
            return "本机已有布局校准缓存，发送时直接加载"
        return "本机还没有布局校准缓存：首次发送会自动校准（约数秒，期间会点击微信窗口），属正常现象"

    probe("微信布局校准缓存", layout_state, warn_only=True)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    if args and args[0] == "--ocr-probe":
        # 子进程模式（由 check_ocr 拉起）：只实测 WinRT OCR，结果标记打在 stderr
        if len(args) < 2:
            print("OCR_PROBE_ERROR 缺少字体路径参数", file=sys.stderr, flush=True)
            return 2
        return _ocr_probe_child(args[1])
    started = time.time()
    emit(f"微信群推送 agent — 环境自检\n目录：{ROOT}")
    run_section("运行时", check_runtime)
    run_section("包结构", check_layout)
    run_section("包完整性", check_integrity)
    run_section("依赖（发送链路）", check_imports)
    cfg = run_section("配置", check_config)
    run_section("OCR 兜底", check_ocr, cfg)
    run_section("微信", check_wechat)
    run_section("桌面与安全软件", check_desktop)
    run_section("电源", check_power)
    run_section("目录权限", check_writable)
    running = run_section("本机进程", check_local_processes) or False
    if cfg is None:
        section("后端")
        report("FAIL", "跳过后端检查", "config.toml 未就绪")
    else:
        run_section("后端", check_backend, cfg, running)

    section("结论")
    emit(f"耗时 {time.time() - started:.1f} 秒")
    if FAILS:
        emit(f"自检未通过：{FAILS} 项失败，{WARNS} 项警告。按上面标 [FAIL] 的行处理后重新运行。")
        return 1
    emit(f"自检通过：{WARNS} 项警告。下一步见 README「部署步骤」。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
