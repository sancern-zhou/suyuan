"""Shared trajectory report jobs with lifetime-held locks and atomic publication.

Each scanner writes an immutable generation containing report.json and runs.json.
Only a completed pair is published through current.json. Legacy cache files remain
readable until the first generation is published. running.lock is a persistent OS
lock file, shared by all web workers and never unlinked.
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

import portalocker
import structlog

from app.agent.evaluation.model_trace_report import _since_epoch, compare_reports
from app.services.model_trajectory import ModelTrajectoryStore
from app.utils.path_config import BACKEND_ROOT, get_data_registry

logger = structlog.get_logger()
REPORT_DIRNAME = "trajectory_report"
SCAN_TIMEOUT_SECONDS = 30 * 60
JOB_MAX_AGE_SECONDS = 30 * 60
# 扫描耗时与范围内轨迹字节数成正比（2026-12-11 江苏实测 5.2GB ≈ 12 分钟，约 7MB/s）。
# 在 30 分钟硬超时之前先把明显跑不完的范围拒掉，避免管理端拿到注定失败的作业。
MAX_SCAN_INPUT_BYTES = 6 * 1024**3
_BACKGROUND: set[asyncio.Task] = set()


class ReportBusy(Exception):
    """已有一个报告作业在跑。"""


def scope_input_bytes(store: ModelTrajectoryStore, since: str | None) -> int:
    """估算本次扫描要读的轨迹字节数；mtime 过滤口径与 scanner 一致（旧文件不读）。"""
    floor = _since_epoch(since) if since else None
    total = 0
    for dirpath, _dirnames, filenames in os.walk(store.directory):
        for name in filenames:
            if not name.endswith(".json"):
                continue
            try:
                stat = os.stat(os.path.join(dirpath, name))
            except OSError:
                continue
            if floor is not None and stat.st_mtime < floor:
                continue
            total += stat.st_size
    return total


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
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code)):
            return False
        return code.value == 259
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
    descriptor, temporary_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        for attempt in range(20):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:
                if attempt == 19:
                    raise
                time.sleep(0.05)
    finally:
        temporary.unlink(missing_ok=True)


class TrajectoryReportManager:
    def __init__(self, directory: Path | None = None):
        self.directory = Path(directory) if directory is not None else get_data_registry() / REPORT_DIRNAME
        self.report_path = self.directory / "report.json"
        self.runs_path = self.directory / "runs.json"
        self.status_path = self.directory / "status.json"
        self.lock_path = self.directory / "running.lock"
        self.manifest_path = self.directory / "current.json"
        self.generations_dir = self.directory / "generations"
        self.history_dir = self.directory / "history"
        self._lock: portalocker.Lock | None = None
        self._job_id: str | None = None

    def command(self, since: str | None, *, generation_id: str | None = None) -> list[str]:
        store = ModelTrajectoryStore()
        output_dir = self.generations_dir / generation_id if generation_id else self.directory
        return [
            sys.executable, "-X", "utf8", "-m", "app.agent.evaluation.model_trace_report",
            "--store-dir", str(store.directory),
            *(["--since", since] if since else []),
            "--output", str(output_dir / "report.json"), "--runs-output", str(output_dir / "runs.json"),
        ]

    def _new_lock(self) -> portalocker.Lock:
        return portalocker.Lock(self.lock_path, mode="a", timeout=0, fail_when_locked=True)

    def _lock_is_held(self) -> bool:
        if not self.directory.exists():
            return False
        lock = self._new_lock()
        try:
            lock.acquire()
        except portalocker.exceptions.LockException:
            return True
        else:
            lock.release()
            return False

    def _job_is_alive(self, status: dict) -> bool:
        # A scanner may outlive its web owner. Keep its generation reserved until
        # it exits, even though the owner's OS lock was released automatically.
        # Bound orphan PID checks because the OS can reuse a dead process's PID.
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(status["started_at"])
        except (KeyError, TypeError, ValueError):
            return False
        return age.total_seconds() < JOB_MAX_AGE_SECONDS and (
            _pid_alive(status.get("report_pid")) or (
                not status.get("job_id") and _pid_alive(status.get("pid"))
            )
        )

    def _published(self) -> tuple[dict | None, dict | None, dict | None]:
        if not self.manifest_path.exists():
            return None, _read_json(self.report_path), _read_json(self.runs_path)
        manifest = _read_json(self.manifest_path)
        generation = (manifest or {}).get("generation_id")
        if not isinstance(generation, str) or len(generation) != 32 or any(
            char not in "0123456789abcdef" for char in generation
        ):
            raise ValueError("Invalid trajectory report generation manifest")
        directory = self.generations_dir / generation
        report, runs = _read_json(directory / "report.json"), _read_json(directory / "runs.json")
        self._validate_pair(report, runs, manifest.get("since"))
        return manifest, report, runs

    @staticmethod
    def _validate_pair(report: dict | None, runs: dict | None, since: str | None) -> None:
        if report is None or runs is None or not isinstance(runs.get("runs"), list):
            raise ValueError("Report generation requires both report and run index")
        if report.get("since") != since or runs.get("since") != since:
            raise ValueError("Report and run index scopes do not match the job")

    def status(self) -> dict | None:
        status = _read_json(self.status_path)
        if not status or status.get("state") != "running":
            return status
        if self._lock_is_held() or self._job_is_alive(status):
            return status
        recovered = {"recovered": True, "finished_at": _now()}
        manifest, report, runs = self._published()
        if status.get("job_id"):
            completed = manifest is not None and manifest.get("generation_id") == status["job_id"]
        else:
            # Legacy jobs have no generation token. Both files must belong to
            # their time window and requested scope before recovery can succeed.
            try:
                started = datetime.fromisoformat(status["started_at"]).timestamp()
                self._validate_pair(report, runs, status.get("since"))
                completed = min(self.report_path.stat().st_mtime, self.runs_path.stat().st_mtime) >= started
            except (OSError, ValueError, KeyError):
                completed = False
        if completed:
            return {**status, **recovered, "state": "succeeded", "scan_seconds": report.get("scan_seconds"),
                    "archive": manifest.get("archive") if manifest else status.get("archive")}
        return {**status, **recovered, "state": "interrupted", "error": "持有作业的 web 进程已退出，完整报告未发布；请重新生成"}

    def report(self) -> dict:
        return {"status": self.status(), "report": self._published()[1]}

    def runs(self) -> dict:
        return self._published()[2] or {"since": None, "generated_at": None, "runs": []}

    def compare_previous(self) -> dict:
        manifest, current, _runs = self._published()
        if not current:
            raise FileNotFoundError("report_not_generated")
        scope = current.get("since") or "all"
        archived = sorted(self.history_dir.glob(f"*-{scope}.json"), reverse=True) if self.history_dir.is_dir() else []
        current_name = manifest.get("archive") if manifest else (_read_json(self.status_path) or {}).get("archive")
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
            "current": {"archive": current_name or archived[0].name,
                        "generated_at": _archive_time(current_name or archived[0].name)},
            "comparison": compare_reports(previous, current),
        }

    def _acquire(self, since: str | None, requested_by: str) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        lock = self._new_lock()
        try:
            lock.acquire()
        except portalocker.exceptions.LockException:
            raise ReportBusy("报告正在生成中，请稍候") from None
        try:
            current = _read_json(self.status_path) or {}
            if current.get("state") == "running" and self._job_is_alive(current):
                raise ReportBusy("报告正在生成中，请稍候")
            job_id = uuid4().hex
            (self.generations_dir / job_id).mkdir(parents=True)
            _write_json(self.status_path, {
                "state": "running", "since": since, "pid": os.getpid(), "report_pid": None,
                "started_at": _now(), "finished_at": None, "requested_by": requested_by,
                "scan_seconds": None, "error": None, "archive": None, "job_id": job_id,
            })
            self._job_id, self._lock = job_id, lock
        except BaseException:
            lock.release()
            raise

    def _owns(self, job_id: str) -> bool:
        return self._lock is not None and self._job_id == job_id and (
            _read_json(self.status_path) or {}
        ).get("job_id") == job_id

    def _save(self, job_id: str, **changes) -> None:
        if not self._owns(job_id):
            raise RuntimeError("Report job ownership changed")
        status = _read_json(self.status_path)
        _write_json(self.status_path, {**status, **changes})

    async def start(self, *, since: str | None = None, requested_by: str = "", command=None) -> dict:
        since = normalize_since(since)
        if command is None:
            # 真实作业先做体量守卫（walk 只取 stat，几秒）；测试注入 command 时跳过。
            estimated = await asyncio.to_thread(scope_input_bytes, ModelTrajectoryStore(), since)
            if estimated > MAX_SCAN_INPUT_BYTES:
                raise ValueError(
                    f"统计范围内调用轨迹约 {estimated / 1024**3:.1f}GB，超过单次扫描上限 "
                    f"{MAX_SCAN_INPUT_BYTES // 1024**3}GB（30 分钟硬超时内跑不完）；"
                    "请改用更近的统计范围（如最近 30 天），或清理历史调用轨迹数据"
                )
        acquisition = asyncio.create_task(asyncio.to_thread(self._acquire, since, requested_by))
        try:
            await asyncio.shield(acquisition)
        except asyncio.CancelledError:
            await acquisition
            await asyncio.to_thread(self._finish, self._job_id, "interrupted", error="报告请求已取消")
            raise
        job_id = self._job_id
        try:
            command = command or self.command(since, generation_id=job_id)
            task = asyncio.create_task(self._execute(command, job_id), name=f"model-trace-report:{job_id}")
        except BaseException:
            await asyncio.to_thread(self._finish, job_id, "failed", error="报告作业启动失败")
            raise
        _BACKGROUND.add(task)
        task.add_done_callback(_BACKGROUND.discard)
        return await asyncio.to_thread(self.status)

    async def _execute(self, command: list[str], job_id: str) -> None:
        environment = dict(os.environ, PYTHONIOENCODING="utf-8")
        environment["PYTHONPATH"] = os.pathsep.join(
            [str(BACKEND_ROOT), *[part for part in (environment.get("PYTHONPATH") or "").split(os.pathsep) if part]],
        )
        process = None
        try:
            process = await asyncio.to_thread(self._spawn, command, environment)
            await asyncio.to_thread(self._save, job_id, report_pid=process.pid)
            _stdout, stderr = await asyncio.wait_for(asyncio.to_thread(process.communicate), SCAN_TIMEOUT_SECONDS)
            if process.returncode != 0:
                detail = stderr.decode("utf-8", "replace").strip()[-600:] or f"退出码 {process.returncode}"
                await asyncio.to_thread(self._finish, job_id, "failed", error=f"报告子进程失败：{detail}")
            else:
                publishing = asyncio.create_task(asyncio.to_thread(self._finish_succeeded, job_id))
                try:
                    await asyncio.shield(publishing)
                except asyncio.CancelledError:
                    await publishing
                    raise
        except asyncio.TimeoutError:
            await asyncio.to_thread(self._kill, process)
            await asyncio.to_thread(self._finish, job_id, "failed", error=f"扫描超过 {SCAN_TIMEOUT_SECONDS // 60} 分钟，已终止")
        except asyncio.CancelledError:
            await asyncio.to_thread(self._kill, process)
            await asyncio.to_thread(self._finish, job_id, "interrupted", error="报告作业已取消")
            raise
        except Exception as exc:
            logger.warning("trajectory_report_job_failed", error_type=type(exc).__name__, error=str(exc))
            await asyncio.to_thread(self._kill, process)
            await asyncio.to_thread(self._finish, job_id, "failed", error=f"报告作业异常：{type(exc).__name__}")

    @staticmethod
    def _spawn(command: list[str], environment: dict):
        """同步启动扫描子进程（在 to_thread 里调用）。

        不能用 asyncio.create_subprocess_exec：uvicorn 在 Windows 上跑的是
        SelectorEventLoop，它不实现子进程传输，调用会直接抛 NotImplementedError
        （2026-12-10 线上实测，单测的 TestClient 默认循环掩盖了差异）。同步 Popen
        在两种循环下一致可用，等待类调用仍走 to_thread。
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
        try:
            timestamp = datetime.fromisoformat(started)
        except ValueError:
            timestamp = datetime.now(timezone.utc)
        stamp = timestamp.strftime("%Y%m%dT%H%M%S%fZ")
        return f"{stamp}-{status.get('since') or 'all'}.json"

    def _finish_succeeded(self, job_id: str) -> None:
        if not self._owns(job_id):
            raise RuntimeError("Report job ownership changed")
        status = _read_json(self.status_path)
        directory = self.generations_dir / job_id
        report, runs = _read_json(directory / "report.json"), _read_json(directory / "runs.json")
        self._validate_pair(report, runs, status.get("since"))
        archive = self._archive_name(status)
        self.history_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(directory / "report.json", self.history_dir / archive)
        _write_json(self.manifest_path, {
            "generation_id": job_id, "since": status.get("since"), "archive": archive,
        })
        self._finish(
            job_id, "succeeded", archive=archive, scan_seconds=report.get("scan_seconds"),
            model_calls=(report.get("overview") or {}).get("model_calls"),
            tool_error_rate=(report.get("tool_calls") or {}).get("error_rate"),
        )

    def _finish(self, job_id: str, state: str, **changes) -> None:
        if not self._owns(job_id):
            return
        try:
            self._save(job_id, state=state, finished_at=_now(), pid=None, report_pid=None, **changes)
        finally:
            lock = self._lock
            self._lock, self._job_id = None, None
            lock.release()


def _archive_time(name: str) -> str:
    stamp = name.split("-", 1)[0]
    for pattern in ("%Y%m%dT%H%M%S%fZ", "%Y%m%dT%H%M%S"):
        try:
            return datetime.strptime(stamp, pattern).replace(tzinfo=timezone.utc).isoformat()
        except ValueError:
            continue
    return name
