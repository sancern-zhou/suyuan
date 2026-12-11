"""Parent-exit watchdog: gating logic and the real cascade behaviour on Windows.

The integration scenario mirrors the production leak: parent (service wrapper)
→ middle process (uvicorn supervisor / app.worker) → spawned grandchild
(uvicorn workers). Killing only the parent must take the whole tree down.
"""
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from app.utils import parent_watchdog
from app.utils.parent_watchdog import WATCHDOG_ENV_VAR, arm_parent_exit_watchdog


@pytest.fixture(autouse=True)
def reset_armed_flag():
    parent_watchdog._armed = False
    yield
    parent_watchdog._armed = False


def test_watchdog_disabled_without_opt_in(monkeypatch):
    """默认关闭：测试、CLI、开发 shell 与 Linux nohup setsid 部署都不受影响。"""
    import threading

    monkeypatch.delenv(WATCHDOG_ENV_VAR, raising=False)
    arm_parent_exit_watchdog()
    assert not any(thread.name == "parent-exit-watchdog" for thread in threading.enumerate())


def test_watchdog_arms_once_only(monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows-only watchdog")
    import threading

    monkeypatch.setenv(WATCHDOG_ENV_VAR, "1")
    arm_parent_exit_watchdog()
    arm_parent_exit_watchdog()
    threads = [t for t in threading.enumerate() if t.name == "parent-exit-watchdog"]
    assert len(threads) == 1


CHILD_SCRIPT = textwrap.dedent(
    """
    import multiprocessing as mp
    import sys, time
    sys.path.insert(0, {backend!r})

    from app.utils.parent_watchdog import arm_parent_exit_watchdog

    def grandchild_main(marker_path):
        arm_parent_exit_watchdog()  # spawn 分支：父进程是 spawn 出来的中代
        with open(marker_path, "w", encoding="utf-8") as handle:
            handle.write(str(_pid()))
        while True:
            time.sleep(0.2)

    def _pid():
        import os
        return os.getpid()

    if __name__ == "__main__":
        arm_parent_exit_watchdog()  # OpenProcess(ppid) 分支：父进程是外层启动者
        with open({marker!r}, "w", encoding="utf-8") as handle:
            handle.write(str(_pid()))
        baby = mp.get_context("spawn").Process(
            target=grandchild_main, args=({grandchild_marker!r},)
        )
        baby.start()
        while True:
            time.sleep(0.2)
    """
)

PARENT_SCRIPT = textwrap.dedent(
    """
    import os, subprocess, sys, time
    child = subprocess.Popen(
        [sys.executable, "-I", {child!r}],
        env={{**os.environ, {env_var!r}: "1"}},
    )
    with open({marker!r}, "w", encoding="utf-8") as handle:
        handle.write(str(child.pid))
    while True:
        time.sleep(0.2)
    """
)


def _alive(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = wintypes.DWORD()
    ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
    kernel32.CloseHandle(handle)
    return bool(ok) and code.value == 259  # STILL_ACTIVE


def _wait_file(path: Path, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while not path.exists() and time.time() < deadline:
        time.sleep(0.2)
    assert path.exists(), f"{path.name} 未在超时内出现"


@pytest.mark.skipif(os.name != "nt", reason="Windows-only watchdog")
def test_parent_death_takes_spawned_tree_down(tmp_path):
    """端到端：杀掉最外层父进程，中代与 spawn 孙代都随父退出（孤儿泄漏根治）。"""
    import ctypes
    from ctypes import wintypes

    backend = Path(__file__).resolve().parents[1]
    child_marker = tmp_path / "child.pid"
    grandchild_marker = tmp_path / "grandchild.pid"
    parent_marker = tmp_path / "parent.pid"

    child_script = tmp_path / "watchdog_child.py"
    child_script.write_text(
        CHILD_SCRIPT.format(
            backend=str(backend), marker=str(child_marker), grandchild_marker=str(grandchild_marker)
        ),
        encoding="utf-8",
    )
    parent_script = tmp_path / "watchdog_parent.py"
    parent_script.write_text(
        PARENT_SCRIPT.format(
            child=str(child_script), env_var=WATCHDOG_ENV_VAR, marker=str(parent_marker)
        ),
        encoding="utf-8",
    )

    parent = subprocess.Popen([sys.executable, "-I", str(parent_script)])
    try:
        _wait_file(parent_marker)
        _wait_file(child_marker)
        _wait_file(grandchild_marker)
        parent_pid = int(parent_marker.read_text())
        child_pid = int(child_marker.read_text())
        grandchild_pid = int(grandchild_marker.read_text())
        time.sleep(1.0)  # 给中代内部的 spawn 孙代留出装载窗口

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        handle = kernel32.OpenProcess(0x0001 | 0x100000, False, parent_pid)  # TERMINATE|SYNCHRONIZE
        assert handle
        assert kernel32.TerminateProcess(handle, 1)
        kernel32.WaitForSingleObject(wintypes.HANDLE(handle), 15000)

        deadline = time.time() + 15
        while time.time() < deadline and (_alive(child_pid) or _alive(grandchild_pid)):
            time.sleep(0.2)
        assert not _alive(child_pid), "父进程死亡后中代仍在运行（OpenProcess 分支未生效）"
        assert not _alive(grandchild_pid), "中代死亡后 spawn 孙代仍在运行（spawn 分支未生效）"
    finally:
        parent.kill()
        parent.wait(timeout=10)
