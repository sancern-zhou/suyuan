"""全库模型调用轨迹报告：管理页用的作业、缓存与按运行检索。

报告本身是共享层 ``app.agent.evaluation.model_trace_report``。本模块只负责部署侧的管线：

- 扫描以 **CLI 子进程** 运行，不在 web worker 里解析轨迹库（库是 GB 级，放进
  承载请求的进程会拖慢整个事件循环）；
- 作业状态落在报告旁的文件里：web 是 3 个 uvicorn worker，发起请求和轮询请求
  可能落在不同进程；
- 同一时刻只跑一个作业（独占锁文件）；持有锁的进程已不在时按"已中断"处理并允许替换；
- 每份完成的报告自动归档，下一份可与上一份对比（`compare_reports`）。

缓存目录：``<data registry>/trajectory_report/``（report.json、runs.json、status.json、
running.lock、history/）。管理员专属，报告里带工具参数片段与会话标识，不进会话资源目录。
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

import structlog

from app.agent.evaluation.model_trace_report import compare_reports
from app.services.model_trajectory import ModelTrajectoryStore
from app.utils.path_config import BACKEND_ROOT, get_data_registry

logger = structlog.get_logger()

REPORT_DIRNAME = "trajectory_report"
#: 整库实测约 1 分钟；留足余量，但超过它说明子进程已失控。
SCAN_TIMEOUT_SECONDS = 30 * 60
#: 持有锁的作业超过这个时长仍未结束，按已中断处理（防 PID 复用造成的假存活）。
JOB_MAX_AGE_SECONDS = 30 * 60
_BACKGROUND: set[asyncio.Task] = set()


class ReportBusy(Exception):
    """已有一个报告作业在跑。"""


def normalize_since(since: str | None) -> str | None:
    if since in (None, ""):
        return None
    try:
        parsed = date.fromisoformat(since)
    except ValueError:
        raise ValueError("起始日期格式应为 YYYY-MM-DD") from None
    if parsed > date.today():
        raise ValueError("起始日期不能晚于今天")
    return parsed.isoformat()


def _pid_alive(pid) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
            return False
        return code.value == 259  # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_json(path: Path) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _write_json(path: Path, payload: dict) -> None:
    text = json.dumps(payload, ensure_ascii=False, indent=1)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(text, encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:
            # Windows 拒绝替换正被读到的文件（其它 worker 正在轮询状态）。
            if attempt == 19:
                temporary.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


class TrajectoryReportManager:
    def __init__(self, directory: Path | None = None):
        self.directory = Path(directory) if directory is not None else get_data_registry() / REPORT_DIRNAME
        self.report_path = self.directory / "report.json"
        self.runs_path = self.directory / "runs.json"
        self.status_path = self.directory / "status.json"
        self.lock_path = self.directory / "running.lock"
        self.history_dir = self.directory / "history"

    # ---- 读取（同步；路由里经 to_thread 调用） ----

    def command(self, since: str | None) -> list[str]:
        store = ModelTrajectoryStore()
        return [
            sys.executable, "-X", "utf8", "-m", "app.agent.evaluation.model_trace_report",
            "--store-dir", str(store.directory),
            *(["--since", since] if since else []),
            "--output", str(self.report_path), "--runs-output", str(self.runs_path),
        ]

    def _job_is_alive(self, status: dict) -> bool:
        started = str(status.get("started_at") or "")
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(started)
        except ValueError:
            return False
        return age.total_seconds() < JOB_MAX_AGE_SECONDS and _pid_alive(status.get("pid"))

    def status(self) -> dict | None:
        """作业状态。持有作业的 web 进程已不在时，按报告文件的实际结果纠正状态。"""
        status = _read_json(self.status_path)
        if not status:
            return None
        if status.get("state") != "running" or self._job_is_alive(status):
            return status
        recovered = {"recovered": True, "finished_at": _now()}
        try:
            report_at = self.report_path.stat().st_mtime
            started_at = datetime.fromisoformat(status["started_at"]).timestamp()
        except (OSError, ValueError, KeyError):
            report_at, started_at = 0.0, 1.0
        if report_at >= started_at:
            report = _read_json(self.report_path) or {}
            return {**status, **recovered, "state": "succeeded", "scan_seconds": report.get("scan_seconds")}
        return {**status, **recovered, "state": "interrupted", "error": "持有作业的 web 进程已退出，报告未生成；请重新生成"}

    def report(self) -> dict:
        return {"status": self.status(), "report": _read_json(self.report_path)}

    def runs(self) -> dict:
        return _read_json(self.runs_path) or {"since": None, "generated_at": None, "runs": []}

    def compare_previous(self) -> dict:
        """当前报告与同范围（同一起始日期）的上一份归档对比。"""
        current = _read_json(self.report_path)
        if not current:
            raise FileNotFoundError("report_not_generated")
        scope = current.get("since") or "all"
        archived = sorted(
            (path for path in self.history_dir.glob(f"*-{scope}.json")), reverse=True,
        ) if self.history_dir.is_dir() else []
        current_name = (_read_json(self.status_path) or {}).get("archive")
        position = next((index for index, path in enumerate(archived) if path.name == current_name), 0)
        if position + 1 >= len(archived):
            raise FileNotFoundError("no_previous_report")
        previous_path = archived[position + 1]
        previous = _read_json(previous_path)
        if not previous:
            raise FileNotFoundError("no_previous_report")
        return {
            "scope": scope,
            "previous": {"archive": previous_path.name, "generated_at": _archive_time(previous_path.name)},
            "current": {"archive": current_name or archived[0].name, "generated_at": _archive_time(archived[0].name)},
            "comparison": compare_reports(previous, current),
        }

    # ---- 发起 ----

    def _acquire(self, since: str | None, requested_by: str) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        for attempt in range(2):
            try:
                handle = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                current = _read_json(self.status_path) or {}
                if attempt == 0 and current.get("state") == "running" and self._job_is_alive(current):
                    raise ReportBusy("报告正在生成中，请稍候") from None
                logger.warning("trajectory_report_stale_lock_replaced", previous_pid=current.get("pid"),
                               previous_started_at=current.get("started_at"))
                self.lock_path.unlink(missing_ok=True)
                continue
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(str(os.getpid()))
            self._save(
                state="running", since=since, pid=os.getpid(), report_pid=None,
                started_at=_now(), finished_at=None, requested_by=requested_by,
                scan_seconds=None, error=None, archive=None,
            )
            return
        raise ReportBusy("报告正在生成中，请稍候")

    def _save(self, **changes) -> None:
        status = _read_json(self.status_path) or {}
        status.update(changes)
        _write_json(self.status_path, status)

    async def start(self, *, since: str | None = None, requested_by: str = "", command=None) -> dict:
        """发起一次扫描。`command` 仅供测试替换成轻量子进程。"""
        since = normalize_since(since)
        command = command or self.command(since)
        await asyncio.to_thread(self._acquire, since, requested_by)
        task = asyncio.create_task(self._execute(command), name=f"model-trace-report:{since or 'all'}")
        _BACKGROUND.add(task)
        task.add_done_callback(_BACKGROUND.discard)
        return await asyncio.to_thread(self.status)

    async def _execute(self, command: list[str]) -> None:
        environment = dict(os.environ, PYTHONIOENCODING="utf-8")
        environment["PYTHONPATH"] = os.pathsep.join(
            [str(BACKEND_ROOT), *[part for part in (environment.get("PYTHONPATH") or "").split(os.pathsep) if part]],
        )
        process = None
        try:
            process = await asyncio.to_thread(self._spawn, command, environment)
            await asyncio.to_thread(self._save, report_pid=process.pid)
            _stdout, stderr = await asyncio.wait_for(asyncio.to_thread(process.communicate), SCAN_TIMEOUT_SECONDS)
            if process.returncode != 0:
                detail = stderr.decode("utf-8", "replace").strip()[-600:] or f"退出码 {process.returncode}"
                await asyncio.to_thread(self._finish, "failed", error=f"报告子进程失败：{detail}")
            else:
                await asyncio.to_thread(self._finish_succeeded)
        except asyncio.TimeoutError:
            await asyncio.to_thread(self._kill, process)
            await asyncio.to_thread(self._finish, "failed", error=f"扫描超过 {SCAN_TIMEOUT_SECONDS // 60} 分钟，已终止")
        except asyncio.CancelledError:
            # 只在事件循环关闭时发生：带走子进程即可，status() 会按持有进程已退出生效。
            await asyncio.to_thread(self._kill, process)
            raise
        except Exception as exc:
            logger.warning("trajectory_report_job_failed", error_type=type(exc).__name__, error=str(exc))
            await asyncio.to_thread(self._kill, process)
            await asyncio.to_thread(self._finish, "failed", error=f"报告作业异常：{type(exc).__name__}")

    @staticmethod
    def _spawn(command: list[str], environment: dict):
        """同步启动子进程（在 to_thread 里调用）。

        不能用 asyncio.create_subprocess_exec：uvicorn 在 Windows 上跑的是
        SelectorEventLoop，它不实现子进程传输，调用会直接抛 NotImplementedError
        （2026-12-10 线上实测，单测的 TestClient 循环掩盖了这一点）。同步 Popen
        在两种循环下一致可用。
        """
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        return subprocess.Popen(
            command, cwd=str(BACKEND_ROOT), env=environment,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags,
        )

    @staticmethod
    def _kill(process) -> None:
        if process is None or process.poll() is not None:
            return
        try:
            process.kill()
            process.communicate(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def _archive_name(self, status: dict) -> str:
        started = str(status.get("started_at") or _now())
        stamp = started.replace("-", "").replace(":", "").split(".")[0].replace("+0000", "Z")
        return f"{stamp}-{status.get('since') or 'all'}.json"

    def _finish_succeeded(self) -> None:
        status = _read_json(self.status_path) or {}
        archive = self._archive_name(status)
        self.history_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.report_path, self.history_dir / archive)
        report = _read_json(self.report_path) or {}
        self._finish(
            "succeeded", archive=archive, scan_seconds=report.get("scan_seconds"),
            model_calls=(report.get("overview") or {}).get("model_calls"),
            tool_error_rate=(report.get("tool_calls") or {}).get("error_rate"),
        )

    def _finish(self, state: str, **changes) -> None:
        try:
            self._save(state=state, finished_at=_now(), pid=None, report_pid=None, **changes)
        finally:
            self.lock_path.unlink(missing_ok=True)


def _archive_time(name: str) -> str:
    stamp = name.split("-", 1)[0]
    try:
        return datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc).isoformat()
    except ValueError:
        return name
