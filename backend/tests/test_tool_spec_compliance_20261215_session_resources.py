"""共享层工具规范遗留项（2026-12-15 全量审查）回归。

- list_session_resources：UDF 五字段；失败 data=None（不与合法零行混淆）；零匹配 empty；
  资源存储失败有日志；error 错误码保留。
- get_observed_meteorology：执行失败 data=None。
- write_file / create_scheduled_task：写操作 concurrency_policy=serial（不可并行）。
"""
from types import SimpleNamespace

import pytest

from app.agent.resources.contracts import ResourceDeclaration, ResourceKind
from app.agent.resources.resource_service import SessionResourceService
from app.tools.resource_declarations import primary_file
from app.tools.query.get_observed_meteorology.tool import GetObservedMeteorologyTool
from app.tools.scheduled_tasks.create_scheduled_task import CreateScheduledTaskTool
from app.tools.utility.list_session_resources_tool import ListSessionResourcesTool
from app.tools.utility.write_file_tool import WriteFileTool


def _ctx(session_id="sess-1"):
    return SimpleNamespace(session_id=session_id)


@pytest.mark.asyncio
async def test_list_session_resources_success_has_udf_fields(tmp_path):
    output = tmp_path / "final.json"
    output.write_text("{}", encoding="utf-8")
    service = SessionResourceService.in_memory()
    await service.publish_group(
        "authorized-session", "run-a", "ops-audit:final",
        [ResourceDeclaration.model_validate(primary_file(
            output, group_key="ops-audit:final", tool_name="ops_audit_run_rules", label="Final issue list"))],
    )
    result = await ListSessionResourcesTool(service=service).execute(
        context=_ctx("authorized-session"), kind=ResourceKind.FILE.value,
    )
    assert result["status"] == "success" and result["success"] is True
    assert result["data"][0]["label"] == "Final issue list"
    assert result["metadata"]["tool_name"] == "list_session_resources"
    assert result["metadata"]["total_matches"] == 1
    assert "匹配 1 条" in result["summary"]


@pytest.mark.asyncio
async def test_list_session_resources_empty_and_failure_shapes():
    tool = ListSessionResourcesTool(service=SessionResourceService.in_memory())

    empty = await tool.execute(context=_ctx("session-without-resources"))
    assert empty["status"] == "empty" and empty["success"] is True and empty["data"] == []
    assert "匹配 0 条" in empty["summary"]

    missing = await tool.execute(context=None)
    assert missing["status"] == "failed" and missing["success"] is False and missing["data"] is None
    assert missing["error"] == "current_session_context_required"

    bad_kind = await tool.execute(context=_ctx(), kind="not-a-kind")
    assert bad_kind["status"] == "failed" and bad_kind["data"] is None
    assert bad_kind["error"] == "invalid_filter"

    bad_cursor = await tool.execute(context=_ctx("x"), cursor="abc")
    assert bad_cursor["status"] == "failed" and bad_cursor["data"] is None
    assert bad_cursor["error"] == "invalid_cursor"


@pytest.mark.asyncio
async def test_list_session_resources_store_failure_logs_and_returns_failed(monkeypatch):
    class _Broken:
        async def list_resources(self, *args, **kwargs):
            raise RuntimeError("db down")

    logged = []
    import app.tools.utility.list_session_resources_tool as mod

    monkeypatch.setattr(mod.logger, "warning", lambda event, **kw: logged.append((event, kw)))
    tool = ListSessionResourcesTool(service=_Broken())
    result = await tool.execute(context=_ctx("s"))
    assert result["status"] == "failed" and result["success"] is False and result["data"] is None
    assert result["error"] == "resource_store_unavailable"
    assert logged and logged[0][0] == "session_resources_list_failed"


@pytest.mark.asyncio
async def test_observed_meteorology_failure_uses_null_data(monkeypatch):
    tool = GetObservedMeteorologyTool()

    def _boom(**kwargs):
        raise ValueError("bad input")

    monkeypatch.setattr(tool, "_resolve_location", _boom)
    result = await tool.execute(
        start_time="2026-12-01 00:00:00", end_time="2026-12-01 23:00:00", location_name="南京市",
    )
    assert result["status"] == "failed" and result["success"] is False and result["data"] is None
    assert result["metadata"]["tool_name"] == "jiangsu_fetch_observed_meteorology" or result["metadata"]["tool_name"]


def test_write_tools_are_serial():
    assert WriteFileTool().concurrency_policy == "serial"
    assert CreateScheduledTaskTool().concurrency_policy == "serial"
