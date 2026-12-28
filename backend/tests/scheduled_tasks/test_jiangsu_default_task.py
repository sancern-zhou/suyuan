from app.scheduled_tasks.jiangsu_default_tasks import (
    build_jiangsu_data_audit_review_task,
    build_jiangsu_fault_work_order_review_task,
    build_jiangsu_smart_event_task,
    build_jiangsu_station_fault_task,
    build_jiangsu_track_monthly_task,
    ensure_project_default_tasks,
)


class FakeService:
    def __init__(self):
        self.tasks = {}

    def get_task(self, task_id):
        return self.tasks.get(task_id)

    def create_task(self, task):
        self.tasks[task.task_id] = task
        return task

    def update_task(self, task):
        self.tasks[task.task_id] = task
        return task

    def delete_task(self, task_id):
        return self.tasks.pop(task_id, None) is not None


class BrokenProjectDefaultService(FakeService):
    def __init__(self):
        super().__init__()
        self.broken = True

    def get_task(self, task_id):
        if self.broken:
            from pydantic import ValidationError

            raise ValidationError.from_exception_data(
                "ScheduledTask",
                [{
                    "type": "missing",
                    "loc": ("prompt",),
                    "input": {"task_id": task_id, "created_by": "project-default"},
                }],
            )
        return super().get_task(task_id)

    def update_task(self, task):
        self.broken = False
        return super().update_task(task)


def test_default_task_targets_fault_agent_and_skill():
    task = build_jiangsu_station_fault_task()

    assert task.event_type == "jiangsu.station_fault.detected"
    assert task.execution_mode == "station_fault_diagnosis"
    assert task.skill_id == "station-alarm-diagnosis"
    assert "submit_task_review" in task.prompt
    assert task.workspace_entry.enabled is True


def test_smart_event_default_task_uses_unified_judgment_skill():
    task = build_jiangsu_smart_event_task()

    assert task.task_id == "jiangsu_smart_event_ai_judgment"
    assert task.event_type == "jiangsu.smart_event.alarm"
    assert task.skill_id == "smart-event-judgment"
    assert "最终事件类型" in task.prompt
    assert "jiangsu_submit_smart_event_judgment" in task.prompt
    assert task.execution_mode == "smart_event_external"
    assert "不得自动关闭告警、派单" in task.prompt
    assert task.workspace_entry.enabled is True


def test_smart_event_default_task_skips_mode_long_term_memory():
    """研判任务不加载、不维护模式长期记忆；其他任务保持默认，更新接口可改这一项。"""
    from app.api.scheduled_task_routes import UpdateTaskRequest
    from app.scheduled_tasks.models import ScheduledTask

    assert build_jiangsu_smart_event_task().long_term_memory is False
    assert build_jiangsu_station_fault_task().long_term_memory is True
    assert ScheduledTask.model_fields["long_term_memory"].default is True
    assert UpdateTaskRequest.model_validate({"long_term_memory": False}).model_dump(exclude_unset=True) == {
        "long_term_memory": False,
    }
    # 旧任务定义没有这一项时按原行为加载。
    stored = build_jiangsu_smart_event_task().model_dump(mode="json")
    stored.pop("long_term_memory")
    assert ScheduledTask(**stored).long_term_memory is True


def test_work_order_review_default_task_uses_custom_mode_and_compact_submit_tool():
    task = build_jiangsu_fault_work_order_review_task()

    assert task.task_id == "jiangsu_fault_work_order_review"
    assert task.event_type == "jiangsu.fault_work_order.review_requested"
    assert task.execution_mode == "custom"
    assert set(task.tool_names) == {
        "read_file", "jiangsu_fetch_station_data", "execute_python", "jiangsu_submit_fault_work_order_review",
    }
    assert task.skill_id == "fault-work-order-review"
    assert task.history_learning.enabled is True
    assert task.result_requirements == []
    assert "payload.evidence_pack_path" in task.prompt
    assert "fault-work-order-review Skill" in task.prompt
    assert "feedback_path" in task.prompt
    assert "jiangsu_submit_fault_work_order_review" in task.prompt
    assert "submit_task_review" not in task.prompt
    assert "M1-M8" not in task.prompt
    assert "E1-E9" not in task.prompt
    assert task.workspace_entry.enabled is True


def test_data_audit_review_default_task_targets_ops_mode_skill_and_submit_tool():
    task = build_jiangsu_data_audit_review_task()

    assert task.task_id == "jiangsu_data_audit_review"
    assert task.event_type == "jiangsu.data_audit.review_requested"
    assert task.execution_mode == "ops"
    assert task.skill_id == "data-audit-review"
    assert task.review_subject_attribute == "audit_subject_id"
    assert task.history_learning.enabled is True
    assert "payload.evidence_pack_path" in task.prompt
    assert "data-audit-review Skill" in task.prompt
    assert "50字以内" in task.prompt
    assert "submit_task_review" in task.prompt
    assert "platform_audit_feedback" in task.prompt
    fields = {rule.field for rule in task.result_requirements}
    assert {
        "decision", "sections.station_code", "sections.audit_day",
        "sections.initial_review_summary", "sections.anomaly_summary",
    } <= fields
    decision_rule = next(rule for rule in task.result_requirements if rule.field == "decision")
    assert set(decision_rule.allowed_values) == {"approve", "reject", "needs_evidence"}
    assert task.workspace_entry.enabled is True


def test_track_monthly_default_task_uses_published_skill_and_report_tools():
    task = build_jiangsu_track_monthly_task()

    assert task.task_id == "jiangsu_work_order_track_monthly_review"
    assert task.skill_id == "工单轨迹合理性分析"
    assert task.tool_names == [
        "read_file",
        "jiangsu_analyze_work_order_tracks",
        "create_report_package",
        "render_report_package",
        "validate_report_package",
        "publish_report",
        "submit_task_review",
    ]


def test_default_task_seeding_is_create_only():
    service = FakeService()

    first = ensure_project_default_tasks(service, ["jiangsu_station_fault_diagnosis"])
    service.tasks["jiangsu_station_fault_diagnosis"].name = "人工修改后的名称"
    second = ensure_project_default_tasks(service, ["jiangsu_station_fault_diagnosis"])

    assert first == ["jiangsu_station_fault_diagnosis"]
    assert second == []
    assert service.tasks["jiangsu_station_fault_diagnosis"].name == "人工修改后的名称"


def test_project_default_prompt_changes_refresh_seeded_task():
    service = FakeService()
    ensure_project_default_tasks(service, ["jiangsu_station_fault_diagnosis"])
    seeded = service.tasks["jiangsu_station_fault_diagnosis"]
    seeded.prompt = "旧提示词"
    seeded.enabled = False

    ensure_project_default_tasks(service, ["jiangsu_station_fault_diagnosis"])

    refreshed = service.tasks["jiangsu_station_fault_diagnosis"]
    assert refreshed.prompt != "旧提示词"
    assert "submit_task_review" in refreshed.prompt
    # Operator-side toggles survive the refresh.
    assert refreshed.enabled is False


def test_operator_edited_task_is_never_refreshed():
    service = FakeService()
    ensure_project_default_tasks(service, ["jiangsu_station_fault_diagnosis"])
    task = service.tasks["jiangsu_station_fault_diagnosis"]
    task.created_by = "operator"
    task.prompt = "运维人员自定义提示词"

    ensure_project_default_tasks(service, ["jiangsu_station_fault_diagnosis"])

    assert task.prompt == "运维人员自定义提示词"


def test_invalid_seeded_project_task_is_replaced():
    service = BrokenProjectDefaultService()
    service.tasks["jiangsu_station_fault_diagnosis"] = build_jiangsu_station_fault_task()
    service.tasks["jiangsu_station_fault_diagnosis"].enabled = False
    service.tasks["jiangsu_station_fault_diagnosis"].prompt = "旧坏记录"

    created = ensure_project_default_tasks(service, ["jiangsu_station_fault_diagnosis"])

    assert created == []
    assert service.broken is False
    assert "submit_task_review" in service.tasks["jiangsu_station_fault_diagnosis"].prompt
    assert service.tasks["jiangsu_station_fault_diagnosis"].enabled is False


def test_unified_work_order_review_task_deletes_obsolete_split_tasks():
    service = FakeService()
    service.tasks["jiangsu_fault_work_order_qc_review"] = object()
    service.tasks["jiangsu_fault_work_order_env_review"] = object()

    created = ensure_project_default_tasks(service, ["jiangsu_fault_work_order_review"])

    assert created == ["jiangsu_fault_work_order_review"]
    assert "jiangsu_fault_work_order_review" in service.tasks
    assert "jiangsu_fault_work_order_qc_review" not in service.tasks
    assert "jiangsu_fault_work_order_env_review" not in service.tasks


def test_default_task_result_requirements_are_task_specific():
    smart = build_jiangsu_smart_event_task(['仪器故障'])
    rules = {rule.field: rule for rule in smart.result_requirements}
    assert rules['sections.event_type'].allowed_values == ['仪器故障']
    assert set(rules) == {'sections.event_type'}
    assert 'jiangsu_submit_smart_event_judgment' in smart.prompt
    station = build_jiangsu_station_fault_task()
    assert 'sections.verification_standard' in {rule.field for rule in station.result_requirements}


def test_agent_default_tasks_explicitly_configure_read_file():
    """Evidence packs are read as files, so every agent task must declare read_file."""
    from pathlib import Path

    from app.project_config.loader import load_project_context

    repo_root = Path(__file__).resolve().parents[3]
    mode_tools = load_project_context("jiangsu-ops", repo_root=repo_root).manifest.backend.agent_mode_tools
    # Modes reachable by agent scheduled tasks, including smart-event runtime overrides.
    for mode in (
        "station_fault_diagnosis",
        "ops",
        "smart_event_external",
        "smart_event_instrument",
    ):
        assert "read_file" in mode_tools[mode], mode

    for factory in (
        build_jiangsu_station_fault_task,
        build_jiangsu_fault_work_order_review_task,
        build_jiangsu_smart_event_task,
        build_jiangsu_data_audit_review_task,
        build_jiangsu_track_monthly_task,
    ):
        task = factory()
        if task.execution_mode == "custom":
            assert "read_file" in (task.tool_names or []), task.task_id


def test_operator_result_configuration_is_not_overwritten():
    service = FakeService()
    task = build_jiangsu_fault_work_order_review_task()
    task.created_by = 'user'
    task.model_tier = 'pro'
    task.result_requirements = []
    service.tasks[task.task_id] = task
    ensure_project_default_tasks(service, [task.task_id])
    assert service.tasks[task.task_id].model_tier == 'pro'
    assert service.tasks[task.task_id].result_requirements == []
