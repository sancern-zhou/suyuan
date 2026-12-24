"""微信群推送 agent 看门狗（pythonw 常驻，无窗口）。

每 10 分钟检查一次：
- agent 进程缺失 → pythonw 无窗口拉起（覆盖误关窗口、安全软件杀进程、崩溃）。
- agent 进程在但存活心跳（data/agent_liveness 的 mtime）超过阈值未更新 →
  判定冻结在 UIA/网络调用里，杀掉进程树后重新拉起。2026-11-12 事故教训：
  agent 冻结 36h 期间进程与单实例锁都在，只查进程存在性发现不了。

心跳由 agent.py 每轮轮询、每条消息与每张附图处理前 touch。由登录自启启动。
只管本目录的进程：按「解释器位于本目录内 + 脚本名」识别，别的目录部署的
agent 不归它管。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent
LOG_PATH = ROOT / "data" / "watchdog.log"
LIVENESS_PATH = ROOT / "data" / "agent_liveness"
CHECK_INTERVAL_SECONDS = 600
# agent 正常单段操作上限远小于此值（单条文本 3 次重试×75s 内部总时限、
# 单张附图下载 2×30s + 3 次发送重试），心跳 10 分钟未更新必然是冻结而非繁忙
LIVENESS_STALE_SECONDS = 600


def log(message: str) -> None:
    line = f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}"
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def _interpreter_inside_root(argument: str) -> bool:
    """命令行首项（解释器路径）是否位于本目录内。"""
    return os.path.normcase(os.path.abspath(argument)).startswith(
        os.path.normcase(str(ROOT)) + os.sep
    )


def find_processes(*scripts: str) -> list[psutil.Process]:
    """本目录里正在运行的 agent.py / watchdog.py 进程。

    venv 部署下 pythonw 是 launcher + 真实解释器两层、命令行相同，各算一个。

    只认解释器路径落在本目录内的进程。不能按「命令行里含脚本名和目录名」模糊
    匹配：同一台电脑上别的目录再部署一套同名 agent 时，看门狗会把它当成自己的
    ——自己那个挂了不拉起，或因本目录心跳过期把它误杀。
    """
    wanted = {f"{name.lower()}.py" for name in (scripts or ("agent", "watchdog"))}
    found: list[psutil.Process] = []
    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            name = (proc.info["name"] or "").lower()
            args = proc.info["cmdline"] or []
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if name not in {"python.exe", "pythonw.exe"} or not args:
            continue
        if not _interpreter_inside_root(args[0]):
            continue
        if any(os.path.basename(arg).lower() in wanted for arg in args[1:]):
            found.append(proc)
    return found


def find_agent_procs() -> list[psutil.Process]:
    return find_processes("agent")


def agent_running() -> bool:
    return bool(find_agent_procs())


def liveness_stale_seconds() -> float | None:
    """存活心跳的陈旧秒数；文件缺失（旧版 agent 从未写过）返回 None 表示无法判定。"""
    try:
        return max(0.0, time.time() - LIVENESS_PATH.stat().st_mtime)
    except OSError:
        return None


def agent_pythonw() -> Path:
    """agent 解释器：venv 部署取 .venv 内的 pythonw；离线便携包（无 .venv，看门狗
    自身由随包 runtime/ 启动）取同目录的 pythonw。两者都不是时仍返回 .venv 路径，
    由 Popen 抛错，看门狗记"拉起失败"。"""
    venv_pythonw = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if venv_pythonw.exists():
        return venv_pythonw
    runtime_dir = (ROOT / "runtime").resolve()
    if Path(sys.executable).resolve().parent == runtime_dir:
        return runtime_dir / "pythonw.exe"
    return venv_pythonw


def kill_agent_tree(procs: list[psutil.Process]) -> None:
    # venv 的 pythonw.exe 是 launcher，真实解释器是其子进程且两层命令行相同；
    # 先杀子进程再杀父进程，避免子进程变孤儿继续占单实例锁端口
    for proc in procs:
        try:
            children = proc.children(recursive=True)
        except psutil.Error:
            children = []
        for child in children:
            try:
                child.kill()
            except psutil.Error:
                pass
        try:
            proc.kill()
        except psutil.Error:
            pass


def start_agent() -> None:
    subprocess.Popen(
        [str(agent_pythonw()), "agent.py"],
        cwd=str(ROOT),
        creationflags=0x00000008 | 0x08000000,  # DETACHED_PROCESS | CREATE_NO_WINDOW
    )


def main() -> None:
    log("看门狗启动")
    # 启动延迟：避开与应用自身启动的竞争（避免刚拉起又重复拉起）
    time.sleep(30)
    while True:
        procs = find_agent_procs()
        if not procs:
            try:
                start_agent()
                log("agent 不在运行，已拉起")
            except Exception as exc:
                log(f"拉起失败：{exc}")
        else:
            stale = liveness_stale_seconds()
            if stale is not None and stale > LIVENESS_STALE_SECONDS:
                log(f"agent 进程在但心跳已 {int(stale)}s 未更新，判定冻结，杀进程树后拉起新实例")
                kill_agent_tree(procs)
                time.sleep(5)  # 等单实例锁端口随进程死亡释放
                try:
                    start_agent()
                    log("冻结 agent 已替换为新实例")
                except Exception as exc:
                    log(f"拉起新实例失败：{exc}")
        time.sleep(CHECK_INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
