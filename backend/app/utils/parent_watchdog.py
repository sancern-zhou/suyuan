"""Exit this process when its parent dies (Windows service restart hygiene).

Why: WinSW restarts a service by killing the process tree, but the kill is not
atomic. When the uvicorn supervisor dies first, its spawned ``--workers`` children
keep running as orphans, keep holding the listening port and keep serving requests
with the *previous* code generation; on this host the port-based sweep in
``deploy-local/restart-backend.bat`` could not see them (netstat attributes the
listening socket to the already-exited supervisor), so stale generations stacked up
across restarts and served old code.

Fix at the application layer: every service-hosted process watches its parent and
exits as soon as the parent is gone (verified ~30 ms after parent death). The
watchdog is deliberately narrow:

- Windows only. Linux deploys start web/worker with ``nohup setsid`` (AGENTS.md);
  the parent shell legitimately exits there and must not take the server down.
- Opt-in per deployment via ``SUYUAN_PARENT_EXIT_WATCHDOG=1`` (WinSW service XML).
  Tests, CLI tools and dev shells never set it, so they are unaffected.

For ``multiprocessing.spawn`` children (uvicorn workers) we wait on the parent
sentinel handle CPython already holds: it stays valid even if the PID is reused.
For direct children of the service wrapper (``app.worker``, the uvicorn parent) we
watch ``os.getppid()`` through ``OpenProcess`` — armed at startup, when the parent
is the wrapper that just launched us, so PID reuse is not a realistic window.
"""
from __future__ import annotations

import multiprocessing
import os
import threading

import structlog

logger = structlog.get_logger()

WATCHDOG_ENV_VAR = "SUYUAN_PARENT_EXIT_WATCHDOG"
_armed = False


def _exit_after_parent_death(parent_description: str, wait) -> None:
    try:
        wait()
    except Exception as exc:  # pragma: no cover - defensive, never block exit
        logger.warning("parent_exit_watchdog_wait_failed", error_type=type(exc).__name__)
    logger.warning("parent_exit_watchdog_firing", parent=parent_description)
    os._exit(1)


def _watch_spawned_parent(parent) -> None:
    # CPython holds a duplicated handle to the real parent process object, so the
    # wait is correct even if the PID gets reused after the parent exits.
    _exit_after_parent_death(f"spawn parent pid={parent.pid}", parent.join)


def _watch_parent_pid(ppid: int) -> None:
    import ctypes
    from ctypes import wintypes

    SYNCHRONIZE = 0x00100000
    handle = ctypes.WinDLL("kernel32", use_last_error=True).OpenProcess(
        SYNCHRONIZE, False, ppid
    )
    if not handle:
        # Parent already gone (or PID unknown): we are an orphan right now.
        logger.warning("parent_exit_watchdog_parent_already_gone", parent_pid=ppid)
        os._exit(1)
    kernel32 = ctypes.WinDLL("kernel32")

    def wait() -> None:
        kernel32.WaitForSingleObject(wintypes.HANDLE(handle), 0xFFFFFFFF)

    _exit_after_parent_death(f"parent pid={ppid}", wait)


def arm_parent_exit_watchdog() -> None:
    """Arm once, when the deployment explicitly opts in on Windows."""
    global _armed
    if _armed or os.name != "nt" or os.environ.get(WATCHDOG_ENV_VAR) != "1":
        return
    _armed = True
    spawned_parent = multiprocessing.parent_process()
    if spawned_parent is not None:
        target, args = _watch_spawned_parent, (spawned_parent,)
    else:
        ppid = os.getppid()
        if not ppid or ppid <= 0:
            return
        target, args = _watch_parent_pid, (ppid,)
    threading.Thread(
        target=target, args=args, name="parent-exit-watchdog", daemon=True
    ).start()
    logger.info(
        "parent_exit_watchdog_armed",
        parent_pid=getattr(spawned_parent, "pid", None) or os.getppid(),
    )
