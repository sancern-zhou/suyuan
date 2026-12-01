"""Sync facade over async engines via a small resident thread pool.

Service-layer code (task reviews, smart events, scheduled-task storage) exposes
synchronous signatures that tools, fetchers and tests call directly.  Each pool
thread owns a private event loop and pooled engines — asyncpg forbids sharing
connections across event loops, so both the loop and the engines are
thread-local and connections live for the thread's lifetime.  This avoids a
fresh asyncpg handshake per query and bounds the connection storm when fetchers
write in bursts.  Never run bridge coroutines on a fresh ``asyncio.run`` loop:
its close poisons the cached engine's connections ("Future attached to a
different loop").

Deadlock note: ``run_db`` dispatches to the pool.  A coroutine running on a
pool thread that synchronously calls ``run_db`` again occupies its thread and
needs another pool thread; keep the pool larger than the possible nesting
depth (currently one level, see tests/scheduled_tasks/test_runtime_monitor_tool.py).

Two databases back the facade: the business database (``DATABASE_URL``) used by
task reviews and smart events (``bridge_session``), and the session database
(``SESSION_DATABASE_URL``, which falls back to ``DATABASE_URL``) that owns
sessions and scheduled-task executions (``session_db_session``).  Engines are
keyed by URL, so when both URLs coincide the facades share one engine.
"""

from __future__ import annotations

import asyncio
import atexit
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from typing import Awaitable, TypeVar

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db.database import DATABASE_URL
from app.db.session_database import SESSION_DATABASE_URL

T = TypeVar("T")

# 6 个常驻线程 × 每线程每引擎 2+2 连接；双库同 URL 时每线程实际只有一个引
# 擎，最坏 ~48 连接/进程，远低于 PG 默认 max_connections；同时容纳 1 层嵌
# 套 run_db 的场景。
_DB_POOL_SIZE = 6

_pool = ThreadPoolExecutor(max_workers=_DB_POOL_SIZE, thread_name_prefix="db-bridge")
_local = threading.local()   # per-thread: loop, engines{url: engine}
_registry_lock = threading.Lock()
_loops: list[asyncio.AbstractEventLoop] = []
_engines: list = []


def _thread_loop() -> asyncio.AbstractEventLoop:
    loop = getattr(_local, "loop", None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        _local.loop = loop
        with _registry_lock:
            _loops.append(loop)
    return loop


def _thread_engine(database_url: str):
    engines = getattr(_local, "engines", None)
    if engines is None:
        engines = _local.engines = {}
    engine = engines.get(database_url)
    if engine is None:
        engine = create_async_engine(
            database_url,
            pool_size=2,
            max_overflow=2,
            pool_pre_ping=True,
            pool_recycle=300,
        )
        engines[database_url] = engine
        # 引擎挂在所属循环上，退出清理时按循环取回，避免与循环登记顺序错位。
        loop = _thread_loop()
        attached = getattr(loop, "bridge_engines", None)
        if attached is None:
            attached = loop.bridge_engines = []
        attached.append(engine)
        with _registry_lock:
            _engines.append(engine)
    return engine


@asynccontextmanager
async def bridge_session():
    """Yield a session bound to the current thread's resident engine (business DB)."""
    session_factory = async_sessionmaker(_thread_engine(DATABASE_URL), expire_on_commit=False)
    async with session_factory() as session:
        yield session


@asynccontextmanager
async def session_db_session():
    """Yield a session bound to the current thread's resident engine (session DB)."""
    session_factory = async_sessionmaker(
        _thread_engine(SESSION_DATABASE_URL), expire_on_commit=False
    )
    async with session_factory() as session:
        yield session


def _run_on_pool_thread(coro: Awaitable[T]) -> T:
    # run_until_complete 可在同一常驻 loop 上反复调用；loop 与引擎均按线程
    # 缓存，池线程复用时连接直接复用。（不能 run_coroutine_threadsafe：它要
    # 求 loop 已在 run_forever，本设计里 loop 只在任务期间运行。）
    return _thread_loop().run_until_complete(coro)


def run_db(coro: Awaitable[T], timeout: float = 120.0) -> T:
    """Run a database coroutine from synchronous code.

    ``ScheduledTaskService`` is called from both startup code and async
    scheduler callbacks.  All calls are dispatched to the resident pool
    threads, where engines and connections are cached per thread.  Never
    use ``asyncio.run`` here even when no loop is running: ``bridge_session``
    binds to the thread's cached engine, whose asyncpg connections belong to
    that thread's resident loop — running them on a fresh ``asyncio.run``
    loop closes it and poisons every later query on the same pool thread
    ("Future attached to a different loop").
    """
    return _pool.submit(_run_on_pool_thread, coro).result(timeout=timeout)


async def run_db_async(coro: Awaitable[T], timeout: float = 30.0) -> T:
    """Await bridge-loop DB work from any event loop without blocking it.

    All bridge sessions (and their pooled connections) belong to pool threads,
    so coroutines using ``bridge_session``/``session_db_session`` must execute
    there even when awaited from the application loop.
    """
    return await asyncio.wait_for(
        asyncio.wrap_future(_pool.submit(_run_on_pool_thread, coro)), timeout=timeout
    )


def _shutdown_db_bridge() -> None:
    # 进程退出兜底：借池线程在其 loop 上 dispose 引擎；连接随进程退出由
    # OS/PG 回收，dispose 失败不阻断退出。
    with _registry_lock:
        loops = list(_loops)
        _loops.clear()
        _engines.clear()
    for loop in loops:
        for engine in getattr(loop, "bridge_engines", None) or []:
            try:
                _pool.submit(
                    lambda l=loop, e=engine: l.run_until_complete(e.dispose())
                ).result(timeout=5)
            except Exception:  # noqa: BLE001 - 退出路径不再抛错
                pass
    _pool.shutdown(wait=False)


atexit.register(_shutdown_db_bridge)
