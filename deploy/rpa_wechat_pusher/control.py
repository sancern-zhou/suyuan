# -*- coding: utf-8 -*-
"""推送 agent 的启停与登录自启管理（由 run-*.bat 调用；离线便携包与 venv 部署通用）。

    python control.py start [--force]   后台启动看门狗（约 30 秒后自动拉起 agent）
                                       # 任一后端显示别的 agent 还在轮询时拒绝启动，--force 跳过该检查
    python control.py stop      停止本目录的 agent 与看门狗
    python control.py restart   改完 config.toml 后重启（agent 只在启动时读配置）
    python control.py status    本机进程、心跳、日志尾部与各后端积压
    python control.py autostart install | remove   （不带参数 = 查看）

只管理本目录的进程：按「解释器位于本目录内 + 脚本名」匹配（watchdog.find_processes），
不影响其他目录部署的 agent。
"""

from __future__ import annotations

import ctypes
import os
import socket
import subprocess
import sys
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

import httpx
import psutil

import agent
import watchdog
from watchdog import find_processes

ROOT = Path(__file__).resolve().parent
# agent 每 15 秒轮询一次（每次轮询都刷后端心跳）；这么久没心跳就认为没有 agent 在拉
FOREIGN_AGENT_SECONDS = 90
# DETACHED_PROCESS | CREATE_NO_WINDOW：与看门狗拉起 agent 用同一组标志
DETACHED_FLAGS = 0x00000008 | 0x08000000
CSIDL_STARTUP = 0x0007


def _points_here(path: str) -> bool:
    """某个路径（解释器、快捷方式目标或工作目录）是否位于本目录内。"""
    prefix = os.path.normcase(str(ROOT)) + os.sep
    return bool(path) and os.path.normcase(os.path.abspath(path)).startswith(prefix)


def _describe(procs: list) -> str:
    parts = []
    for proc in procs:
        try:
            started = datetime.fromtimestamp(proc.create_time()).strftime("%m-%d %H:%M:%S")
        except psutil.Error:
            started = "启动时间未知"
        parts.append(f"PID {proc.pid}（{started} 启动）")
    return "、".join(parts) or "未运行"


def _kill(procs: list) -> list:
    """先子后父杀进程树（venv launcher 的真实解释器是子进程），返回 10 秒后仍存活的。"""
    for proc in procs:
        try:
            for child in proc.children(recursive=True):
                child.kill()
        except psutil.Error:
            pass
        try:
            proc.kill()
        except psutil.Error:
            pass
    _, alive = psutil.wait_procs(procs, timeout=10)
    return alive


def backend_heartbeat_age(backend: dict) -> tuple[float | None, str]:
    """后端记录的最近一次 agent 心跳（距今秒数, 上报的 agent_id）。

    后端不可达、时钟与本地差得离谱等无法判断的情况返回 (None, "")。
    """
    try:
        response = httpx.get(
            agent.status_url(backend),
            headers=agent.http_headers(backend),
            timeout=10,
        )
        if response.status_code != 200:
            return None, ""
        heartbeat = response.json().get("agent") or {}
        agent_id = str((heartbeat.get("agent") or {}).get("agent_id") or "")
        age = (datetime.now() - datetime.fromisoformat(str(heartbeat.get("last_seen_at") or ""))).total_seconds()
    except (httpx.HTTPError, ValueError, AttributeError):
        return None, ""
    return (None, agent_id) if age < -FOREIGN_AGENT_SECONDS else (max(0.0, age), agent_id)


def cmd_start(force: bool = False, resumed: bool = False) -> int:
    try:
        cfg = agent.load_config()
    except (agent.ConfigError, ValueError, OSError) as exc:
        print(f"[错误] config.toml：{exc}")
        return 1
    for backend in cfg["backends"]:
        print(
            f"后端 [{backend['name']}] {backend['base_url']}{backend['prefix']}，"
            f"默认群「{backend['group_name']}」"
        )
    watchdogs = find_processes("watchdog")
    if watchdogs:
        print(f"看门狗已在运行：{_describe(watchdogs)}")
        print("agent 不在时，看门狗会在下一轮巡检（10 分钟内）拉起。")
        return 0
    # 单实例锁只在同一台电脑内生效。首次启动前逐个后端看心跳：还有别的 agent 在拉
    # 同一后端就拒绝，否则两台电脑（或本机两套目录）会重复发群、互相抢消息。
    # 重启本目录自己的 agent 不算。
    if not resumed and not find_processes("agent"):
        foreign: list[tuple[str, float, str]] = []
        unknown: list[str] = []
        for backend in cfg["backends"]:
            age, agent_id = backend_heartbeat_age(backend)
            if age is None:
                unknown.append(backend["name"])
            elif age < FOREIGN_AGENT_SECONDS:
                foreign.append((backend["name"], age, agent_id))
        if foreign and not force:
            name, age, agent_id = foreign[0]
            where = (
                "本机其他目录"
                if agent_id.lower() == socket.gethostname().lower()
                else f"另一台电脑（agent_id={agent_id or '未上报'}）"
            )
            print(f"[错误] 后端 [{name}] 显示 {where} 的 agent {int(age)} 秒前还在轮询，拒绝启动。")
            print("同一后端同一时刻只能有一个 agent：先在那边停掉（run-stop.bat 并移除登录自启），等一两分钟再启动。")
            print("确认那边已经停了、只是心跳还没过期，可执行：run-start.bat --force")
            return 1
        if unknown:
            print(
                f"后端 [{'、'.join(unknown)}] 暂时查不到状态（不可达或时钟不一致），"
                "跳过重复实例检查；agent 启动后会自行重试。"
            )
    pythonw = watchdog.agent_pythonw()
    if not pythonw.is_file():
        print(f"[错误] 找不到解释器 {pythonw}，请重新解压安装包")
        return 1
    subprocess.Popen([str(pythonw), "watchdog.py"], cwd=str(ROOT), creationflags=DETACHED_FLAGS)
    print("看门狗已在后台启动：约 30 秒后自动拉起 agent，之后每 10 分钟巡检一次。")
    print("查看状态用 run-status.bat，停止用 run-stop.bat。")
    return 0


def cmd_stop() -> int:
    watchdogs = find_processes("watchdog")
    agents = find_processes("agent")
    if not watchdogs and not agents:
        print("本目录没有正在运行的 agent 或看门狗。")
        return 0
    # 先停看门狗，否则它会在巡检时把 agent 重新拉起
    alive = _kill(watchdogs + agents)
    # 列进程与杀进程之间看门狗可能刚好拉起了新 agent，再扫一遍收尾
    alive += _kill(find_processes())
    if alive:
        print("[错误] 未能结束：" + _describe(alive))
        return 1
    stopped = [f"看门狗 {_describe(watchdogs)}" if watchdogs else "", f"agent {_describe(agents)}" if agents else ""]
    print("已停止：" + "，".join(part for part in stopped if part))
    print("队列里的消息留在后端，下次启动后继续补发。")
    return 0


def cmd_restart() -> int:
    resumed = bool(find_processes("agent"))  # 重启的是本目录自己正在跑的 agent
    cmd_stop()
    # 单实例锁端口随进程结束释放，稍等片刻再启动，避免新 agent 抢锁失败
    for _ in range(20):
        if not find_processes():
            break
        time.sleep(0.5)
    time.sleep(2)
    return cmd_start(resumed=resumed)


def _tail(path: Path, lines: int) -> list[str]:
    if not path.is_file():
        return []
    with path.open("rb") as handle:
        handle.seek(0, os.SEEK_END)
        handle.seek(max(0, handle.tell() - 16384))
        text = handle.read().decode("utf-8", errors="replace")
    tail = text.splitlines()[-lines:]
    return tail


def _liveness_age() -> str:
    path = ROOT / "data" / "agent_liveness"
    try:
        age = max(0, int(time.time() - path.stat().st_mtime))
    except OSError:
        return "无（本目录还没跑过 agent）"
    return f"{age} 秒前"


def _backend_status_line(backend: dict) -> str:
    label = f"后端 [{backend['name']}]"
    try:
        response = httpx.get(
            agent.status_url(backend),
            headers=agent.http_headers(backend),
            timeout=10,
        )
        if response.status_code != 200:
            return f"{label}：HTTP {response.status_code}（401 = token 不对，403 = 后端未启用推送接口）"
        data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        return f"{label}：查询失败 {type(exc).__name__}: {exc}"
    heartbeat = data.get("agent") or {}
    agent_id = (heartbeat.get("agent") or {}).get("agent_id") or "（旧版 agent 未上报）"
    return (
        f"{label}：待发 {data.get('pending_count')} 条，失败归档 {data.get('failed_count')} 条，"
        f"最近心跳 {heartbeat.get('last_seen_at') or '无'}（agent_id={agent_id}）"
    )


def cmd_status() -> int:
    agents = find_processes("agent")
    watchdogs = find_processes("watchdog")
    print(f"目录：{ROOT}")
    print(f"agent：{_describe(agents)}")
    print(f"存活心跳：{_liveness_age()}")
    print(f"看门狗：{_describe(watchdogs)}")
    try:
        cfg = agent.load_config()
    except (OSError, ValueError, agent.ConfigError) as exc:
        print(f"后端：config.toml 不可用（{exc}）")
    else:
        for backend in cfg["backends"]:
            print(_backend_status_line(backend))
    agent_log = _tail(ROOT / "data" / "agent.log", 8)
    if agent_log:
        print("\n--- data\\agent.log 末 8 行 ---")
        print("\n".join(agent_log))
    watchdog_log = _tail(ROOT / "data" / "watchdog.log", 5)
    if watchdog_log:
        print("\n--- data\\watchdog.log 末 5 行 ---")
        print("\n".join(watchdog_log))
    return 0


def _startup_dir() -> Path:
    buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
    get_folder = ctypes.windll.shell32.SHGetFolderPathW
    get_folder.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR]
    if get_folder(None, CSIDL_STARTUP, None, 0, buf) != 0:
        raise OSError("无法定位当前用户的「启动」目录")
    return Path(buf.value)


def _shell():
    import win32com.client

    return win32com.client.Dispatch("WScript.Shell")


def _configured_shortcut_name() -> str:
    """新建快捷方式用的文件名：取 config.toml [agent].autostart_shortcut，缺省用默认名。"""
    try:
        return agent.load_config()["autostart_shortcut"]
    except (OSError, ValueError, agent.ConfigError):
        return agent.DEFAULT_STARTUP_SHORTCUT


def _shortcuts_here() -> list[tuple[Path, object]]:
    """启动目录里指向本目录的快捷方式，不看文件名。

    文件名可配，早期按固定名「许昌微信群告警推送agent-看门狗」安装的快捷方式按目标
    路径照样认得：查看、卸载都找得到它，也不会重复装出第二个看门狗。
    """
    shell = _shell()
    found: list[tuple[Path, object]] = []
    for path in sorted(_startup_dir().glob("*.lnk")):
        link = shell.CreateShortcut(str(path))
        if _points_here(link.TargetPath) or _points_here(link.WorkingDirectory):
            found.append((path, link))
    return found


def cmd_autostart(action: str) -> int:
    installed = _shortcuts_here()
    if action == "remove":
        if not installed:
            print("未安装登录自启（启动目录里没有指向本目录的快捷方式）。")
            return 0
        for path, _link in installed:
            path.unlink()
        print(f"已移除登录自启：{'、'.join(path.name for path, _link in installed)}")
        return 0

    if action == "install":
        if installed:
            names = "、".join(path.name for path, _link in installed)
            print(f"登录自启已安装：{names}（指向本目录，无需重复安装）")
            return 0
        path = _startup_dir() / _configured_shortcut_name()
        if path.exists():
            # 同名快捷方式属于别的部署：不能覆盖掉别人的
            other = _shell().CreateShortcut(str(path))
            print(f"[错误] 启动目录里已有同名快捷方式「{path.name}」，不属于本目录：")
            print(f"  目标 {other.TargetPath}\n  目录 {other.WorkingDirectory}")
            print("不动它。在 config.toml 的 [agent] 段给 autostart_shortcut 换一个名字后重试。")
            return 1
        target = str(watchdog.agent_pythonw())
        if not Path(target).is_file():
            print(f"[错误] 找不到解释器 {target}，请重新解压安装包")
            return 1
        link = _shell().CreateShortcut(str(path))
        link.TargetPath = target
        link.Arguments = "watchdog.py"
        link.WorkingDirectory = str(ROOT)
        link.WindowStyle = 1
        link.Description = "微信群推送 agent 看门狗：登录后无窗口常驻，负责拉起并守护 agent"
        link.Save()
        print(f"已安装登录自启：{path}")
        print(f"  目标 {target} watchdog.py\n  工作目录 {ROOT}")
        print("下次登录 Windows 时看门狗自动启动并拉起 agent；要立刻运行请执行 run-start.bat。")
        return 0

    if installed:
        for path, link in installed:
            print(f"登录自启已安装：{path}")
            print(f"  目标 {link.TargetPath} {link.Arguments}\n  工作目录 {link.WorkingDirectory}")
    else:
        print("未安装登录自启。安装：run-autostart-install.bat")
    return 0


COMMANDS = {
    "start": cmd_start,
    "stop": cmd_stop,
    "restart": cmd_restart,
    "status": cmd_status,
}


def main(argv: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError):
            pass
    if not argv:
        print(__doc__)
        return 1
    command, *rest = (item.lower() for item in argv)
    force = "--force" in rest  # 仅 start 使用：跳过"别的 agent 还在轮询"的检查
    rest = [item for item in rest if item != "--force"]
    if command == "autostart":
        action = rest[0] if rest else "status"
        if action not in {"install", "remove", "status"}:
            print("用法：control.py autostart install | remove")
            return 1
        return cmd_autostart(action)
    if command not in COMMANDS:
        print(f"未知命令 {command}。可用：{', '.join(COMMANDS)}, autostart")
        return 1
    if command == "start":
        return cmd_start(force=force)
    return COMMANDS[command]()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
