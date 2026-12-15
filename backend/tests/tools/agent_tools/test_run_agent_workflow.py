import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agent.session import session_resolver
from app.tools.agent_tools.call_sub_agent import CallSubAgentTool
from app.tools.agent_tools.run_agent_workflow import RunAgentWorkflowTool


def _deployment_declares_report_policy():
    """当前部署项目是否声明了 report 父策略（报告 DAG 边界以项目清单为准）。"""
    try:
        from app.agent.workflow.project_policy import parent_policy

        return parent_policy("report") is not None
    except Exception:
        return False


# 共享大气清单场景仅在未声明 report 父策略的部署上适用（许昌/广东）；
# 项目策略部署（如江西）的边界语义由项目清单测试覆盖。
requires_shared_report_boundary = pytest.mark.skipif(
    _deployment_declares_report_policy(),
    reason="当前部署项目声明了 agent_workflow_parents.report：报告 DAG 子模式边界以项目清单为准",
)


@pytest.fixture(autouse=True)
def _isolated_workflow_cache(tmp_path, monkeypatch):
    """节点成果缓存指向临时目录：测试不读写真实 registry 缓存。"""
    monkeypatch.setattr(
        "app.agent.workflow.result_cache._cache_root",
        lambda: tmp_path / "workflow_cache",
    )
    from app.agent.workflow.registry import ActiveWorkflowRegistry
    from app.agent.workflow import journal
    monkeypatch.setattr(RunAgentWorkflowTool, "_build_workflow_registry", staticmethod(ActiveWorkflowRegistry))
    monkeypatch.setattr(journal, "get_data_registry", lambda: tmp_path)
    async def no_persisted_session(*args, **kwargs):
        return None
    monkeypatch.setattr(session_resolver, "load_session_for_mode", no_persisted_session)


def test_run_agent_workflow_schema_documents_free_form_dag():
    schema = RunAgentWorkflowTool().get_function_schema()
    description = schema["description"]
    properties = schema["parameters"]["properties"]

    # 低频工具描述只保留路由/必填字段/阅读指引（实测 ~0.5K）：
    # 编排方法与模式契约均不内联，分别走 view_skill 与 describe_mode。
    for token in (
        "自主决定",
        "dependencies",
        "goal",
        "result_schema",
        "describe_mode",
    ):
        assert token in description
    assert len(description) < 1_500

    assert "workflow" in properties
    node_properties = properties["workflow"]["properties"]["nodes"]["items"]["properties"]
    # 节点预算由系统管理，编排不再输入 max_iterations/timeout_seconds
    assert "max_iterations" not in node_properties
    assert "timeout_seconds" not in node_properties
    assert "workflow_template" not in properties
    assert "template_options" not in properties
    assert schema["parameters"]["required"] == ["workflow"]
    node_schema = properties["workflow"]["properties"]["nodes"]["items"]["properties"]
    assert {"query", "expert", "report"}.isdisjoint(node_schema["target_mode"]["enum"])
    # 子模式定位与边界不进描述，合法取值仍在 enum：模型按 describe_mode 查契约
    assert {"expert_meteorology", "expert_analysis"} <= set(node_schema["target_mode"]["enum"])
    call_target_mode = CallSubAgentTool().get_function_schema()["parameters"]["properties"]["target_mode"]
    assert call_target_mode["enum"] == node_schema["target_mode"]["enum"]


def test_run_agent_workflow_schema_defers_target_mode_contract_to_describe_mode():
    """模式契约不内联（固定上下文成本），改由 describe_mode 按需披露。"""
    schema = RunAgentWorkflowTool().get_function_schema()
    description = schema["description"]
    target_mode = schema["parameters"]["properties"]["workflow"]["properties"]["nodes"]["items"]["properties"]["target_mode"]

    assert "定位与边界" not in description
    assert "describe_mode" in description
    assert "describe_mode" in target_mode["description"]
    # 领域路由已从共享契约移除：由项目编排提示词承载
    assert "静稳" not in description
    assert "六参数浓度" not in description
    assert {"query", "expert", "report"}.isdisjoint(target_mode["enum"])
    call_target_mode = CallSubAgentTool().get_function_schema()["parameters"]["properties"]["target_mode"]
    assert call_target_mode["enum"] == target_mode["enum"]


def test_run_agent_workflow_schema_keeps_redlines_and_hides_contract_fields():
    """业务红线留在描述（DAG 首试失败代价高，细则在技能）；字段级契约不进 schema。"""
    schema = RunAgentWorkflowTool().get_function_schema()
    description = schema["description"]
    assert "主模式不作子节点" in description
    assert "禁止子代理取原始明细后自行汇总计算" in description
    assert "input_contracts" not in description
    assert "output_contract" not in description
    assert "input_contracts" not in schema["parameters"]["properties"]["workflow"]["properties"]["nodes"]["items"]["properties"]
    assert "output_contract" not in schema["parameters"]["properties"]["workflow"]["properties"]["nodes"]["items"]["properties"]


@pytest.mark.asyncio
async def test_expert_node_does_not_require_fixed_task_contract(monkeypatch):
    seen = {}

    class FakeSubAgentTool:
        async def execute(self, **kwargs):
            seen.update(kwargs)
            return {"status": "success", "success": True, "data": {}}

    monkeypatch.setattr(RunAgentWorkflowTool, "_build_sub_agent_tool", staticmethod(FakeSubAgentTool))
    result = await RunAgentWorkflowTool().execute(
        workflow={"workflow_id": "simple-expert", "nodes": [{
            "task_id": "analysis",
            "target_mode": "expert_analysis",
            "goal": "回答一个独立分析问题",
        }]},
        run_in_background=False,
    )
    assert result["success"] is True
    assert seen["goal"] == "回答一个独立分析问题"
    assert seen["task_contract"] is None


def test_call_sub_agent_extracts_current_tool_result_file_handles():
    events = [{
        "type": "tool_result",
        "data": {
            "file_path": "backend/backend_data_registry/source.json",
            "report_file_paths": ["backend/backend_data_registry/report.json"],
            "result": {
                "data_file_paths": ["backend/backend_data_registry/calculated.json"],
                "resources": [{
                    "locator": {"path": "backend/backend_data_registry/chart.png"}
                }],
            },
        },
    }]

    assert CallSubAgentTool()._extract_file_paths(events) == [
        "backend/backend_data_registry/source.json",
        "backend/backend_data_registry/report.json",
        "backend/backend_data_registry/calculated.json",
        "backend/backend_data_registry/chart.png",
    ]


@pytest.mark.asyncio
async def test_run_agent_workflow_passes_upstream_file_handles_to_dependent_nodes(monkeypatch):
    calls = []

    class FakeSubAgentTool:
        async def execute(self, **kwargs):
            calls.append(kwargs)
            data = {}
            if "查询" in kwargs["goal"]:
                data["file_paths"] = [f"backend/data/{kwargs['goal']}.json"]
            return {
                "status": "success",
                "success": True,
                "result": kwargs["goal"],
                "data": {
                    **data,
                    "result_envelope": {
                        "status": "completed",
                        "summary": "已完成空气质量查询",
                        "evidence": [{"ref_id": "air-1", "kind": "table"}],
                        "uncertainties": [],
                        "data_gaps": [],
                    },
                },
            }

    monkeypatch.setattr(
        RunAgentWorkflowTool,
        "_build_sub_agent_tool",
        staticmethod(lambda: FakeSubAgentTool()),
    )
    result = await RunAgentWorkflowTool().execute(
        workflow={
            "workflow_id": "handles-1",
            "nodes": [
                {"task_id": "air", "target_mode": "query_monitoring_city", "goal": "查询空气质量"},
                {
                    "task_id": "merge",
                    "target_mode": "expert_analysis", "task_contract": {"protocol_version": "workflow.v1", "question": "分析指定数据", "deliverables": ["分析结论"]},
                    "goal": "交叉分析",
                    "dependencies": ["air"],
                },
            ],
        },
    )

    assert result["success"] is True, result
    merge_call = next(call for call in calls if call["goal"] == "交叉分析")
    context = merge_call["context_str"]
    assert "## 上游节点结论摘要" in context
    assert "已完成空气质量查询" in context
    assert "backend/data/查询空气质量.json" not in context
    assert "tool_calls" not in context
    assert "不要根据摘要重新查询同一数据源" in context
    assert merge_call["_upstream_handles"][0]["handle_type"] == "file_path"


@pytest.mark.asyncio
async def test_run_agent_workflow_dispatches_parallel_nodes_and_injects_dependencies(monkeypatch):
    calls = []

    class FakeSubAgentTool:
        async def execute(self, **kwargs):
            calls.append(kwargs)
            return {
                "status": "success",
                "success": True,
                "result": kwargs["goal"],
                "data": {"goal": kwargs["goal"]},
            }

    monkeypatch.setattr(
        RunAgentWorkflowTool,
        "_build_sub_agent_tool",
        staticmethod(lambda: FakeSubAgentTool()),
    )
    result = await RunAgentWorkflowTool().execute(
        workflow={
            "workflow_id": "report-1",
            "nodes": [
                {"task_id": "air", "target_mode": "expert_analysis", "task_contract": {"protocol_version": "workflow.v1", "question": "分析指定数据", "deliverables": ["分析结论"]}, "goal": "分析空气质量"},
                {"task_id": "weather", "target_mode": "expert_analysis", "task_contract": {"protocol_version": "workflow.v1", "question": "分析指定数据", "deliverables": ["分析结论"]}, "goal": "分析气象条件"},
                {
                    "task_id": "merge",
                    "target_mode": "expert_analysis", "task_contract": {"protocol_version": "workflow.v1", "question": "分析指定数据", "deliverables": ["分析结论"]},
                    "goal": "交叉分析",
                    "dependencies": ["air", "weather"],
                },
            ],
        },
        max_concurrency=2,
    )

    assert result["success"] is True, result
    assert result["data"]["status"] == "succeeded"
    merge_call = next(call for call in calls if call["goal"] == "交叉分析")
    assert "分析空气质量" not in merge_call["context_str"]
    assert "分析气象条件" not in merge_call["context_str"]
    assert all(call["_force_isolated_session"] is True for call in calls)
    # 无步数上限模式：节点未显式配置时不再注入迭代预算
    assert all(call["max_iterations"] is None for call in calls)
    assert all(
        node["timeout_seconds"] == 900
        for node in result["data"]["node_results"].values()
    )


@pytest.mark.asyncio
async def test_run_agent_workflow_applies_domain_expert_limits(monkeypatch):
    calls = []

    class FakeSubAgentTool:
        async def execute(self, **kwargs):
            calls.append(kwargs)
            return {"status": "success", "success": True, "result": "ok", "data": {}}

    monkeypatch.setattr(
        RunAgentWorkflowTool,
        "_build_sub_agent_tool",
        staticmethod(lambda: FakeSubAgentTool()),
    )
    result = await RunAgentWorkflowTool().execute(
        workflow={
            "workflow_id": "specialist-limits",
            "nodes": [
                {"task_id": "weather", "target_mode": "expert_meteorology", "goal": "气象分析",
                 "task_contract": {"protocol_version": "workflow.v1", "question": "静稳形势",
                                   "deliverables": ["静稳指数"]}},
                {"task_id": "analysis", "target_mode": "expert_analysis", "goal": "常规分析",
                 "task_contract": {"protocol_version": "workflow.v1", "question": "超标统计",
                                   "deliverables": ["超标频次统计"]}},
            ],
        },
    )

    assert result["success"] is True, result
    by_mode = {call["target_mode"]: call for call in calls}
    # 迭代预算不再注入默认值（None=不限）；超时下限 900s 仍然生效
    assert by_mode["expert_meteorology"]["max_iterations"] is None
    assert by_mode["expert_analysis"]["max_iterations"] is None
    views = result["data"]["node_results"]
    assert views["weather"]["target_mode"] == "expert_meteorology"
    assert views["weather"]["timeout_seconds"] == 900
    assert views["analysis"]["target_mode"] == "expert_analysis"
    assert views["analysis"]["timeout_seconds"] == 900


@pytest.mark.asyncio
async def test_run_agent_workflow_rejects_invalid_nodes():
    result = await RunAgentWorkflowTool().execute(
        workflow={
            "workflow_id": "invalid",
            "nodes": [{"task_id": "missing-goal", "target_mode": "expert_analysis"}],
        }
    )
    assert result["success"] is False
    assert "缺少 target_mode 或 goal" in result["result"]


@pytest.mark.asyncio
async def test_run_agent_workflow_returns_node_envelopes(monkeypatch):
    calls = []

    class FakeSubAgentTool:
        async def execute(self, **kwargs):
            calls.append(kwargs)
            return {
                "status": "success",
                "success": True,
                "result": kwargs["goal"],
                "data": {
                    "result_envelope": {
                        "status": "completed",
                        "summary": kwargs["goal"],
                        "outputs": {},
                        "evidence": [{"source": kwargs["goal"]}],
                        "artifacts": [],
                    }
                },
            }

    monkeypatch.setattr(
        RunAgentWorkflowTool,
        "_build_sub_agent_tool",
        staticmethod(lambda: FakeSubAgentTool()),
    )
    result = await RunAgentWorkflowTool().execute(
        workflow={
            "workflow_id": "report-1",
            "nodes": [
                {"task_id": "air", "target_mode": "expert_analysis", "task_contract": {"protocol_version": "workflow.v1", "question": "分析指定数据", "deliverables": ["分析结论"]}, "goal": "空气分析"},
                {"task_id": "weather", "target_mode": "expert_analysis", "task_contract": {"protocol_version": "workflow.v1", "question": "分析指定数据", "deliverables": ["分析结论"]}, "goal": "气象分析"},
                {
                    "task_id": "synthesis",
                    "target_mode": "expert_analysis", "task_contract": {"protocol_version": "workflow.v1", "question": "分析指定数据", "deliverables": ["分析结论"]},
                    "goal": "交叉分析",
                    "dependencies": ["air", "weather"],
                },
            ],
        },
    )
    assert result["success"] is True, result
    assert result["data"]["status"] == "succeeded"
    assert result["data"]["node_results"]["air"]["result_envelope"]["status"] == "completed"
    assert result["data"]["node_errors"] == {}
    assert set(result["data"]["node_lineage"]) == {"air", "weather", "synthesis"}
    assert all(call["target_mode"] != "report" for call in calls)


@pytest.mark.asyncio
async def test_run_agent_workflow_requires_workflow_definition():
    result = await RunAgentWorkflowTool().execute()
    assert result["success"] is False
    assert "workflow" in result["result"]


@pytest.mark.asyncio
async def test_run_agent_workflow_returns_compact_view_and_persists_full_results(monkeypatch, tmp_path):
    """父 Agent 只拿紧凑视图（findings 数值+句柄），全文落盘并登记资源。"""
    import json as _json

    monkeypatch.setattr(
        "app.utils.path_config.get_sessions_dir",
        lambda: tmp_path / "sessions",
    )
    embedded_json = (
        "```json\n"
        + _json.dumps({
            "status": "completed_with_gaps",
            "findings": [{"statement": "内嵌重复，不应进摘要"}],
            "padding": "x" * 5000,
        }, ensure_ascii=False)
        + "\n```"
    )
    answer = "## 核心判断\n\n无轻度以上污染。\n\n" + embedded_json

    class FakeSubAgentTool:
        async def execute(self, **kwargs):
            return {
                "status": "success",
                "success": True,
                "result": answer,
                "data": {
                    "file_paths": [
                        "backend/backend_data_registry/sessions/child/data/memo.md"
                    ],
                    "resource_refs": [{
                        "resource_id": "res-1",
                        "source_session_id": "child-1",
                    }],
                    "structured_result": {
                        "status": "completed_with_gaps",
                        "findings": [
                            {"statement": "PM2.5 与 CO 小时相关系数 r=0.62", "evidence_ids": ["ev-1"]},
                            {"statement": "污染峰值出现在 09-30 14时、58.5 μg/m³"},
                        ],
                        "evidence": [{"ref_id": "ev-1", "kind": "table", "label": "相关矩阵"}],
                    },
                    "result_envelope": {
                        "status": "completed_with_gaps",
                        "summary": "分析完成。\n" + embedded_json,
                        "evidence": [],
                        "outputs": {"data_gaps": ["组分数据缺测"]},
                    },
                },
                "metadata": {
                    "iterations": 3,
                    "thought": "t" * 3000,
                    "capability_policy": {"a": 1},
                },
            }

    monkeypatch.setattr(
        RunAgentWorkflowTool,
        "_build_sub_agent_tool",
        staticmethod(lambda: FakeSubAgentTool()),
    )
    # expert 父模式承载本测试（compact 视图与落盘机制，与报告边界无关）：
    # report 父的项目策略部署（如江西）会把大气子模式拒之门外。
    context = SimpleNamespace(runtime_mode="expert", session_id="expert_session_compact")
    result = await RunAgentWorkflowTool().execute(
        context=context,
        workflow={
            "workflow_id": "compact-1",
            "nodes": [{
                "task_id": "corr",
                "target_mode": "expert_analysis",
                "goal": "相关性分析",
                "max_iterations": 20,
                "timeout_seconds": 360,
                "task_contract": {
                    "protocol_version": "workflow.v1",
                    "question": "相关性",
                    "deliverables": ["相关矩阵"],
                },
            }],
        },
    )

    assert result["success"] is True, result
    data = result["data"]
    assert "snapshot" not in data
    view = data["node_results"]["corr"]
    findings_text = _json.dumps(view["result_envelope"]["findings"], ensure_ascii=False)
    assert "r=0.62" in findings_text
    assert "58.5" in findings_text
    assert "```json" not in view["result_envelope"]["summary"]
    assert view["resource_ids"] == ["res-1"]
    assert view["iterations"] == 3
    # 编排传入的预算被丢弃（节点预算由系统管理），无步数上限
    assert view["max_iterations"] is None
    assert view["result_envelope"]["data_gaps"] == ["组分数据缺测"]
    assert "thought" not in _json.dumps(view, ensure_ascii=False)
    # 全文落盘到统一资源目录并登记为会话资源
    assert data["full_results"]["path"].endswith("workflow_compact-1_node_results.json")
    declared = [
        item for item in result["resources"]
        if item.get("metadata", {}).get("workflow_id") == "compact-1"
    ]
    assert declared and declared[0]["kind"] == "data"
    full_path = (
        tmp_path / "sessions" / "agent_session_expert_session_compact" / "data"
        / "workflow_compact-1_node_results.json"
    )
    full = _json.loads(full_path.read_text(encoding="utf-8"))
    assert (
        full["node_results"]["corr"]["data"]["structured_result"]["findings"][0]["statement"]
        == "PM2.5 与 CO 小时相关系数 r=0.62"
    )
    assert full["node_results"]["corr"]["metadata"]["thought"] == "t" * 3000


def test_full_results_filename_cannot_escape_session_directory(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "app.utils.path_config.get_sessions_dir",
        lambda: tmp_path / "sessions",
    )

    result = RunAgentWorkflowTool._write_full_results(
        "session-1",
        "/../../outside",
        {"workflow_id": "/../../outside", "status": "succeeded"},
    )

    assert result is not None
    path = (tmp_path / "sessions" / "agent_session_session-1" / "data").resolve()
    written = Path(result["path"]).resolve()
    assert path in written.parents
    assert written.name.startswith("workflow_id-")


@pytest.mark.asyncio
async def test_persist_parent_snapshot_uses_mode_aware_resolver(monkeypatch):
    loaded_modes = []
    saved_modes = []

    class FakeSession:
        session_id = "report_session_x"
        metadata: dict = {}

    async def fake_load(session_id, *, mode=None, include_messages=True):
        loaded_modes.append((session_id, mode, include_messages))
        return FakeSession()

    async def fake_save(session, *, mode=None, update_timestamp=True):
        saved_modes.append(mode)
        return True

    monkeypatch.setattr(session_resolver, "load_session_for_mode", fake_load)
    monkeypatch.setattr(session_resolver, "save_session_metadata_for_mode", fake_save)

    emitted = []
    context = SimpleNamespace(
        session_id="report_session_x",
        runtime_mode="report",
        workflow_event_sink=emitted.append,
    )
    snapshot = {"workflow_id": "wf-1", "status": "running"}

    RunAgentWorkflowTool._persist_parent_snapshot(context, snapshot)
    pending = list(getattr(context, "workflow_persistence_tasks", set()))
    assert pending
    await asyncio.gather(*pending)

    assert loaded_modes == [("report_session_x", "report", False)]
    assert saved_modes == ["report"]
    assert context.workflow_persistence_tasks == set()
    assert emitted and emitted[0]["workflow_id"] == "wf-1"
    assert FakeSession.metadata["workflow_coordinators"]["wf-1"] == snapshot
    assert "workflow_coordinator" not in FakeSession.metadata


@pytest.mark.asyncio
async def test_persist_parent_snapshot_ignores_missing_session(monkeypatch):
    async def fake_load(session_id, *, mode=None, include_messages=True):
        return None

    async def fake_save(session, *, mode=None, update_timestamp=True):
        raise AssertionError("save must not be called when session is missing")

    monkeypatch.setattr(session_resolver, "load_session_for_mode", fake_load)
    monkeypatch.setattr(session_resolver, "save_session_metadata_for_mode", fake_save)

    context = SimpleNamespace(session_id="missing", runtime_mode="report")
    RunAgentWorkflowTool._persist_parent_snapshot(context, {"workflow_id": "wf-x"})
    pending = list(getattr(context, "workflow_persistence_tasks", set()))
    await asyncio.gather(*pending)


@pytest.mark.asyncio
async def test_non_report_mode_allows_expert_nodes(monkeypatch):
    async def fake_execute(self, **kwargs):
        return {
            "status": "success",
            "success": True,
            "result": kwargs["goal"],
            "data": {"result_envelope": {"status": "completed", "summary": kwargs["goal"], "evidence": [], "artifacts": []}},
        }

    monkeypatch.setattr(CallSubAgentTool, "execute", fake_execute)
    context = SimpleNamespace(runtime_mode="expert", session_id="expert_session_x")
    result = await RunAgentWorkflowTool().execute(
        context=context,
        workflow={
            "workflow_id": "assistant-1",
            "nodes": [
                {"task_id": "air", "target_mode": "expert_analysis", "task_contract": {"protocol_version": "workflow.v1", "question": "分析指定数据", "deliverables": ["分析结论"]}, "goal": "综合研判"},
            ],
        },
    )
    assert result["success"] is True, result


@pytest.mark.asyncio
@requires_shared_report_boundary
async def test_report_mode_allows_whitelisted_modes(monkeypatch):
    calls = []

    async def fake_execute(self, **kwargs):
        calls.append(kwargs["target_mode"])
        return {
            "status": "success",
            "success": True,
            "result": kwargs["goal"],
            "data": {"result_envelope": {"status": "completed", "summary": kwargs["goal"], "evidence": [], "artifacts": []}},
        }

    monkeypatch.setattr(CallSubAgentTool, "execute", fake_execute)
    context = SimpleNamespace(runtime_mode="report", session_id="report_session_x")
    result = await RunAgentWorkflowTool().execute(
        context=context,
        workflow={
            "workflow_id": "report-wl",
            "nodes": [
                {"task_id": "air", "target_mode": "query_monitoring_station", "goal": "站点监测取数"},
                {"task_id": "met", "target_mode": "expert_meteorology", "goal": "气象研判",
                 "task_contract": {"protocol_version": "workflow.v1", "question": "静稳形势",
                                   "deliverables": ["静稳指数与输送通道结论"]}},
                {"task_id": "air-expert", "target_mode": "expert_analysis", "goal": "数据研判",
                 "task_contract": {"protocol_version": "workflow.v1", "question": "超标统计",
                                   "deliverables": ["超标频次与时空对比"]}},
            ],
        },
    )
    assert result["success"] is True, result
    assert set(calls) == {"query_monitoring_station", "expert_meteorology", "expert_analysis"}


@pytest.mark.asyncio
@requires_shared_report_boundary
async def test_report_mode_rejects_generic_monitoring_nodes(monkeypatch):
    """报告编排不再使用综合问数兜底：query_monitoring 节点整单拒绝并要求先确认层级。"""
    executed = []

    async def fake_execute(self, **kwargs):
        executed.append(kwargs["target_mode"])
        raise AssertionError("sub agent must not be invoked")

    monkeypatch.setattr(CallSubAgentTool, "execute", fake_execute)
    context = SimpleNamespace(runtime_mode="report", session_id="report_session_x")
    result = await RunAgentWorkflowTool().execute(
        context=context,
        workflow={
            "workflow_id": "report-monitoring",
            "nodes": [
                {"task_id": "air", "target_mode": "query_monitoring", "goal": "监测取数"},
            ],
        },
    )
    assert result["success"] is False
    assert "query_monitoring_station" in result["result"]
    assert "query_monitoring_city" in result["result"]
    assert "向用户确认" in result["result"]
    assert "air" in result["result"]
    assert executed == []


@pytest.mark.asyncio
async def test_report_mode_rejects_generic_query_nodes(monkeypatch):
    """报告编排不再暴露综合问数：query 节点整单拒绝并指路 query_monitoring/query_forecast。"""
    executed = []

    async def fake_execute(self, **kwargs):
        executed.append(kwargs["target_mode"])
        raise AssertionError("sub agent must not be invoked")

    monkeypatch.setattr(CallSubAgentTool, "execute", fake_execute)
    context = SimpleNamespace(runtime_mode="report", session_id="report_session_x")
    result = await RunAgentWorkflowTool().execute(
        context=context,
        workflow={
            "workflow_id": "report-query",
            "nodes": [
                {"task_id": "air", "target_mode": "query", "goal": "取数"},
            ],
        },
    )
    assert result["success"] is False
    assert "query_monitoring" in result["result"]
    assert "query_forecast" in result["result"]
    assert "query" in result["result"]
    assert executed == []


@pytest.mark.asyncio
async def test_report_mode_rejects_non_dag_specialist_nodes(monkeypatch):
    """报告 DAG 不能借节点模式绕过取数/领域专家白名单。"""
    async def fake_execute(self, **kwargs):
        raise AssertionError("sub agent must not be invoked")

    monkeypatch.setattr(CallSubAgentTool, "execute", fake_execute)
    context = SimpleNamespace(runtime_mode="report", session_id="report_session_x")
    result = await RunAgentWorkflowTool().execute(
        context=context,
        workflow={
            "workflow_id": "report-invalid-mode",
            "nodes": [{"task_id": "writer", "target_mode": "report", "goal": "成稿"}],
        },
    )
    assert result["success"] is False
    assert "report" in result["result"]
    assert "不允许作为子 Agent" in result["result"]


@pytest.mark.asyncio
async def test_non_report_mode_rejects_generic_query(monkeypatch):
    """所有父模式均禁止委托综合 query。"""
    calls = []

    async def fake_execute(self, **kwargs):
        calls.append(kwargs["target_mode"])
        return {
            "status": "success",
            "success": True,
            "result": kwargs["goal"],
            "data": {"result_envelope": {"status": "completed", "summary": kwargs["goal"], "evidence": [], "artifacts": []}},
        }

    monkeypatch.setattr(CallSubAgentTool, "execute", fake_execute)
    context = SimpleNamespace(runtime_mode="expert", session_id="expert_session_x")
    result = await RunAgentWorkflowTool().execute(
        context=context,
        workflow={
            "workflow_id": "assistant-wf",
            "nodes": [
                {"task_id": "air", "target_mode": "query", "goal": "取数"},
            ],
        },
    )
    assert result["success"] is False
    assert calls == []


@pytest.mark.asyncio
async def test_run_agent_workflow_query_nodes_get_at_least_eight_iterations(monkeypatch):
    """回归：问数节点预算曾被硬编码为 4，固定工作流跑不完 acquire→normalize→deliver。"""
    calls = []

    class FakeSubAgentTool:
        async def execute(self, **kwargs):
            calls.append(kwargs)
            return {"status": "success", "success": True, "result": "ok", "data": {}}

    monkeypatch.setattr(
        RunAgentWorkflowTool,
        "_build_sub_agent_tool",
        staticmethod(lambda: FakeSubAgentTool()),
    )
    result = await RunAgentWorkflowTool().execute(
        workflow={
            "workflow_id": "query-budget",
            "nodes": [
                {"task_id": "city", "target_mode": "query_monitoring_city", "goal": "城市取数", "max_iterations": 4},
                {"task_id": "met", "target_mode": "query_forecast", "goal": "气象取数"},
            ],
        },
    )

    assert result["success"] is True, result
    by_goal = {call["goal"]: call for call in calls}
    # 编排不再输入节点预算：显式写的 4 被丢弃；未配置的为 None
    assert by_goal["城市取数"]["max_iterations"] is None
    assert by_goal["气象取数"]["max_iterations"] is None


@pytest.mark.asyncio
async def test_expert_node_timeout_floor_overrides_authored_smaller_value(monkeypatch):
    """D6（2026-11-05）：分析子 agent 超时下限 900s——编排写 300s 也抬到下限。"""
    calls = []

    class FakeSubAgentTool:
        async def execute(self, **kwargs):
            calls.append(kwargs)
            return {"status": "success", "success": True, "result": "ok", "data": {}}

    monkeypatch.setattr(
        RunAgentWorkflowTool,
        "_build_sub_agent_tool",
        staticmethod(lambda: FakeSubAgentTool()),
    )
    result = await RunAgentWorkflowTool().execute(
        workflow={
            "workflow_id": "timeout-floor",
            "nodes": [
                {"task_id": "met", "target_mode": "expert_meteorology", "goal": "气象分析",
                 "timeout_seconds": 300,
                 "task_contract": {"protocol_version": "workflow.v1", "question": "静稳形势",
                                   "deliverables": ["静稳指数"]}},
            ],
        },
    )
    assert result["success"] is True, result
    # 超时由 coordinator 按节点定义的 asyncio.timeout 执行，不随 kwargs 下发；
    # 编排输入的 300 被丢弃，节点视图按系统默认表取 900
    assert result["data"]["node_results"]["met"]["timeout_seconds"] == 900


def test_compact_node_view_surfaces_published_charts_and_artifact_paths(tmp_path):
    """D7：紧凑节点视图保留子信封图表声明形状，并以 published_charts 暴露可引用图表资源。"""
    from app.tools.agent_tools.run_agent_workflow import compact_parent_node_result

    chart_png = tmp_path / "fig_demo.png"
    chart_png.write_bytes(b"\x89PNG\r\n")
    node = {
        "status": "success",
        "success": True,
        "result": "分析完成",
        "data": {
            "file_paths": [str(chart_png)],
            "resource_refs": [{
                "handle_type": "session_resource",
                "source_session_id": "child-session",
                "resource_id": "res-chart-1",
                "resource_key": "chart-image",
                "kind": "file",
                "label": "清远10月AQI时序图",
                "locator": {"path": str(chart_png)},
            }],
            "structured_result": {
                "status": "completed", "summary": "s", "findings": [], "evidence": [],
                "uncertainties": [], "data_gaps": [],
                "artifacts": [{"type": "chart", "path": str(chart_png), "description": "时序图"}],
                "deliverables": [{"format": "png", "path": str(chart_png)}],
            },
        },
        "metadata": {},
        "result_envelope": {
            "status": "completed", "summary": "s", "findings": [], "evidence": [],
            "uncertainties": [], "data_gaps": [],
            "artifacts": [{"type": "chart", "path": str(chart_png), "description": "时序图"}],
        },
    }
    view = compact_parent_node_result(
        "charts", node, target_mode="expert_analysis", max_iterations=20, timeout_seconds=900,
    )
    # 子信封图表声明不再塌缩成空对象
    assert view["result_envelope"]["artifacts"][0]["type"] == "chart"
    assert view["result_envelope"]["artifacts"][0]["path"] == str(chart_png)
    assert "published_charts" not in view  # Only the parent publication can add markers.


def test_upstream_summaries_carry_findings_values():
    """下游节点必须能引用上游算出的数值。

    历史事故：数据节点的 findings 在传递时被整段丢弃，只剩 summary 一句概述，
    风险核验节点据此判"只有资源清单、没有指标数值"，交出 verified_facts=0。
    """
    from app.tools.agent_tools.run_agent_workflow import format_upstream_summaries

    dependency_results = {
        "data_inspection": {
            "status": "success",
            "data": {
                "result_envelope": {
                    "status": "completed",
                    "summary": "巡检取数完成",
                    "findings": [
                        {"statement": "任务项 2075 个，完成率 96.29%，超期 77 项"},
                    ],
                    "evidence": [],
                    "uncertainties": [],
                    "data_gaps": [],
                },
            },
        },
    }

    rendered = format_upstream_summaries(dependency_results)

    assert "96.29%" in rendered
    assert "2075" in rendered


def test_upstream_summaries_reads_findings_from_structured_result():
    """submit_result 提交后 findings 归位到 data.structured_result；两种形状都要认。"""
    from app.tools.agent_tools.run_agent_workflow import format_upstream_summaries

    dependency_results = {
        "data_workorder": {
            "status": "success",
            "data": {
                "result_envelope": {"status": "completed", "summary": "工单取数完成"},
                "structured_result": {
                    "findings": [{"statement": "本周故障单 21 单，重复故障率 38.1%"}],
                },
            },
        },
    }

    rendered = format_upstream_summaries(dependency_results)

    assert "38.1%" in rendered


def test_upstream_summaries_are_empty_safe_without_findings():
    """无 findings 时不得凭空造值：上游没给就是空列表。"""
    from app.tools.agent_tools.run_agent_workflow import format_upstream_summaries

    dependency_results = {
        "data_rates": {
            "status": "success",
            "data": {
                "result_envelope": {
                    "status": "completed_with_gaps",
                    "summary": "仅完成表结构确认",
                    "evidence": [],
                    "uncertainties": [],
                    "data_gaps": ["未取得率值明细"],
                },
            },
        },
    }

    rendered = format_upstream_summaries(dependency_results)

    assert "未取得率值明细" in rendered
    assert '"findings": []' in rendered


@pytest.mark.asyncio
async def test_workflow_result_carries_node_digest_in_content(monkeypatch):
    """节点结论摘要必须随 result 正文回传。

    历史代价：观察层截断 data 后父 Agent 只看到"工作流执行完成"一句，
    一次周度风险分析被迫用约 25 次 execute_python 分批挖结果文件。
    """
    from app.tools.agent_tools.run_agent_workflow import _render_node_digest

    # digest 断言与委派父策略无关：隔离项目工作流子模式声明（如广东
    # agent_workflow_modes 的 gd_ops_*），避免真实部署清单让 report 父模式
    # 的项目子模式节点被 delegation_error 拦截（与 39747f01/72fb8e2d 同因）。
    from app.agent.workflow import project_policy

    monkeypatch.setattr(project_policy, "child_modes", lambda: {})

    # 单元层：digest 从 compact 视图提取首个数值 findings
    node_views = {
        "data_inspection": {
            "status": "completed",
            "result_envelope": {
                "status": "completed",
                "summary": "巡检取数完成",
                "findings": [{"statement": "任务项 2075 个，完成率 96.29%"}],
            },
        },
        "data_rates": {
            "status": "completed_with_gaps",
            "result_envelope": {"status": "completed_with_gaps", "summary": "仅完成表结构确认"},
        },
    }
    digest = _render_node_digest(node_views)
    assert "96.29%" in digest
    assert "data_inspection [completed]" in digest
    assert "data_rates [completed_with_gaps]" in digest
    assert "仅完成表结构确认" in digest

    # 集成层：真实执行路径的 result/summary 都带节点结论
    class FakeSubAgentTool:
        async def execute(self, **kwargs):
            return {
                "status": "success",
                "success": True,
                "result": kwargs["goal"],
                "data": {
                    "result_envelope": {
                        "status": "completed",
                        "summary": "取数完成",
                        "findings": [{"statement": "工单总量 380 张"}],
                        "evidence": [],
                        "uncertainties": [],
                        "data_gaps": [],
                    },
                },
            }

    monkeypatch.setattr(
        RunAgentWorkflowTool,
        "_build_sub_agent_tool",
        staticmethod(lambda: FakeSubAgentTool()),
    )
    result = await RunAgentWorkflowTool().execute(
        workflow={
            "workflow_id": "digest-1",
            "nodes": [
                {"task_id": "wo", "target_mode": "gd_ops_data_workorder", "goal": "工单取数"},
            ],
        },
    )
    assert result["success"] is True
    assert "380" in result["result"]
    assert "各节点结论摘要" in result["result"]
    assert "380" in result["summary"]


def _project_report_policy_backend():
    """声明 report 父策略的最小项目 manifest（仿 project_policy_test 的配置）。"""
    from app.project_config.models import BackendManifest

    return BackendManifest.model_validate({
        "agent_mode_tools": {
            "report": ["run_agent_workflow"],
            "noise_query_monitoring": ["read_file"],
            "noise_expert_analysis": ["read_file"],
        },
        "mode_prompt_files": {
            "noise_query_monitoring": "projects/sample/nqm.md",
            "noise_expert_analysis": "projects/sample/nea.md",
        },
        "agent_workflow_modes": {
            "noise_query_monitoring": {
                "positioning": "监测问数", "scope": "取数与核算", "boundary": "不研判",
                "outputs": "数据文件与缺口说明", "max_iterations": 6, "timeout_seconds": 120,
            },
            "noise_expert_analysis": {
                "positioning": "研判", "scope": "成因研判", "boundary": "不成稿",
                "outputs": "结论与证据", "max_iterations": 8, "timeout_seconds": 240,
            },
        },
        "agent_workflow_parents": {
            "report": {"child_modes": ["noise_query_monitoring", "noise_expert_analysis"]},
        },
    })


def _patch_project_backend(monkeypatch):
    from app.agent.workflow import project_policy

    backend = _project_report_policy_backend()
    monkeypatch.setattr(project_policy, "active_backend", lambda: backend)


@pytest.mark.asyncio
async def test_report_mode_allows_project_child_modes_with_parent_policy(monkeypatch):
    """项目声明 agent_workflow_parents.report 时，报告 DAG 接受项目子模式节点。

    共享大气清单（REPORT_NODE_ALLOWED_MODES）不再叠加：子模式边界由
    delegation_error 按项目 child_modes 强制。
    """
    calls = []

    async def fake_execute(self, **kwargs):
        calls.append(kwargs["target_mode"])
        return {
            "status": "success",
            "success": True,
            "result": kwargs["goal"],
            "data": {"result_envelope": {"status": "completed", "summary": kwargs["goal"], "evidence": [], "artifacts": []}},
        }

    _patch_project_backend(monkeypatch)
    monkeypatch.setattr(CallSubAgentTool, "execute", fake_execute)
    context = SimpleNamespace(runtime_mode="report", session_id="report_session_project")
    result = await RunAgentWorkflowTool().execute(
        context=context,
        workflow={
            "workflow_id": "report-project",
            "nodes": [
                {"task_id": "monitoring", "target_mode": "noise_query_monitoring", "goal": "全省日值统计取数"},
                {"task_id": "judgment", "target_mode": "noise_expert_analysis", "goal": "超标成因研判",
                 "dependencies": ["monitoring"]},
            ],
        },
    )
    assert result["success"] is True, result
    assert set(calls) == {"noise_query_monitoring", "noise_expert_analysis"}


@pytest.mark.asyncio
async def test_report_policy_rejects_shared_air_and_primary_modes(monkeypatch):
    """项目 report 父策略下：共享大气子模式与综合主模式仍被 delegation_error 拒绝。"""
    async def fake_execute(self, **kwargs):
        raise AssertionError("sub agent must not be invoked")

    _patch_project_backend(monkeypatch)
    monkeypatch.setattr(CallSubAgentTool, "execute", fake_execute)
    context = SimpleNamespace(runtime_mode="report", session_id="report_session_project")

    air_result = await RunAgentWorkflowTool().execute(
        context=context,
        workflow={
            "workflow_id": "report-air",
            "nodes": [{"task_id": "met", "target_mode": "expert_meteorology", "goal": "气象研判"}],
        },
    )
    assert air_result["success"] is False
    assert "noise_query_monitoring" in air_result["result"]
    assert "noise_expert_analysis" in air_result["result"]

    query_result = await RunAgentWorkflowTool().execute(
        context=context,
        workflow={
            "workflow_id": "report-query",
            "nodes": [{"task_id": "air", "target_mode": "query", "goal": "取数"}],
        },
    )
    assert query_result["success"] is False
    assert "不允许作为子 Agent" in query_result["result"]


@pytest.mark.asyncio
async def test_full_results_persist_parent_and_node_run_lineage(monkeypatch, tmp_path):
    import json as _json
    from app.services import model_trajectory as trajectory

    monkeypatch.setattr(
        "app.utils.path_config.get_sessions_dir",
        lambda: tmp_path / "sessions",
    )

    class FakeSubAgentTool:
        async def execute(self, **kwargs):
            assert kwargs["task_id"] == "wf-lineage:node-a"
            return {
                "status": "success", "success": True, "result": "done",
                "data": {"result_envelope": {"status": "completed", "summary": "done"}},
                "metadata": {
                    "session_id": "child-session",
                    "child_run_refs": [{"session_id": "child-session", "run_id": "child-run-1"}],
                },
            }

    monkeypatch.setattr(
        RunAgentWorkflowTool, "_build_sub_agent_tool", staticmethod(lambda: FakeSubAgentTool()),
    )
    context = SimpleNamespace(runtime_mode="expert", session_id="parent-lineage")
    with trajectory.trajectory_scope("parent-lineage", run_id="parent-run"):
        with trajectory.trajectory_tool_scope("wf-call"):
            result = await RunAgentWorkflowTool().execute(
                context=context,
                workflow={"workflow_id": "wf-lineage", "nodes": [{
                    "task_id": "node-a", "target_mode": "expert_analysis", "goal": "分析",
                }]},
            )
    assert result["success"] is True, result
    full = _json.loads((
        tmp_path / "sessions" / "agent_session_parent-lineage" / "data"
        / "workflow_wf-lineage_node_results.json"
    ).read_text(encoding="utf-8"))
    assert full["parent_run"] == {
        "session_id": "parent-lineage", "root_session_id": "parent-lineage",
        "run_id": "parent-run", "root_run_id": "parent-run", "tool_call_id": "wf-call",
        "tool": "run_agent_workflow",
    }
    assert full["node_sessions"] == {"node-a": "child-session"}
    assert full["node_runs"] == {"node-a": [
        {"session_id": "child-session", "run_id": "child-run-1", "attempt": 1},
    ]}
    assert full["node_statuses"] == {"node-a": "succeeded"}
