"""任务内对话续跑完成后的失败执行记录升级（单向、可追溯）。"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from app.scheduled_tasks.continuation_result import (
    CONCLUSION_FIRST_LINE_MAX_CHARS,
    upgrade_failed_execution_from_continuation,
)
from app.scheduled_tasks.models.result import TaskResult


class FakeResultStorage:
    def __init__(self, result: Optional[TaskResult]):
        self.result = result
        self.upserts: list[TaskResult] = []

    def get(self, execution_id: str) -> Optional[TaskResult]:
        if self.result is None or self.result.execution_id != execution_id:
            return None
        return self.result

    def upsert(self, result: TaskResult) -> TaskResult:
        self.upserts.append(result)
        self.result = result
        return result


def _failed_result(**overrides) -> TaskResult:
    fields = dict(
        execution_id="exec_gd_routine_visual_audit_20261228_060000_5621bad5",
        task_id="gd_routine_visual_audit",
        task_name="广东常规站图片视觉审核",
        session_id="scheduled_task_gd_routine_visual_audit_20261228_060000_seed",
        status="failed",
        started_at=datetime(2026, 12, 28, 6, 0, 0),
        completed_at=datetime(2026, 12, 28, 6, 22, 35),
        conclusion=None,
        conclusion_source="none",
        metrics={"ops_audit_run_rules": {"report_ready": True, "order_count": 454}},
        extra={"case": {"keep": True}},
        trigger_type="scheduled",
    )
    fields.update(overrides)
    return TaskResult(**fields)


def test_failed_record_is_upgraded_with_traceable_extra():
    storage = FakeResultStorage(_failed_result())
    upgraded = upgrade_failed_execution_from_continuation(
        execution_id="exec_gd_routine_visual_audit_20261228_060000_5621bad5",
        task_id="gd_routine_visual_audit",
        answer="本周常规站视觉审核完成：共审核 454 单，识别问题 4 条，待人工复核 9 项。",
        session_id="scheduled_task_gd_routine_visual_audit_20261228_060000_seed",
        completed_at=datetime(2026, 12, 28, 10, 32, 0),
        storage=storage,
    )
    assert upgraded is True
    assert len(storage.upserts) == 1
    row = storage.upserts[0]
    assert row.status == "success"
    assert row.conclusion == "本周常规站视觉审核完成：共审核 454 单，识别问题 4 条，待人工复核 9 项。"
    assert row.conclusion_source == "continuation"
    assert row.completed_at == datetime(2026, 12, 28, 10, 32, 0)
    # 指标与既有扩展字段原样保留
    assert row.metrics == {"ops_audit_run_rules": {"report_ready": True, "order_count": 454}}
    assert row.extra["case"] == {"keep": True}
    marker = row.extra["continuation_completed"]
    assert marker["previous_status"] == "failed"
    assert marker["previous_completed_at"] == "2026-12-28T06:22:35"
    assert marker["completed_at"] == "2026-12-28T10:32:00"
    assert marker["session_id"].startswith("scheduled_task_gd_routine_visual_audit")


def test_success_record_is_never_rewritten():
    storage = FakeResultStorage(_failed_result(status="success", conclusion="已完成"))
    upgraded = upgrade_failed_execution_from_continuation(
        execution_id="exec_gd_routine_visual_audit_20261228_060000_5621bad5",
        task_id="gd_routine_visual_audit",
        answer="随便聊一句",
        storage=storage,
    )
    assert upgraded is False
    assert storage.upserts == []


def test_task_mismatch_is_rejected():
    storage = FakeResultStorage(_failed_result())
    upgraded = upgrade_failed_execution_from_continuation(
        execution_id="exec_gd_routine_visual_audit_20261228_060000_5621bad5",
        task_id="gd_sup_visual_audit",
        answer="完成",
        storage=storage,
    )
    assert upgraded is False
    assert storage.upserts == []


def test_missing_record_is_ignored():
    storage = FakeResultStorage(None)
    upgraded = upgrade_failed_execution_from_continuation(
        execution_id="exec_missing", task_id="gd_routine_visual_audit",
        answer="完成", storage=storage,
    )
    assert upgraded is False
    assert storage.upserts == []


def test_long_answer_conclusion_keeps_first_line_truncated():
    answer = "首行结论。" + "x" * 300 + "\n第二行不该出现在结论里"
    storage = FakeResultStorage(_failed_result())
    upgrade_failed_execution_from_continuation(
        execution_id="exec_gd_routine_visual_audit_20261228_060000_5621bad5",
        task_id="gd_routine_visual_audit",
        answer=answer,
        storage=storage,
    )
    row = storage.upserts[0]
    assert len(row.conclusion) == CONCLUSION_FIRST_LINE_MAX_CHARS
    assert row.conclusion.startswith("首行结论。")
    assert "第二行" not in row.conclusion


def test_empty_answer_keeps_existing_conclusion():
    storage = FakeResultStorage(_failed_result(conclusion="既有结论", conclusion_source="agent_response"))
    upgrade_failed_execution_from_continuation(
        execution_id="exec_gd_routine_visual_audit_20261228_060000_5621bad5",
        task_id="gd_routine_visual_audit",
        answer="",
        storage=storage,
    )
    row = storage.upserts[0]
    assert row.conclusion == "既有结论"
    assert row.status == "success"


def test_unknown_status_is_not_touched():
    storage = FakeResultStorage(_failed_result(status="running"))
    upgraded = upgrade_failed_execution_from_continuation(
        execution_id="exec_gd_routine_visual_audit_20261228_060000_5621bad5",
        task_id="gd_routine_visual_audit",
        answer="完成",
        storage=storage,
    )
    assert upgraded is False
    assert storage.upserts == []
