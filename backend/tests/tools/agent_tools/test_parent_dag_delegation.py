"""Query/expert parents share DAG capability while specialist children stay bounded."""

from types import SimpleNamespace
import pytest

from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.agent.workflow.capabilities import build_child_capability_policy
from app.agent.workflow.delegation import (
    DAG_LEAF_MODES,
    LEAF_MODES,
    build_delegation_contract,
    dag_node_modes,
    delegation_error,
)
from app.tools.agent_tools.call_sub_agent import CallSubAgentTool
from app.tools.agent_tools.run_agent_workflow import RunAgentWorkflowTool


@pytest.fixture(autouse=True)
def isolated_workflows(monkeypatch, tmp_path):
    from app.agent.workflow.registry import ActiveWorkflowRegistry
    monkeypatch.setattr(RunAgentWorkflowTool, "_build_workflow_registry", staticmethod(ActiveWorkflowRegistry))
    monkeypatch.setattr("app.agent.workflow.result_cache._cache_root", lambda: tmp_path / "cache")
    monkeypatch.setattr("app.agent.workflow.journal.get_data_registry", lambda: tmp_path)


def test_parent_tools_and_project_prompt_receive_delegation_guidance(monkeypatch):
    monkeypatch.setattr("app.agent.prompts.tool_registry._get_project_tool_names_by_mode", lambda mode: None)
    monkeypatch.setattr("app.agent.prompts.tool_registry._get_project_disabled_tool_names", lambda: [])
    monkeypatch.setattr("app.agent.prompts.prompt_builder.load_project_mode_prompt", lambda mode: "项目职责边界")
    for mode in ("query", "expert"):
        tools = get_tools_by_mode(mode)
        assert {"run_agent_workflow", "call_sub_agent"}.issubset(tools)
        prompt = build_react_system_prompt(mode, available_tools=list(tools))
        assert "项目职责边界" in prompt
        assert "精简子 Agent 与依赖工作流" in prompt
        assert "query_monitoring_station" in prompt
        assert "能一次批量取数时优先批量查询" in prompt
        assert "DAG 会增加模型调用" in prompt
    assert "expert_meteorology" in build_react_system_prompt("expert")
    # Data-source catalogs can mention expert routing; only the delegation contract
    # determines which child types the query parent is authorized to call.
    assert "expert_meteorology" not in build_delegation_contract("query", ["run_agent_workflow"])
    assert "精简子 Agent 与依赖工作流" not in build_react_system_prompt("query", available_tools=["execute_python"])


def test_leaf_registries_strip_both_delegation_tools():
    checked = set()
    for mode in sorted(LEAF_MODES):
        try:
            tools = get_tools_by_mode(mode)
        except ValueError as exc:
            # LEAF_MODES 是跨部署并集：项目专属叶模式（如广东组分问数/组分专家）
            # 由项目分支声明，未声明的部署没有对应注册表，无从校验。只放行
            # 「恰为该模式未注册」这一种情况，其余异常照常失败。
            assert str(exc) == f"Unknown mode: {mode}", (mode, exc)
            continue
        assert not {"run_agent_workflow", "call_sub_agent"}.intersection(tools), mode
        checked.add(mode)
    # 共享叶模式必须在当前部署可查，防止上面的跳过把整个循环静默放空。
    assert {"query_forecast", "expert_analysis", "office"} <= checked
    restricted = build_child_capability_policy(allow_delegation=False).filter_registry(
        {"run_agent_workflow": object(), "call_sub_agent": object(), "execute_python": object()},
    )
    assert set(restricted) == {"execute_python"}
    assert delegation_error("query", ["query_forecast"]) is None
    assert delegation_error("query", ["expert_analysis"])
    assert delegation_error("expert", ["expert_analysis"]) is None


def test_dag_schema_and_runtime_only_enumerate_leaf_modes():
    """DAG 节点枚举与 workflow 通道校验统一收敛到叶子 Agent（2026-12-18）。

    助手把报告核查类任务派成单节点 office DAG（当日轨迹复盘）的根因是工具面
    仍枚举非叶子共享模式；枚举、描述与运行时校验三处必须同一叶子集合。
    """
    from app.agent.workflow.project_policy import child_modes

    schema = RunAgentWorkflowTool().get_function_schema()
    enum = schema["parameters"]["properties"]["workflow"]["properties"]["nodes"]["items"]["properties"]["target_mode"]["enum"]
    assert set(enum) == set(dag_node_modes())
    assert not {"office", "knowledge", "ppt", "board", "ops"} & set(enum)
    assert {"query_monitoring", "query_monitoring_station", "expert_meteorology"} <= set(enum)
    assert set(enum) <= DAG_LEAF_MODES | set(child_modes())
    assert "办公文档由你直接完成" in schema["description"]
    # workflow 通道对一切父模式拒绝非叶子目标；call_sub_agent 直连通道不受影响
    assert delegation_error("assistant", ["office"]) is not None
    assert delegation_error("expert", ["expert_meteorology"]) is None
    assert delegation_error("expert", ["expert_meteorology"], channel="sub_agent") is None


def test_call_sub_agent_enum_matches_runtime_per_parent():
    """无项目父策略时 call_sub_agent 枚举必须与运行时硬校验同集合。

    query/expert 照共享父边界只列精简子集合；ops 等其余父模式排除 assistant
    专属 office 与项目工作流子模式。此前枚举展示全量 23 个模式、运行时才拒收，
    模型照枚举提交清单外目标要白跑一轮校验才知道边界（2026-12-18 实测）。
    """
    from copy import deepcopy

    from app.agent.workflow.project_policy import scope_delegation_schema
    from app.agent.workflow.target_mode_contract import target_mode_values

    direct = {
        "name": "call_sub_agent",
        "description": "direct delegation tool",
        "parameters": {"type": "object", "properties": {
            "target_mode": {"enum": target_mode_values(), "description": "d"},
        }},
    }

    def scoped_enum(mode):
        scoped = scope_delegation_schema(deepcopy(direct), mode)
        return set(scoped["parameters"]["properties"]["target_mode"]["enum"])

    from app.agent.workflow.delegation import EXPERT_CHILD_MODES, QUERY_CHILD_MODES

    registered = set(target_mode_values())
    # 枚举 = 共享父边界 ∩ 当前部署已注册契约（query_component 等项目契约按部署出现）。
    assert scoped_enum("query") == QUERY_CHILD_MODES & registered
    assert scoped_enum("expert") == EXPERT_CHILD_MODES & registered
    assert scoped_enum("query") <= scoped_enum("expert")
    ops_enum = scoped_enum("ops")
    assert "office" not in ops_enum
    assert {"query_monitoring_station", "knowledge"} <= ops_enum
    assert ops_enum <= registered
    # 有项目父策略的父模式（assistant 等）走既有收窄逻辑，不在本用例范围。


def test_no_policy_schema_scoping_matches_runtime_for_dag_and_empty_whitelist(monkeypatch):
    """无项目父策略时 DAG 枚举也须按父模式收口，且 assistant 声明白名单后枚举与之一致。

    2026-12-18 江西：报告项目子模式只归 report 父策略，assistant 无父策略时
    运行时会拒绝这些项目子模式，但 DAG 基础枚举仍全量列出；声明
    assistant_sub_agent_modes 后单次委派枚举也须只剩声明场景（空声明=不开放）。
    """
    from copy import deepcopy

    from app.agent.workflow import project_policy
    from app.agent.workflow.project_policy import scope_delegation_schema
    from app.agent.workflow.target_mode_contract import target_mode_values
    from app.project_config.models import BackendManifest

    backend = BackendManifest.model_validate({
        "agent_mode_tools": {"report": ["run_agent_workflow"], "noise_query_monitoring": ["read_file"]},
        "mode_prompt_files": {"noise_query_monitoring": "projects/sample/nqm.md"},
        "agent_workflow_modes": {"noise_query_monitoring": {
            "positioning": "监测问数", "scope": "取数", "boundary": "不研判",
            "outputs": "数据文件", "max_iterations": 6, "timeout_seconds": 120,
        }},
        "agent_workflow_parents": {"report": {"child_modes": ["noise_query_monitoring"]}},
        "assistant_sub_agent_modes": [],
    })
    monkeypatch.setattr(project_policy, "active_backend", lambda: backend)

    registered = set(target_mode_values())
    assert "noise_query_monitoring" in registered

    direct = {
        "name": "call_sub_agent",
        "description": "direct delegation tool",
        "parameters": {"type": "object", "properties": {
            "target_mode": {"enum": list(target_mode_values()), "description": "d"},
        }},
    }
    dag = {
        "name": "run_agent_workflow",
        "description": "dag orchestration tool",
        "parameters": {"type": "object", "properties": {
            "workflow": {"type": "object", "properties": {"nodes": {"type": "array", "items": {
                "type": "object", "properties": {"target_mode": {"enum": list(target_mode_values()), "description": "d"}},
            }}}},
        }},
    }

    def enums(parent_mode):
        direct_schema = scope_delegation_schema(deepcopy(direct), parent_mode)
        dag_schema = scope_delegation_schema(deepcopy(dag), parent_mode)
        return (
            set(direct_schema["parameters"]["properties"]["target_mode"]["enum"]),
            set(dag_schema["parameters"]["properties"]["workflow"]["properties"]["nodes"]["items"]["properties"]["target_mode"]["enum"]),
        )

    # assistant 空声明：单次委派枚举为空，盲调拒绝提示明确不开放。
    direct_enum, dag_enum = enums("assistant")
    assert direct_enum == set()
    assert "noise_query_monitoring" not in dag_enum
    assert "office" not in dag_enum and "knowledge" not in dag_enum
    assert "query_monitoring_station" in dag_enum and "expert_analysis" in dag_enum
    # DAG 枚举每一项都必须被 workflow 通道放行（枚举与运行时同集合）。
    assert all(delegation_error("assistant", [mode]) is None for mode in dag_enum)
    assert delegation_error("assistant", ["noise_query_monitoring"])
    empty_message = delegation_error("assistant", ["office"], channel="sub_agent")
    assert empty_message and "不开放单次委派" in empty_message

    # 非空声明：单次委派枚举只剩声明场景；DAG 枚举不受声明影响。
    backend = BackendManifest.model_validate({
        "agent_mode_tools": {"report": ["run_agent_workflow"], "noise_query_monitoring": ["read_file"]},
        "mode_prompt_files": {"noise_query_monitoring": "projects/sample/nqm.md"},
        "agent_workflow_modes": {"noise_query_monitoring": {
            "positioning": "监测问数", "scope": "取数", "boundary": "不研判",
            "outputs": "数据文件", "max_iterations": 6, "timeout_seconds": 120,
        }},
        "agent_workflow_parents": {"report": {"child_modes": ["noise_query_monitoring"]}},
        "assistant_sub_agent_modes": ["office"],
    })
    monkeypatch.setattr(project_policy, "active_backend", lambda: backend)
    direct_enum, dag_enum = enums("assistant")
    assert direct_enum == {"office"}
    assert "noise_query_monitoring" not in dag_enum
    assert delegation_error("assistant", ["office"], channel="sub_agent") is None
    assert delegation_error("assistant", ["knowledge"], channel="sub_agent")

    # query/expert 无项目父策略：DAG 与单次委派枚举都收口到共享父边界。
    for parent in ("query", "expert"):
        direct_enum, dag_enum = enums(parent)
        assert direct_enum == dag_enum
        assert all(delegation_error(parent, [mode]) is None for mode in dag_enum)

    # 无共享父边界且无父策略的父模式：排除项目子模式；叶子父模式无 DAG 枚举。
    ops_direct, ops_dag = enums("ops")
    assert "office" not in ops_direct and "noise_query_monitoring" not in ops_direct
    assert "noise_query_monitoring" not in ops_dag and "office" not in ops_dag
    assert all(delegation_error("ops", [mode]) is None for mode in ops_dag)
    assert enums("expert_analysis") == (set(), set())


def test_pure_project_parent_contract_lists_only_project_children(monkeypatch):
    """纯项目父模式（共享父边界无记录）的委派契约只列项目 child_modes：

    清单外共享子模式对它不可委派（delegation_error 拒绝），不得出现在其
    上下文；共享大气路由规则已从契约构建移除（领域路由由项目编排提示词承载）。
    """
    from app.project_config.models import BackendManifest

    from app.agent.workflow import project_policy

    backend = BackendManifest.model_validate({
        "agent_mode_tools": {"report": ["run_agent_workflow"], "noise_query_monitoring": ["read_file"]},
        "mode_prompt_files": {"noise_query_monitoring": "projects/sample/nqm.md"},
        "agent_workflow_modes": {"noise_query_monitoring": {
            "positioning": "监测问数", "scope": "取数", "boundary": "不研判",
            "outputs": "数据文件", "max_iterations": 6, "timeout_seconds": 120,
        }},
        "agent_workflow_parents": {"report": {"child_modes": ["noise_query_monitoring"]}},
    })
    monkeypatch.setattr(project_policy, "active_backend", lambda: backend)

    contract = build_delegation_contract("report", ["run_agent_workflow"])

    assert "项目内部工作流" in contract
    assert "noise_query_monitoring" in contract
    assert "query_monitoring_station" not in contract
    assert "expert_meteorology" not in contract
    assert "静稳" not in contract  # 共享 _ROUTING_RULES 不得进入纯项目父

    # 混合父（assistant 在共享父边界表中）保留共享+项目全量契约
    assert "query_monitoring_station" in build_delegation_contract("query", ["run_agent_workflow"])


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,target", [
    ("query", "expert_analysis"), ("query", "report"),
    ("expert", "expert"), ("expert_analysis", "query_forecast"),
])
async def test_direct_and_dag_calls_reject_scope_escape(mode, target):
    context = SimpleNamespace(runtime_mode=mode)
    direct = await CallSubAgentTool().execute(context=context, target_mode=target, goal="test")
    assert direct["success"] is False
    dag = await RunAgentWorkflowTool().execute(context=context, workflow={
        "nodes": [{"task_id": "n", "target_mode": target, "goal": "test",
                   "task_contract": {"deliverables": ["结果"]}}],
    })
    assert dag["success"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,target", [
    ("query", "query_monitoring_station"), ("query", "query_monitoring_city"),
    ("query", "query_forecast"), ("expert", "expert_analysis"), ("expert", "expert_meteorology"),
])
async def test_parent_dag_dispatches_narrow_child_with_its_mode(mode, target, monkeypatch, tmp_path):
    monkeypatch.setattr("app.agent.workflow.result_cache._cache_root", lambda: tmp_path)
    calls = []
    class Child:
        async def execute(self, **kwargs):
            calls.append(kwargs)
            return {"success": True, "status": "success", "data": {}}
    monkeypatch.setattr(RunAgentWorkflowTool, "_build_sub_agent_tool", staticmethod(Child))
    result = await RunAgentWorkflowTool().execute(
        context=SimpleNamespace(runtime_mode=mode),
        workflow={"nodes": [{"task_id": "n", "target_mode": target, "goal": "test",
                             "task_contract": {"deliverables": ["结果"]}}]},
    )
    assert result["success"] is True
    assert calls[0]["target_mode"] == target
    assert calls[0]["context"].runtime_mode == mode
