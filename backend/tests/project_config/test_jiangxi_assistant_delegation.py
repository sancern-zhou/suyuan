"""江西助手委派边界守护：关闭单次委派，DAG 不编排报告项目子模式。

2026-12-18：江西统一助手已通过能力插件直接挂载问数、知识、研判、报告与文档
能力，不需要单次委派；三个报告 DAG 子模式只归 report 父策略，assistant 既不
单次委派也不编排它们。锁定三件事：
1. manifest 的 assistant_sub_agent_modes 为空清单（关闭单次委派）；
2. assistant 的 call_sub_agent / run_agent_workflow 枚举与运行时校验同集合；
3. report 父模式仍独占三个项目子模式的编排。
"""
from pathlib import Path

import pytest

from app.agent.prompts import tool_registry
from app.agent.prompts.assistant_role_contract import web_assistant_role_contract
from app.agent.tool_adapter import get_tool_schemas
from app.agent.workflow import project_policy
from app.agent.workflow.delegation import delegation_error
from app.project_config.loader import load_project_context

REPO_ROOT = Path(__file__).resolve().parents[3]
DAG_SUBMODES = (
    "noise_query_monitoring",
    "noise_query_evaluation",
    "noise_expert_analysis",
)


def _jiangxi_context():
    return load_project_context("jiangxi", repo_root=REPO_ROOT)


@pytest.fixture
def jiangxi(monkeypatch):
    context = _jiangxi_context()
    backend = context.manifest.backend
    monkeypatch.setattr(project_policy, "active_backend", lambda: backend)
    monkeypatch.setattr(tool_registry, "_load_project_context", lambda: context)
    return context


def _target_schema(schemas, tool_name):
    if tool_name == "call_sub_agent":
        return schemas[tool_name]["parameters"]["properties"]["target_mode"]
    return schemas[tool_name]["parameters"]["properties"]["workflow"]["properties"][
        "nodes"
    ]["items"]["properties"]["target_mode"]


def test_manifest_declares_empty_assistant_sub_agent_modes(jiangxi):
    assert jiangxi.manifest.backend.assistant_sub_agent_modes == []


def test_assistant_does_not_expose_project_dag_submodes(jiangxi):
    schemas = {s["name"]: s for s in get_tool_schemas(mode="assistant")}
    direct = _target_schema(schemas, "call_sub_agent")
    dag = _target_schema(schemas, "run_agent_workflow")

    assert direct["enum"] == []
    dag_enum = set(dag["enum"])
    assert dag_enum, "assistant 仍应保留共享叶子子模式的编排枚举"
    assert dag_enum.isdisjoint({*DAG_SUBMODES, "office", "knowledge", "ppt", "board", "ops"})
    # 枚举内每个目标都必须被 workflow 通道放行；report 子模式与非叶子一律拒绝。
    assert all(delegation_error("assistant", [mode]) is None for mode in dag_enum)
    for mode in (*DAG_SUBMODES, "office"):
        assert delegation_error("assistant", [mode]) is not None
        assert delegation_error("assistant", [mode], channel="sub_agent") is not None
    message = delegation_error("assistant", ["office"], channel="sub_agent")
    assert message and "不开放单次委派" in message


def test_report_keeps_project_dag_submodes(jiangxi):
    schemas = {s["name"]: s for s in get_tool_schemas(mode="report")}
    dag = _target_schema(schemas, "run_agent_workflow")
    assert set(dag["enum"]) == set(DAG_SUBMODES)
    assert delegation_error("report", list(DAG_SUBMODES)) is None


def test_web_assistant_contract_uses_scoped_delegation_guidance(jiangxi):
    contract = web_assistant_role_contract()
    assert "任务量大、耗时长也不构成委派理由" in contract
    assert "单次委派仅限 target_mode 枚举内的场景" in contract
    assert "只有重任务才委派" not in contract
