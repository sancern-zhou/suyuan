"""Persistent evaluation work shared by the web and background worker processes."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import structlog

from .store import _canonical_json

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class EvaluationJob:
    job_id: str
    project_id: str
    owner_id: str
    kind: str
    request: dict
    status: str
    attempt: int
    max_attempts: int
    progress: int
    created_at: float
    updated_at: float
    result: dict | None
    error: str | None


class EvaluationRequestError(ValueError):
    """A validation error with an actionable, user-facing message."""


class RetryEvaluation(Exception):
    """An adapter can opt in to retrying a transient failure."""


class _LeaseLost(Exception):
    pass


Handler = Callable[[EvaluationJob, Callable[[int], Awaitable[None]]], Awaitable[dict]]
_handlers: dict[str, dict[str, Handler]] = {}


def register_evaluation_handler(project_id: str, kind: str, handler: Handler) -> None:
    siblings = _handlers.setdefault(project_id, {})
    if kind in siblings and siblings[kind] is not handler:
        raise ValueError(f"Evaluation handler already registered for {project_id}/{kind}")
    siblings[kind] = handler


class EvaluationJobs:
    def __init__(self, directory: Path, *, lease_seconds: float = 90):
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        self.directory = directory
        self.lease_seconds = lease_seconds

    def _connect(self) -> sqlite3.Connection:
        self.directory.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.directory / "jobs.sqlite3", timeout=5)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("""CREATE TABLE IF NOT EXISTS evaluation_jobs (
                job_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, owner_id TEXT NOT NULL,
                kind TEXT NOT NULL, request TEXT NOT NULL, status TEXT NOT NULL,
                attempt INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL,
                progress INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL,
                updated_at REAL NOT NULL, ready_at REAL NOT NULL, lease_until REAL,
                token TEXT, result TEXT, error TEXT)""")
            conn.execute("""CREATE INDEX IF NOT EXISTS evaluation_jobs_queue
                ON evaluation_jobs(project_id, status, ready_at, created_at)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS evaluation_job_attempts (
                job_id TEXT NOT NULL, attempt INTEGER NOT NULL, started_at REAL NOT NULL,
                finished_at REAL, status TEXT NOT NULL, error TEXT,
                PRIMARY KEY(job_id, attempt))""")
        except BaseException:
            conn.close()
            raise
        return conn

    @staticmethod
    def _job(row: sqlite3.Row | None) -> EvaluationJob | None:
        if row is None:
            return None
        return EvaluationJob(
            job_id=row["job_id"], project_id=row["project_id"], owner_id=row["owner_id"],
            kind=row["kind"], request=json.loads(row["request"]), status=row["status"],
            attempt=row["attempt"], max_attempts=row["max_attempts"], progress=row["progress"],
            created_at=row["created_at"], updated_at=row["updated_at"],
            result=json.loads(row["result"]) if row["result"] else None, error=row["error"],
        )

    def submit(self, project_id: str, owner_id: str, kind: str, request: dict, *, max_attempts: int = 3) -> EvaluationJob:
        if not all((project_id, owner_id, kind)) or not isinstance(request, dict) or not 1 <= max_attempts <= 5:
            raise ValueError("Evaluation job requires scope, a request and 1–5 attempts")
        content = _canonical_json(request)
        if len(content) > 256 * 1024:
            raise ValueError("Evaluation job request is too large; store input artifacts by reference")
        job_id, now = uuid4().hex, time.time()
        with closing(self._connect()) as conn, conn:
            conn.execute("""INSERT INTO evaluation_jobs
                (job_id, project_id, owner_id, kind, request, status, max_attempts,
                 created_at, updated_at, ready_at) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?)""",
                (job_id, project_id, owner_id, kind, content.decode(), max_attempts, now, now, now))
            job = self._job(conn.execute("SELECT * FROM evaluation_jobs WHERE job_id=?", (job_id,)).fetchone())
        assert job is not None
        return job

    def get(self, job_id: str, project_id: str, owner_id: str) -> EvaluationJob | None:
        with closing(self._connect()) as conn:
            return self._job(conn.execute(
                "SELECT * FROM evaluation_jobs WHERE job_id=? AND project_id=? AND owner_id=?",
                (job_id, project_id, owner_id),
            ).fetchone())

    def list_jobs(self, project_id: str, owner_id: str, *, kind: str, offset: int = 0,
                  limit: int = 30) -> tuple[list[EvaluationJob], int]:
        offset = max(0, offset)
        limit = min(100, max(1, limit))
        with closing(self._connect()) as conn:
            scope = (project_id, owner_id, kind)
            total = conn.execute("""SELECT count(*) FROM evaluation_jobs
                WHERE project_id=? AND owner_id=? AND kind=?""", scope).fetchone()[0]
            rows = conn.execute("""SELECT * FROM evaluation_jobs
                WHERE project_id=? AND owner_id=? AND kind=?
                ORDER BY created_at DESC, job_id DESC LIMIT ? OFFSET ?""",
                (*scope, limit, offset)).fetchall()
            return [self._job(row) for row in rows], total

    def list_jobs_multi(self, project_id: str, owner_id: str, *, kinds: tuple[str, ...],
                        offset: int = 0, limit: int = 30) -> tuple[list[EvaluationJob], int]:
        """多种 kind 合并的统一分页：一次 SQL 排序截页，total 同条件（避免双重分页）。"""
        offset = max(0, offset)
        limit = min(100, max(1, limit))
        kinds = tuple(kinds)
        with closing(self._connect()) as conn:
            marks = ",".join("?" for _ in kinds)
            scope = (project_id, owner_id, *kinds)
            total = conn.execute(
                f"""SELECT count(*) FROM evaluation_jobs
                    WHERE project_id=? AND owner_id=? AND kind IN ({marks})""",
                scope).fetchone()[0]
            rows = conn.execute(
                f"""SELECT * FROM evaluation_jobs
                    WHERE project_id=? AND owner_id=? AND kind IN ({marks})
                    ORDER BY created_at DESC, job_id DESC LIMIT ? OFFSET ?""",
                (*scope, limit, offset)).fetchall()
            return [self._job(row) for row in rows], total

    def attempts(self, job_id: str, project_id: str, owner_id: str) -> list[dict]:
        with closing(self._connect()) as conn:
            return [dict(row) for row in conn.execute("""SELECT a.* FROM evaluation_job_attempts a
                JOIN evaluation_jobs j ON j.job_id=a.job_id WHERE j.job_id=? AND j.project_id=?
                AND j.owner_id=? ORDER BY a.attempt""", (job_id, project_id, owner_id))]

    def cancel(self, job_id: str, project_id: str, owner_id: str) -> EvaluationJob | None:
        with closing(self._connect()) as conn, conn:
            now = time.time()
            cursor = conn.execute("""UPDATE evaluation_jobs SET status='cancelled', updated_at=?, error=NULL
                WHERE job_id=? AND project_id=? AND owner_id=? AND status IN ('queued', 'running')""",
                (now, job_id, project_id, owner_id))
            if cursor.rowcount:
                conn.execute("""UPDATE evaluation_job_attempts SET status='cancelled', finished_at=?
                    WHERE job_id=? AND status='running'""", (now, job_id))
            return self._job(conn.execute(
                "SELECT * FROM evaluation_jobs WHERE job_id=? AND project_id=? AND owner_id=?",
                (job_id, project_id, owner_id),
            ).fetchone())

    def _claim(self, project_id: str, kinds: tuple[str, ...]) -> tuple[EvaluationJob, str] | None:
        if not kinds:
            return None
        with closing(self._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            now = time.time()
            conn.execute("""UPDATE evaluation_job_attempts SET status='interrupted',
                finished_at=?, error='worker_lease_expired' WHERE status='running' AND job_id IN (
                SELECT job_id FROM evaluation_jobs WHERE project_id=? AND status='running' AND lease_until<=?)""",
                (now, project_id, now))
            conn.execute("""UPDATE evaluation_jobs SET token=NULL, lease_until=NULL,
                status=CASE WHEN status='cancelled' THEN 'cancelled'
                            WHEN attempt < max_attempts THEN 'queued' ELSE 'failed' END,
                error=CASE WHEN status='cancelled' THEN NULL ELSE 'worker_lease_expired' END,
                updated_at=?, ready_at=? WHERE project_id=? AND lease_until<=?
                AND status IN ('running', 'cancelled')""", (now, now, project_id, now))
            if conn.execute("SELECT 1 FROM evaluation_jobs WHERE project_id=? AND lease_until>? LIMIT 1",
                            (project_id, now)).fetchone():
                return None
            marks = ",".join("?" for _ in kinds)
            row = conn.execute(
                f"""SELECT job_id FROM evaluation_jobs WHERE project_id=? AND status='queued'
                    AND ready_at<=? AND kind IN ({marks}) ORDER BY created_at, job_id LIMIT 1""",
                (project_id, now, *kinds),
            ).fetchone()
            if row is None:
                return None
            job_id, token = row["job_id"], uuid4().hex
            conn.execute("""UPDATE evaluation_jobs SET status='running', attempt=attempt+1,
                token=?, lease_until=?, updated_at=?, error=NULL, progress=0 WHERE job_id=?""",
                (token, now + self.lease_seconds, now, job_id))
            job = self._job(conn.execute("SELECT * FROM evaluation_jobs WHERE job_id=?", (job_id,)).fetchone())
            assert job is not None
            conn.execute("""INSERT INTO evaluation_job_attempts (job_id, attempt, started_at, status)
                VALUES (?, ?, ?, 'running')""", (job_id, job.attempt, now))
            return job, token

    def _renew(self, job_id: str, token: str, progress: int = 0) -> None:
        with closing(self._connect()) as conn, conn:
            now = time.time()
            cursor = conn.execute("""UPDATE evaluation_jobs SET progress=max(progress, ?),
                lease_until=?, updated_at=? WHERE job_id=? AND token=? AND status='running' AND lease_until>?""",
                (progress, now + self.lease_seconds, now, job_id, token, now))
            if not cursor.rowcount:
                raise _LeaseLost

    def _heartbeat(self, job_id: str, token: str) -> None:
        # A cancelled handler may still be draining a synchronous read or computation.
        # Reserve its slot until it exits, but progress and completion are fenced.
        with closing(self._connect()) as conn, conn:
            now = time.time()
            cursor = conn.execute("""UPDATE evaluation_jobs SET lease_until=?
                WHERE job_id=? AND token=? AND status IN ('running', 'cancelled') AND lease_until>?""",
                (now + self.lease_seconds, job_id, token, now))
            if not cursor.rowcount:
                raise _LeaseLost

    def _finish(self, job: EvaluationJob, token: str, *, result: dict | None = None,
                error: str | None = None, retry: bool = False) -> None:
        status = "completed" if error is None else "queued" if retry and job.attempt < job.max_attempts else "failed"
        with closing(self._connect()) as conn, conn:
            now = time.time()
            cursor = conn.execute("""UPDATE evaluation_jobs SET status=?, result=?, error=?, token=NULL,
                lease_until=NULL, updated_at=?, ready_at=?,
                progress=CASE WHEN ?='completed' THEN 100 ELSE progress END
                WHERE job_id=? AND token=? AND status='running' AND lease_until>?""",
                (status, _canonical_json(result).decode() if result is not None else None, error,
                 now, now + min(60, 2 ** job.attempt), status, job.job_id, token, now))
            if cursor.rowcount:
                conn.execute("""UPDATE evaluation_job_attempts SET status=?, error=?, finished_at=?
                    WHERE job_id=? AND attempt=? AND status='running'""",
                    ("completed" if status == "completed" else "failed", error, now, job.job_id, job.attempt))

    def _release_cancelled(self, job_id: str, token: str) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute("""UPDATE evaluation_jobs SET token=NULL, lease_until=NULL
                WHERE job_id=? AND token=? AND status='cancelled'""", (job_id, token))

    async def poll_once(self, project_id: str, handlers: Mapping[str, Handler]) -> EvaluationJob | None:
        claim = await asyncio.to_thread(self._claim, project_id, tuple(handlers))
        if claim is None:
            return None
        job, token = claim

        async def progress(percent: int) -> None:
            if type(percent) is not int or not 0 <= percent <= 100:
                raise ValueError("Job progress must be an integer within 0–100")
            await asyncio.to_thread(self._renew, job.job_id, token, min(percent, 99))

        task = asyncio.create_task(handlers[job.kind](job, progress))
        try:
            while not task.done():
                done, _ = await asyncio.wait((task,), timeout=min(5.0, self.lease_seconds / 3))
                if not done:
                    await asyncio.to_thread(self._heartbeat, job.job_id, token)
            if task.cancelled():
                raise EvaluationRequestError("Evaluation handler was cancelled")
            result = task.result()
            if not isinstance(result, dict) or len(_canonical_json(result)) > 64 * 1024:
                raise ValueError("Evaluation handler must return a small result reference")
            await asyncio.to_thread(self._finish, job, token, result=result)
        except _LeaseLost:
            pass  # cancellation or a later claimant owns the terminal state
        except Exception as exc:
            logger.warning("evaluation_job_failed", job_id=job.job_id, error_type=type(exc).__name__)
            error = str(exc)[:500] if isinstance(exc, EvaluationRequestError) else type(exc).__name__
            await asyncio.to_thread(self._finish, job, token, error=error,
                                    retry=isinstance(exc, RetryEvaluation))
        finally:
            if not task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            await asyncio.to_thread(self._release_cancelled, job.job_id, token)
        return await asyncio.to_thread(self.get, job.job_id, project_id, job.owner_id)


def get_evaluation_jobs() -> EvaluationJobs:
    from app.utils.path_config import get_data_registry

    return EvaluationJobs(get_data_registry() / "evaluations")


async def evaluation_worker_loop(stop_event: asyncio.Event) -> None:
    from config.settings import settings

    # 内置实验 handler 必须在读取 handlers 之前注册；重复初始化同一函数是安全的。
    from app.agent.evaluation.experiments import register_experiment_handlers
    from app.agent.evaluation.query_experiments import register_query_handlers

    register_experiment_handlers(settings.project_id)
    register_query_handlers(settings.project_id)
    handlers = _handlers.get(settings.project_id, {})
    if not handlers:
        return
    jobs = await asyncio.to_thread(get_evaluation_jobs)
    while not stop_event.is_set():
        try:
            if await jobs.poll_once(settings.project_id, handlers) is not None:
                continue
        except (OSError, sqlite3.Error):
            logger.exception("evaluation_queue_unavailable")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=2)
        except TimeoutError:
            pass
