# -*- coding: utf-8 -*-
"""测试套件公共配置。

Windows 本地开发环境没有 fcntl（Unix 专用），而 app.services 等模块在
顶层无条件导入它；此处仅在真实 fcntl 不可用时注入无操作替身，
Linux/CI 上不受影响。
"""
from __future__ import annotations

import os
import sys
import types

try:
    import fcntl  # noqa: F401
except ImportError:  # pragma: no cover - 仅 Windows 本地测试路径
    _fcntl_stub = types.ModuleType("fcntl")
    _fcntl_stub.LOCK_EX = 2
    _fcntl_stub.LOCK_SH = 1
    _fcntl_stub.LOCK_UN = 8
    _fcntl_stub.LOCK_NB = 4  # 与 Linux fcntl 常量一致；curated_facts 以 EX|NB 非阻塞轮询
    _fcntl_stub.flock = lambda *args, **kwargs: None
    sys.modules["fcntl"] = _fcntl_stub

os.environ.setdefault("TASK_REVIEW_STORAGE", "file")
os.environ.setdefault("SMART_EVENT_STORAGE", "file")
os.environ.setdefault("SCHEDULED_TASK_EXECUTION_STORAGE", "file")

from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace as NS
import pytest
import pytest_asyncio


@contextmanager
def _rebound_project_bound_state():
    """按当前 settings.project_id 重建 import 期项目绑定状态，退出还原。

    部分模块在首次 import 时即按当时的 settings.project_id 固化项目状态：
    - app.tools 构建全局工具注册表，tool_adapter 等模块又以
      ``from app.tools import global_tool_registry`` 持有该实例的模块级引用；
    - target_mode_contract 合并部署项目声明的 target_mode 契约到模块级字典；
    - mode_workflows 合并部署项目声明的固定问数工作流工具集并注册进 catalog。
    任何在收集期触达这些模块的测试都会把状态钉死在当时的部署项目上，使
    fixture 只改 settings.project_id 的项目专属测试（如
    project_config/test_guangdong_plugins.py）组合运行时项目工具/契约缺席。
    这里重建注册表并换绑 sys.modules 中所有仍指向旧实例的引用、重放项目
    声明合并；后续懒 import 的模块自然拿到新状态。退出时全部还原。
    app.tools 未导入时本 helper 会触发首次构建（约十几秒，仅发生一次），
    已导入时重建约 0.3s。
    """
    import app.tools as tools_module
    from app.agent.workflow import mode_workflows as mode_workflows_module
    from app.agent.workflow.target_mode_contract import (
        TARGET_MODE_CONTRACTS,
        _apply_declared_target_mode_contracts,
    )
    from app.tools import create_global_tool_registry

    old_registry = tools_module.global_tool_registry
    new_registry = create_global_tool_registry()
    holders = [
        module
        for module in list(sys.modules.values())
        if getattr(module, "global_tool_registry", None) is old_registry
    ]
    for module in holders:
        module.global_tool_registry = new_registry

    contracts_snapshot = dict(TARGET_MODE_CONTRACTS)
    _apply_declared_target_mode_contracts()
    specs_snapshot = {
        workflow_id: dict(spec)
        for workflow_id, spec in mode_workflows_module._QUERY_WORKFLOW_SPECS.items()
    }
    tool_sets_snapshot = dict(mode_workflows_module._QUERY_TOOL_SETS)
    mode_workflows_module._apply_declared_fixed_query_workflows(
        mode_workflows_module._load_declared_fixed_query_workflows()
    )
    try:
        yield new_registry
    finally:
        for module in holders:
            module.global_tool_registry = old_registry
        TARGET_MODE_CONTRACTS.clear()
        TARGET_MODE_CONTRACTS.update(contracts_snapshot)
        mode_workflows_module._QUERY_WORKFLOW_SPECS.clear()
        mode_workflows_module._QUERY_WORKFLOW_SPECS.update(specs_snapshot)
        mode_workflows_module._QUERY_TOOL_SETS.clear()
        mode_workflows_module._QUERY_TOOL_SETS.update(tool_sets_snapshot)
        mode_workflows_module._register_query_workflows()


@pytest.fixture
def rebind_project_bound_state():
    """提供按当前项目重建 import 期项目绑定状态的上下文管理器。

    用法：先打补丁 settings.project_id，再 ``with rebind_project_bound_state():``
    包住测试执行（顺序不能反，重建读取的就是当时的 project_id）。
    """
    return _rebound_project_bound_state


@pytest_asyncio.fixture
async def app_transcript_db(tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import create_async_engine
    from app.agent import session as session_module
    from app.agent.session.session_manager_db import SessionManagerDB
    from app.db.models_session import SessionDB, SessionMessageDB
    from app.db.session_repository import SessionRepository

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'transcripts.db'}")
    async with engine.begin() as conn:
        for model in (SessionDB, SessionMessageDB):
            await conn.run_sync(model.__table__.create)
    manager = SessionManagerDB()
    manager.repository = SessionRepository()
    manager.repository.engine = engine
    monkeypatch.setattr(manager.repository, "_pool_status", lambda: {})
    monkeypatch.setattr(session_module, "get_session_manager", lambda: manager)
    yield manager
    await engine.dispose()


@pytest.fixture
def social_mapping_db():
    """Execute actual mapping/report SQL in an isolated database without services."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.social.models import SocialSessionMapping
    from app.social.report_models import SocialReportResult
    engine = create_engine("sqlite:///:memory:")
    SocialSessionMapping.__table__.create(engine)
    SocialReportResult.__table__.create(engine)

    @asynccontextmanager
    async def factory():
        with Session(engine, expire_on_commit=False) as session:
            class Adapter:
                async def execute(self, *args, **kwargs):
                    return session.execute(*args, **kwargs)
                async def get(self, *args, **kwargs):
                    return session.get(*args, **kwargs)
                async def commit(self):
                    session.commit()
            yield Adapter()

    yield factory
    engine.dispose()


@pytest.fixture
def fake_lock_db(monkeypatch):
    """Model PostgreSQL session locks with one new connection per checkout."""
    import app.agent.runtime.session_advisory_lock as module
    locked, connections = set(), []

    class Connection:
        key = None
        invalidated = False
        unlock_error = False
        async def execution_options(self, **kwargs): return self
        async def execute(self, statement, params):
            key = params["key"]
            if "pg_try_advisory_lock" in str(statement):
                acquired = key not in locked
                if acquired:
                    locked.add(key)
                    self.key = key
                return NS(scalar=lambda: acquired)
            if self.unlock_error:
                raise RuntimeError("unlock connection failure")
            unlocked = self.key == key and key in locked
            if unlocked:
                locked.remove(key)
                self.key = None
            return NS(scalar=lambda: unlocked)
        async def invalidate(self):
            self.invalidated = True
            if self.key is not None:
                locked.discard(self.key)
                self.key = None

    @asynccontextmanager
    async def connect():
        conn = Connection()
        connections.append(conn)
        yield conn

    monkeypatch.setattr(module, "engine", NS(connect=connect))
    monkeypatch.setattr(module, "_pool_status", lambda: {})
    return NS(locked=locked, connections=connections)
