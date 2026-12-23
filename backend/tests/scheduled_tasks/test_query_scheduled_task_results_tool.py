"""query_scheduled_task_results：metrics 可取、紧凑模式、跨任务扫描收敛。"""

from datetime import datetime
from types import SimpleNamespace

import pytest

from app.scheduled_tasks.models.result import TaskResult
from app.tools.scheduled_tasks import query_scheduled_task_results as module


def _record(index: int, **overrides) -> TaskResult:
    payload = dict(
        execution_id=f"exec-{index}",
        task_id="audit",
        task_name="例行工单审核",
        status="success",
        started_at=datetime(2026, 12, 14, 10, 0, 0),
        completed_at=datetime(2026, 12, 14, 10, index, 0),
        conclusion="很长的结论正文。" * 40,
        findings=["发现一", "发现二"],
        document_paths=["/data/report.docx"],
        extra={"case": {"conclusion": "x"}},
        metrics={"ops_audit_run_rules": {"report_issue_count": 26 - index}},
    )
    payload.update(overrides)
    return TaskResult(**payload)


@pytest.fixture
def service(monkeypatch):
    records = [_record(index) for index in range(30)]
    calls = []

    def list_task_results(**kwargs):
        calls.append(kwargs)
        rows = records if kwargs.get("task_id") in (None, "audit") else []
        start = (kwargs["page"] - 1) * kwargs["page_size"]
        return rows[start:start + kwargs["page_size"]], len(rows)

    fake = SimpleNamespace(list_task_results=list_task_results)
    monkeypatch.setattr(module, "get_scheduled_task_service", lambda: fake)
    return fake, calls


@pytest.mark.asyncio
async def test_default_rows_carry_metrics_and_drop_extra(service):
    result = await module.query_scheduled_task_results_tool.execute(
        task_id="audit", page_size=2
    )
    assert result["success"]
    rows = result["data"]["results"]
    assert len(rows) == 2
    assert rows[0]["metrics"] == {"ops_audit_run_rules": {"report_issue_count": 26}}
    assert rows[0]["conclusion"]
    assert "extra" not in rows[0]
    assert "metrics" in result["summary"]


@pytest.mark.asyncio
async def test_compact_rows_only_carry_aggregatable_fields(service):
    result = await module.query_scheduled_task_results_tool.execute(
        task_id="audit", compact=True, page_size=3
    )
    rows = result["data"]["results"]
    assert len(rows) == 3
    assert set(rows[0]) == set(module.COMPACT_FIELDS)
    assert "conclusion" not in rows[0] and "document_paths" not in rows[0]
    assert [row["metrics"]["ops_audit_run_rules"]["report_issue_count"] for row in rows] == [26, 25, 24]
    assert "紧凑模式" in result["summary"]


@pytest.mark.asyncio
async def test_compact_without_metrics_tells_model_to_drop_compact(service):
    fake, _ = service
    fake.list_task_results = lambda **kwargs: (
        [_record(0, metrics={})], 1
    )
    result = await module.query_scheduled_task_results_tool.execute(task_id="audit", compact=True)
    assert "均无结构化指标" in result["summary"]


@pytest.mark.asyncio
async def test_unscoped_query_caps_page_size_and_explains(service):
    _, calls = service
    result = await module.query_scheduled_task_results_tool.execute(page_size=100)
    assert calls[-1]["page_size"] == module.UNSCOPED_PAGE_SIZE_CAP
    assert result["data"]["count"] == module.UNSCOPED_PAGE_SIZE_CAP
    assert result["data"]["total"] == 30
    assert "跨任务查询" in result["summary"]
    assert "compact=true" in result["summary"]


@pytest.mark.asyncio
async def test_scoped_query_keeps_requested_page_size(service):
    _, calls = service
    result = await module.query_scheduled_task_results_tool.execute(task_id="audit", page_size=30)
    assert calls[-1]["page_size"] == 30
    assert result["data"]["count"] == 30


@pytest.mark.asyncio
async def test_unscoped_compact_query_keeps_requested_page_size(service):
    _, calls = service
    result = await module.query_scheduled_task_results_tool.execute(compact=True, page_size=30)
    assert calls[-1]["page_size"] == 30
    assert result["data"]["count"] == 30


@pytest.mark.asyncio
async def test_service_unavailable_returns_structured_failure(monkeypatch):
    def _raise():
        raise RuntimeError("not initialized")

    monkeypatch.setattr(module, "get_scheduled_task_service", _raise)
    result = await module.query_scheduled_task_results_tool.execute(task_id="audit")
    assert result["status"] == "failed"
    assert result["data"] == {"results": [], "count": 0}
