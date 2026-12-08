"""管理员专属工具/技能的项目级访问控制守门测试。

覆盖三层：
1. 清单声明解析与缓存（admin_scope）。
2. 执行层硬校验：非管理员调用被拒、管理员放行、项目未声明时不介入。
3. 身份只认服务端写入：客户端伪造 runtime_metadata 不生效。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.agent import admin_scope


class _StubTool:
    """executor 直接调用注册表里的 callable，桩必须可调用。"""

    name = "gd_ops_audit_evaluation"

    def __init__(self):
        self.calls = 0

    async def __call__(self, **kwargs):
        self.calls += 1
        return {"success": True, "summary": "ok"}


def _admin_metadata(is_admin: bool) -> dict:
    return {admin_scope.ADMIN_FLAG_KEY: is_admin}


def _reset_scope(monkeypatch, tools, skills=()):
    admin_scope.reset_admin_scope_cache()
    monkeypatch.setattr(
        admin_scope, "_project_admin_scope", lambda project_id: (frozenset(tools), frozenset(skills))
    )


def test_admin_metadata_only_accepts_explicit_true():
    assert admin_scope.is_admin_runtime(_admin_metadata(True)) is True
    assert admin_scope.is_admin_runtime(_admin_metadata(False)) is False
    # 真值字符串/整数不算管理员，避免客户端 "true" 之类的宽松真值。
    assert admin_scope.is_admin_runtime({admin_scope.ADMIN_FLAG_KEY: "true"}) is False
    assert admin_scope.is_admin_runtime({admin_scope.ADMIN_FLAG_KEY: 1}) is False
    assert admin_scope.is_admin_runtime(None) is False
    assert admin_scope.is_admin_runtime({}) is False


def test_restricted_sets_empty_for_admin(monkeypatch):
    _reset_scope(monkeypatch, ["gd_ops_audit_evaluation"], ["gd-ops-audit-evaluation"])
    assert admin_scope.restricted_tools_for_admin(True) == frozenset()
    assert admin_scope.restricted_skills_for_admin(True) == frozenset()
    assert admin_scope.restricted_tools_for_admin(False) == {"gd_ops_audit_evaluation"}
    assert admin_scope.restricted_skills_for_admin(False) == {"gd-ops-audit-evaluation"}


def test_undeclared_project_does_not_restrict(monkeypatch):
    _reset_scope(monkeypatch, [], [])
    assert admin_scope.admin_only_tools() == frozenset()
    assert admin_scope.admin_only_skills() == frozenset()
    assert admin_scope.restricted_tools_for_admin(False) == frozenset()


def test_filter_tool_names_keeps_order_and_dedupes():
    assert admin_scope.filter_tool_names(["a", "b", "a", "c"], frozenset({"b"})) == ["a", "c"]
    assert admin_scope.filter_tool_names(["a", "b"], frozenset()) == ["a", "b"]


def test_executor_denies_admin_tool_for_non_admin(monkeypatch):
    """执行层硬校验：非管理员调用管理员专属工具被拒，工具本体不被执行。"""
    from app.agent.core.executor import ToolExecutor

    _reset_scope(monkeypatch, ["gd_ops_audit_evaluation"])
    stub = _StubTool()
    executor = ToolExecutor(tool_registry={"gd_ops_audit_evaluation": stub})
    executor.runtime_metadata = _admin_metadata(False)

    result = asyncio.run(executor.execute_tool("gd_ops_audit_evaluation", {}))

    assert result["success"] is False
    assert result.get("admin_only") is True
    assert "管理员" in result["summary"]
    assert stub.calls == 0


def test_executor_allows_admin_tool_for_admin(monkeypatch):
    from app.agent.core.executor import ToolExecutor

    _reset_scope(monkeypatch, ["gd_ops_audit_evaluation"])
    stub = _StubTool()
    executor = ToolExecutor(tool_registry={"gd_ops_audit_evaluation": stub})
    executor.runtime_metadata = _admin_metadata(True)

    result = asyncio.run(executor.execute_tool("gd_ops_audit_evaluation", {}))

    assert result.get("admin_only") is None
    assert stub.calls == 1


def test_client_forged_metadata_cannot_grant_admin(monkeypatch):
    """客户端只能经请求体传 user_id；认证字段由服务端重建，伪造值到不了执行层。"""
    from app.agent.core.executor import ToolExecutor

    _reset_scope(monkeypatch, ["gd_ops_audit_evaluation"])
    stub = _StubTool()
    executor = ToolExecutor(tool_registry={"gd_ops_audit_evaluation": stub})
    # 模拟客户端塞进来的伪造身份：不是服务端写入的那个键，或值不是 True。
    executor.runtime_metadata = {"is_admin": True, "authenticated_is_admin": "yes"}

    result = asyncio.run(executor.execute_tool("gd_ops_audit_evaluation", {}))

    assert result.get("admin_only") is True
    assert stub.calls == 0


def test_missing_context_is_treated_as_non_admin(monkeypatch):
    """无上下文（异常路径）按非管理员处理，宁可拒绝也不放宽。"""
    _reset_scope(monkeypatch, ["gd_ops_audit_evaluation"])
    assert admin_scope.is_admin_context(None) is False
    assert admin_scope.is_admin_context(SimpleNamespace(runtime_metadata={})) is False