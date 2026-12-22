import asyncio
import json

import pytest

from app.project_config.extensions import load_extension
from app.scheduled_tasks.models.task import ScheduledTask, BusinessMemoryMode
from app.scheduled_tasks.business_memory.storage import BusinessMemoryStorage
from app.scheduled_tasks.business_memory.consolidation import consolidate_task
from app.scheduled_tasks.business_memory.reading import read_business_memory
from app.services.ops_audit import feedback_ledger as ledger
from app.utils.path_config import PROJECT_ROOT

extension = load_extension("guangdong", "business_case_sources")
routine, sup = sorted(extension.TASKS)


def task_for(key):
    seed = PROJECT_ROOT / "projects" / "guangdong" / "scheduled_tasks" / f"{key}.json"
    task = ScheduledTask.model_validate_json(seed.read_text(encoding="utf-8"))
    assert not task.history_learning.enabled
    assert task.business_memory.source == extension.AuditFeedbackSource.key
    assert task.business_memory.mode == BusinessMemoryMode.OFF
    return task


@pytest.fixture
def path(tmp_path, monkeypatch):
    target = tmp_path / "feedback.jsonl"
    monkeypatch.setattr(ledger, "default_ledger_path", lambda: target)
    return target


def vote(day, code, task=routine, **changes):
    ref = f"{task}/exec{day}"
    return dict({"channel": "panel", "outcome": "confirmed", "item_id": "i",
                 "order_code": code, "rule_id": "RF_TEST", "execution_ref": ref,
                 "source_ref": f"scheduled_tasks/executions/{ref}/ops_audit/result.json",
                 "reason": "PRIVATE_TEXT", "snapshot_ref": "hash"}, **changes)


def write(path, rows):
    with path.open("w", encoding="utf-8") as stream:
        for day, row in rows:
            data = ledger.normalize_record(row, recorded_at=f"2026-12-{day:02d}T09:00:00")
            stream.write(json.dumps(data) + "\n")


def test_scope_and_repeated_feedback(path):
    source = extension.AuditFeedbackSource()
    write(path, [(1, vote(1, "A")), (9, vote(9, "A", outcome="rejected")),
                 (1, vote(1, "A", sup)), (8, vote(8, "B", explicit=False)),
                 (8, vote(8, "C", channel="db_recheck")), (8, vote(8, "D", outcome="tacit_confirmed")),
                 (8, vote(8, "E", source_ref=vote(8, "E", sup)["source_ref"])),
                 (8, vote(8, "F", channel="checklist", outcome="missed", rule_id=None))])
    weekly = source.list_cases(task_for(routine)).cases
    assert len(weekly) == 2
    assert weekly[0].metrics["规则反馈"] == {"RF_TEST": {"明确排除": 1}}
    assert weekly[1].metrics["规则反馈"] == {"UNMAPPED": {"清单补充": 1}}
    other, = source.list_cases(task_for(sup)).cases
    assert other.metrics["规则反馈"] == {"RF_TEST": {"明确纳入": 1}}
    bad = task_for(sup)
    bad.owner_user_id = "other"
    assert not source.list_cases(bad).is_ok


def test_shadow_approval_and_source_change(path, tmp_path):
    source = extension.AuditFeedbackSource()
    task = task_for(routine)
    task.business_memory.mode = BusinessMemoryMode.SHADOW
    storage = BusinessMemoryStorage(task, base_dir=tmp_path / "memory", namespace="guangdong")
    rows = [(i, vote(i, f"PRIVATE_ORDER{i}")) for i in (1, 8, 15)]
    write(path, rows)
    ids = [item.case_id for item in source.list_cases(task).cases]

    async def model(prompt):
        assert "PRIVATE_" not in prompt and "独立周期" in prompt
        return json.dumps({"experiences": [dict(type="check_hint", check_hint="复核填报完整性",
            applies_to={"规则": "RF_TEST"}, support_case_ids=ids, counter_case_ids=[],
            different_outcome_case_ids=[], explanation="", limitations="仅供核查")]})

    result = asyncio.run(consolidate_task(task, storage=storage, source=source, model_call=model))
    assert result.entries == 1, result
    storage.approve(1, approver="test")
    def read():
        return read_business_memory(task, storage=storage, source=source).section
    assert not read()
    task.business_memory.mode = BusinessMemoryMode.ACTIVE
    assert "复核填报完整性" in read()
    write(path, rows + [(16, vote(16, "PRIVATE_ORDER1", outcome="rejected"))])
    assert not read()
    path.write_text("{", encoding="utf-8")
    assert not source.list_cases(task).is_ok and not read()


def test_project_source_registration(monkeypatch):
    from app.scheduled_tasks.business_memory import registry
    from config.settings import settings
    monkeypatch.setattr(settings, "project_id", "guangdong")
    monkeypatch.setattr(registry, "_project_loaded", False)
    monkeypatch.setattr(registry, "_sources", {})
    for key in (routine, sup):
        task = task_for(key)
        assert isinstance(registry.resolve_task_source(task), extension.AuditFeedbackSource)
        task.task_id = "gd_ops_audit_monthly_retrospective"
        assert registry.resolve_task_source(task) is None
