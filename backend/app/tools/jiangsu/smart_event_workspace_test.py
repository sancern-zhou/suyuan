import pytest

from app.services.jiangsu_smart_event import JiangsuSmartEventService
from app.tools.jiangsu.smart_event_workspace import JiangsuSmartEventWorkspaceTool


@pytest.mark.asyncio
async def test_workspace_tool_returns_structured_detail_command(monkeypatch):
    async def get_event(self, event_id):
        return {"event_id": event_id}

    monkeypatch.setattr(JiangsuSmartEventService, "get_event", get_event)
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command="open_event_detail",
        event_id="alarm:12",
        focus="alarm",
    )
    assert result["success"] is True
    assert result["data"]["ui_command"] == {
        "type": "open_event_detail",
        "event_id": "alarm:12",
        "focus": "alarm",
    }


@pytest.mark.asyncio
async def test_workspace_tool_rejects_missing_detail_id():
    result = await JiangsuSmartEventWorkspaceTool().execute(command="open_event_detail")
    assert result["success"] is False


@pytest.mark.asyncio
async def test_workspace_tool_requires_event_for_evidence_and_history():
    tool = JiangsuSmartEventWorkspaceTool()
    for command in ("focus_evidence", "show_operation_history"):
        result = await tool.execute(command=command)
        assert result["success"] is False


@pytest.mark.asyncio
async def test_workspace_tool_resolves_user_filters_and_returns_event_ids(monkeypatch):
    captured = {}

    async def fake_list_events(self, *, start_time, end_time, status=None, keyword=None,
                               event_type=None, level=None, limit=20, page=1,
                               summary=True, refresh=False):
        captured.update(
            start_time=start_time, end_time=end_time, status=status, keyword=keyword,
            event_type=event_type, level=level,
        )
        return {
            "events": [{
                "event_id": "alarm:1", "event_name": "常柴站断数", "site_name": "常柴站",
                "event_status": "待研判", "ai_event_type": "数据断数", "ai_suggested_level": "重要",
            }],
            "total": 1,
        }

    monkeypatch.setattr(JiangsuSmartEventService, "list_events", fake_list_events)
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command="filter_event_list",
        filters={"station": "常柴站", "ai_event_type": "数据断数", "severity": "重要", "event_status": "待研判"},
    )
    assert result["success"] is True
    # 用户习惯字段（站点/类型/等级/状态）被归一化进查询契约，Agent 无需提供 event_id
    assert captured["keyword"] == "常柴站"
    assert captured["event_type"] == "数据断数"
    assert captured["level"] == "重要"
    assert captured["status"] == "待研判"
    # 工具把查询结果（含 event_id）回传给 Agent，供后续精确命令使用
    assert result["data"]["events"][0]["event_id"] == "alarm:1"
    assert result["data"]["ui_command"]["filters"]["keyword"] == "常柴站"
    assert result["data"]["ui_command"]["filters"]["level"] == "重要"


def test_workspace_tool_schema_requires_canonical_ai_event_types():
    schema = JiangsuSmartEventWorkspaceTool().function_schema
    filters = schema["parameters"]["properties"]["filters"]
    event_type = filters["properties"]["event_type"]
    assert "疑似外界环境影响" in event_type["enum"]
    assert "外界环境影响" not in event_type["enum"]
    assert "原始线索" in filters["description"]
    assert filters["properties"]["event_types"]["items"]["enum"] == event_type["enum"]
    assert "一次传入这三个值" in filters["description"]


@pytest.mark.asyncio
async def test_workspace_tool_queries_all_selected_ai_event_types(monkeypatch):
    queried = []

    async def fake_list_events(self, **kwargs):
        event_type = kwargs["event_type"]
        queried.append(event_type)
        return {
            "events": [{
                "event_id": f"event:{len(queried)}",
                "ai_event_type": event_type,
                "latest_occurrence_time": f"2026-09-14T0{len(queried)}:00:00+08:00",
            }],
            "total": 1,
        }

    monkeypatch.setattr(JiangsuSmartEventService, "list_events", fake_list_events)
    result = await JiangsuSmartEventWorkspaceTool().execute(
        command="filter_event_list",
        filters={"event_types": [
            "疑似雾炮喷淋",
            "疑似人员进入采样区干扰操作",
            "疑似外界环境影响",
        ]},
    )

    assert set(queried) == {
        "疑似雾炮喷淋",
        "疑似人员进入采样区干扰操作",
        "疑似外界环境影响",
    }
    assert result["data"]["total"] == 3
    assert len(result["data"]["events"]) == 3


@pytest.mark.asyncio
async def test_workspace_tool_open_task_resolves_event_tasks(monkeypatch):
    monkeypatch.setattr(
        JiangsuSmartEventService,
        "list_tasks",
        lambda self, *, event_id, limit: [{
            "task_id": "task:1",
            "scheduled_task_id": "jiangsu_smart_event_ai_judgment",
            "event_id": event_id,
        }],
    )
    result = await JiangsuSmartEventWorkspaceTool().execute(command="open_task", event_id="alarm:9")
    assert result["success"] is True
    assert result["data"]["ui_command"]["task_id"] == "task:1"
    assert result["data"]["ui_command"]["event_id"] == "alarm:9"
    assert result["data"]["tasks"][0]["scheduled_task_id"] == "jiangsu_smart_event_ai_judgment"


@pytest.mark.asyncio
async def test_workspace_tool_open_task_without_any_id_fails():
    result = await JiangsuSmartEventWorkspaceTool().execute(command="open_task")
    assert result["success"] is False


@pytest.mark.asyncio
async def test_workbench_command_binds_current_view_only():
    from types import SimpleNamespace

    tool = JiangsuSmartEventWorkspaceTool()
    view = dict(instance="a"*32, revision=4, version="r:1", following=True, nodes=["N | 1 | 故障"])
    context = SimpleNamespace(runtime_metadata={"work_item": {"view": view, "subject_id": "E"}})
    result = await tool.execute("workbench_view", context=context, nodes=["N"], event_id="other")
    from app.agent.tool_adapter import _standardize_tool_result
    command = _standardize_tool_result("jiangsu_smart_event_workspace", result, 0)["ui_command"]
    assert command["subject"] == "E" and command["revision"] == 4
    for options in (dict(nodes=["other"]), dict(window=[2, 1]), dict(note="x"*501), {}):
        assert not (await tool.execute("workbench_view", context=context, **options))["success"]
    view["following"] = False
    assert not (await tool.execute("workbench_view", context=context, nodes=["N"]))["success"]


@pytest.mark.asyncio
async def test_query_commands_never_emit_workbench_view(monkeypatch):
    """P0-05：事件查询只返回数据与自身命令，不自动切换协作视图。"""
    async def fake_list_events(self, **kwargs):
        return {"events": [], "total": 0}

    monkeypatch.setattr(JiangsuSmartEventService, "list_events", fake_list_events)
    tool = JiangsuSmartEventWorkspaceTool()
    for command in ("show_event_list", "filter_event_list"):
        result = await tool.execute(command=command, filters={"keyword": "常柴"})
        assert result["success"] is True
        emitted = result["data"]["ui_command"]
        assert emitted["type"] == command
        assert emitted["type"] != "workbench_view"
        assert "nodes" not in emitted and "window" not in emitted and "note" not in emitted
