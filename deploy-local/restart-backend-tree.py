"""Tree-safe restart of a WinSW-hosted backend service on this host.

Why not plain `net stop` + a port sweep: both the SCM stop path and `taskkill`
go through WMI, which stalls on this host, and netstat attributes the listening
socket to the *already exited* uvicorn supervisor — so a sweep kills a dead PID
while the live orphan workers (spawn_main children) keep serving the previous
code generation (2026-12-10 incident: 6 generations stacked on :8000, stale code
answered requests). Windows also allows rebinding an occupied port, so nothing
fails loudly; the damage only shows up as "new endpoints 404 / old code answers".

This tool walks the real process tree with toolhelp32 + TerminateProcess only:
wrapper (suyuan-web.exe / suyuan-worker.exe) -> python primary (-m uvicorn /
-m app.worker) -> spawned workers. Order matters:

1. stop the supervisor first, so it cannot respawn workers under us;
2. give workers a grace period: with ``SUYUAN_PARENT_EXIT_WATCHDOG=1`` they exit
   by themselves (~30ms), and the run reports how many did — that is the live
   proof the watchdog is armed, not a claim;
3. only then kill whatever still holds on;
4. wait for the service to be STOPPED and the port to be free;
5. start, then verify exactly one generation owns the port.

usage:
  python deploy-local/restart-backend-tree.py <service> <port> [--dry-run] [--no-start]
  python deploy-local/restart-backend-tree.py <service> <port> --check
Requires an elevated prompt. Works for suyuan-web 8000 and suyuan-worker 8011.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import re
import socket
import subprocess
import sys
import time

TH32CS_SNAPPROCESS = 0x2
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_TERMINATE = 0x0001
SYNCHRONIZE = 0x00100000
STILL_ACTIVE = 259
#: Time the parent watchdog needs to notice a dead parent (measured ~30ms).
WATCHDOG_GRACE_SECONDS = 3.0
#: WinSW exits by itself once its child is gone; give it room before reporting.
WRAPPER_EXIT_SECONDS = 25.0

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
ntdll = ctypes.WinDLL("ntdll")
k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
k32.OpenProcess.restype = wt.HANDLE
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
k32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
k32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
k32.CloseHandle.argtypes = [wt.HANDLE]


class _PE(ctypes.Structure):
    _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD),
                ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
                ("szExeFile", wt.WCHAR * 260)]


class _US(ctypes.Structure):
    _fields_ = [("Length", wt.USHORT), ("MaximumLength", wt.USHORT), ("Buffer", ctypes.c_void_p)]


def _table() -> dict[int, tuple[str, int]]:
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    rows, entry = {}, _PE()
    entry.dwSize = ctypes.sizeof(entry)
    k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(_PE)]
    k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(_PE)]
    ok = k32.Process32FirstW(snap, ctypes.byref(entry))
    while ok:
        rows[entry.th32ProcessID] = (entry.szExeFile, entry.th32ParentProcessID)
        ok = k32.Process32NextW(snap, ctypes.byref(entry))
    k32.CloseHandle(snap)
    return rows


def _cmdline(pid: int) -> str:
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wt.ULONG(0)
        ntdll.NtQueryInformationProcess(handle, 60, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value or 512)
        if ntdll.NtQueryInformationProcess(handle, 60, buffer, len(buffer), ctypes.byref(size)) != 0:
            return ""
        info = _US.from_buffer(buffer)
        return ctypes.wstring_at(info.Buffer, info.Length // 2) if info.Buffer and info.Length else ""
    finally:
        k32.CloseHandle(handle)


def _alive(pid: int) -> bool:
    handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    code = wt.DWORD()
    ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
    k32.CloseHandle(handle)
    return bool(ok) and code.value == STILL_ACTIVE


def _kill(pid: int) -> str:
    handle = k32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        # 5 = ACCESS_DENIED: the WinSW wrapper runs under a different security
        # context than this shell, and that is fine — it exits when its child does.
        return "open_failed(%d%s)" % (error, ", 拒绝访问" if error == 5 else "")
    try:
        if not k32.TerminateProcess(handle, 1):
            return "terminate_failed(%d)" % ctypes.get_last_error()
        waited = k32.WaitForSingleObject(handle, 15000)
        return "signaled" if waited == 0 else "wait=%s" % waited
    finally:
        k32.CloseHandle(handle)


def _run(command: list[str], timeout: int):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                              encoding="gbk", errors="replace")
    except subprocess.TimeoutExpired:
        return None


def _state(service: str) -> str:
    result = _run(["sc", "query", service], 20)
    found = re.search(r"STATE\s*:\s*\d+\s*([A-Z_]+)", result.stdout if result else "")
    return found.group(1) if found else "UNKNOWN"


def _listeners(port: int) -> set[int]:
    result = _run(["netstat", "-ano"], 30)
    pids = set()
    for line in (result.stdout if result else "").splitlines():
        fields = line.split()
        if len(fields) >= 5 and fields[0] == "TCP" and fields[1].endswith(":%d" % port) \
                and fields[3] == "LISTENING":
            pids.add(int(fields[4]))
    return pids


def _wait(predicate, timeout: float, step: float = 0.5) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def _tree(service: str):
    """(wrapper pids, primary pids, spawned worker pids) for this service."""
    rows = _table()
    wrapper = {pid for pid, (name, _) in rows.items() if name.lower() == (service + ".exe").lower()}
    primary, workers = set(), set()
    for pid, (name, parent) in rows.items():
        if not name.lower().startswith("python") or not _alive(pid):
            continue
        command = _cmdline(pid)
        # python -m app.worker, or python -m uvicorn app.main:app --workers N
        if parent in wrapper and re.search(r"-m (uvicorn )?app\.", command):
            primary.add(pid)
    for pid, (name, parent) in rows.items():
        if not name.lower().startswith("python") or not _alive(pid):
            continue
        matched = re.search(r"spawn_main\(parent_pid=(\d+)", _cmdline(pid))
        if matched and int(matched.group(1)) in primary:
            workers.add(pid)
    return wrapper, primary, workers


def _report(service: str, port: int, label: str):
    wrapper, primary, workers = _tree(service)
    print("[%s] %s: state=%s wrapper=%s primary=%s workers=%s port_pids=%s" % (
        service, label, _state(service), sorted(wrapper), sorted(primary),
        sorted(workers), sorted(_listeners(port))), flush=True)
    return wrapper, primary, workers


def _generation_ok(service: str, port: int) -> bool:
    """Exactly one live supervisor generation owns the port."""
    wrapper, primary, workers = _tree(service)
    port_pids = _listeners(port)
    strangers = {pid for pid in port_pids if pid not in primary | workers}
    healthy = len(wrapper) == 1 and len(primary) == 1 and bool(port_pids) and not strangers
    print("  single-generation check: %s" % (
        "OK (wrapper %s, supervisor %s, workers %s)" % (sorted(wrapper), sorted(primary), sorted(workers))
        if healthy else "FAILED (wrapper=%s primary=%s strangers=%s)"
        % (sorted(wrapper), sorted(primary), sorted(strangers))), flush=True)
    return healthy


def _stop_generation(service: str, port: int) -> int:
    wrapper, primary, workers = _tree(service)
    if not primary and not workers:
        print("  no live python for %s; nothing to kill" % service, flush=True)
        return 0

    # 1) Supervisor first: it is the one that respawns killed workers.
    for pid in sorted(primary):
        print("  kill supervisor %d -> %s" % (pid, _kill(pid)), flush=True)

    # 2) Workers must now exit on their own when the parent watchdog is armed.
    time.sleep(WATCHDOG_GRACE_SECONDS)
    survivors = {pid for pid in workers if _alive(pid)}
    self_exited = len(workers) - len(survivors)
    if workers:
        print("  workers: %d exited after parent death%s, %d survived" % (
            self_exited, "（看门狗生效）" if self_exited else "", len(survivors)), flush=True)
        if not self_exited and service_watchdog_configured(service) is False:
            print("  [WARN] 服务 XML 未配置 SUYUAN_PARENT_EXIT_WATCHDOG=1，worker 不会随父进程退出"
                  "（本次已逐个清理，但下次重启仍会泄漏）", flush=True)
    for pid in sorted(survivors):
        print("  kill worker %d -> %s" % (pid, _kill(pid)), flush=True)

    # 3) The wrapper exits by itself once its child is gone; it cannot be killed
    #    from this session (error 5) and must not be reported as a failure.
    if wrapper and not _wait(lambda: not (_tree(service)[0]), WRAPPER_EXIT_SECONDS):
        print("  [WARN] wrapper %s still alive after %.0fs (WinSW exits with its child); "
              "SCM 停止请求会继续清算" % (sorted(wrapper), WRAPPER_EXIT_SECONDS), flush=True)
    return 0


def _watchdog_xml_candidates(service: str) -> list:
    import os
    from pathlib import Path
    return [Path(r"M:\suyuan-tools\winsvcs") / service / f"{service}.xml",
            Path(os.environ.get("WINSVCS_DIR", r"M:\suyuan-tools\winsvcs")) / f"{service}.xml"]


def service_watchdog_configured(service: str) -> bool | None:
    """Whether the service XML arms the parent-exit watchdog (None = XML not found).

    Read from the WinSW XML, not this shell's environment: the service does not
    inherit the operator's shell.
    """
    for path in _watchdog_xml_candidates(service):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        return bool(re.search(r'name="SUYUAN_PARENT_EXIT_WATCHDOG"\s+value="1"', text))
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("service")
    parser.add_argument("port", type=int)
    parser.add_argument("--dry-run", action="store_true", help="print the tree, touch nothing")
    parser.add_argument("--no-start", action="store_true", help="stop the tree, do not start it")
    parser.add_argument("--check", action="store_true", help="only verify a single generation owns the port")
    args = parser.parse_args()
    service, port = args.service, args.port

    if args.check:
        ok = _report(service, port, "check") and _generation_ok(service, port)
        return 0 if ok else 1

    wrapper, primary, workers = _report(service, port, "before")
    if args.dry_run:
        for pid in sorted(primary):
            print("  primary", pid, _cmdline(pid)[:120])
        for pid in sorted(workers):
            print("  worker ", pid, _cmdline(pid)[:120])
        return 0
    if not primary and not workers:
        print("[ERROR] no live %s python process found; refusing to touch anything" % service)
        return 2

    _stop_generation(service, port)
    if not _wait(lambda: _state(service) == "STOPPED", 45):
        _run(["sc", "stop", service], 30)
        if not _wait(lambda: _state(service) == "STOPPED", 75):
            print("[ERROR] %s is %s, not STOPPED; refusing to start on top of it"
                  % (service, _state(service)))
            return 2
    print("  %s STOPPED; port %d listeners: %s" % (service, port, sorted(_listeners(port))), flush=True)
    if _listeners(port):
        print("[ERROR] port %d still has listeners after tree kill" % port)
        return 2
    if args.no_start:
        return 0

    started = _run(["net", "start", service], 180)
    if started and started.returncode != 0:
        # WinSCM's start handshake can time out while uvicorn is still warming up
        # (~30s+, "service did not report an error", rc=2) yet the wrapper comes
        # up anyway. Trust the port, not the handshake: fail only if it never listens.
        print("  [WARN] net start rc=%s %s; waiting for the port instead"
              % (started.returncode, (started.stderr or started.stdout).strip()[:120]), flush=True)
    if not _wait(lambda: bool(_listeners(port)), 240):
        print("[ERROR] port %d not listening after 240s" % port)
        return 2
    _report(service, port, "after")
    healthy = _generation_ok(service, port)
    probe = socket.socket()
    probe.settimeout(8)
    try:
        probe.connect(("127.0.0.1", port))
        print("  port %d accepts connections" % port)
    except OSError as exc:
        print("  [WARN] connect probe failed: %s" % exc)
    finally:
        probe.close()
    return 0 if healthy else 1


if __name__ == "__main__":
    sys.exit(main())
