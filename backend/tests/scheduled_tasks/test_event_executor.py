import json
import asyncio
from types import SimpleNamespace

import pytest

from app.scheduled_tasks.event_output import parse_event_task_output
from app.scheduled_tasks.executor import ScheduledTaskExecutor
from app.scheduled_tasks.models import ScheduledTask, TaskEvent, TaskExecution
from app.scheduled_tasks.storage import ExecutionStorage, TaskStorage


@pytest.fixture(autouse=True)
def disable_history_consolidation(monkeypatch):
    """Executor tests must not call the production LLM-backed memory flow."""
    monkeypatch.setattr(
        "app.scheduled_tasks.executor.task_executor.ScheduledTaskExecutor._get_case_storage",
        lambda self, task: None,
    )


def test_parser_accepts_fenced_broadcast_json(tmp_path):
    report = tmp_path / "report.docx"
    report.write_bytes(b"docx")

    payload = {
        "success": True,
        "broadcast": {"message": "告警摘要", "media": [str(report)]},
    }
    output = parse_event_task_output(f"```json\n{json.dumps(payload)}\n```")

    assert output.success is True
    assert output.broadcast.message == "告警摘要"
    assert output.broadcast.media == [str(report)]


def test_parser_accepts_single_json_fence_with_brief_model_preamble(tmp_path):
    report = tmp_path / "report.docx"
    report.write_bytes(b"docx")
    payload = {
        "success": True,
        "broadcast": {"message": "告警摘要", "media": [str(report)]},
    }

    output = parse_event_task_output(
        "报告验收通过，现在返回结果。\n\n"
        f"```json\n{json.dumps(payload, ensure_ascii=False)}\n```"
    )

    assert output.success is True
    assert output.broadcast.media == [str(report)]


@pytest.mark.parametrize("text", [
    '```json\n{"success":false,"error":"失败"}\n```\n尾随说明',
    f'{"前言" * 101}\n```json\n{{"success":false,"error":"失败"}}\n```',
    '```text\n其他内容\n```\n```json\n{"success":false,"error":"失败"}\n```',
])
def test_parser_rejects_ambiguous_content_around_json_fence(text):
    with pytest.raises(ValueError, match="not valid JSON"):
        parse_event_task_output(text)


def test_parser_rejects_missing_attachment(tmp_path):
    missing = tmp_path / "missing.docx"

    with pytest.raises(ValueError, match="attachment does not exist"):
        parse_event_task_output(json.dumps({
            "success": True,
            "broadcast": {"message": "告警摘要", "media": [str(missing)]},
        }))


class FakeAgent:
    def __init__(self, report_path):
        self.report_path = report_path
        self.prompts = []

    async def analyze(self, prompt, **kwargs):
        self.prompts.append(prompt)
        payload = {
            "success": True,
            "broadcast": {
                "message": "告警摘要",
                "media": [str(self.report_path)],
            },
        }
        yield {
            "type": "final_response",
            "content": json.dumps(payload, ensure_ascii=False),
        }


class CurrentRuntimeAgent:
    async def analyze(self, prompt, **kwargs):
        payload = json.dumps({
            "success": True,
            "broadcast": {"message": "告警摘要", "media": []},
        }, ensure_ascii=False)
        yield {"type": "agent_finish", "answer": payload, "data": {}}
        yield {
            "type": "complete",
            "data": {"answer": payload, "response": payload},
        }


class RecordingAgent:
    def __init__(self):
        self.analyze_kwargs = None

    async def analyze(self, prompt, **kwargs):
        self.analyze_kwargs = kwargs
        yield {"type": "complete", "data": {"answer": "完成"}}


class RecordingConversationPersistence:
    def __init__(self):
        self.calls = []

    async def persist_agent_session(self, **kwargs):
        self.calls.append(kwargs)
        return True

    async def publish_conversation(self, **kwargs):
        self.calls.append({"published": kwargs})
        return True

    async def ensure_terminal_session(self, **kwargs):
        self.calls.append({"ensured": kwargs})
        return True


class SlowAgent:
    async def analyze(self, prompt, **kwargs):
        await asyncio.sleep(2)
        yield {"type": "complete", "data": {"answer": "too late"}}


@pytest.mark.asyncio
async def test_executor_uses_web_storage_and_persists_completed_runtime(tmp_path):
    agent = RecordingAgent()
    persistence = RecordingConversationPersistence()
    task = ScheduledTask(
        task_id="task-1",
        name="任务",
        description="任务描述",
        execution_mode="social",
        schedule_type="once",
        run_at="2026-07-17T12:00:00",
        prompt="执行",
    )
    execution = TaskExecution(
        execution_id="exec-1",
        task_id=task.task_id,
        task_name=task.name,
        session_id="scheduled-session",
        status="running",
        total_steps=1,
    )
    executor = ScheduledTaskExecutor(
        task_storage=TaskStorage(storage_dir=tmp_path),
        execution_storage=ExecutionStorage(storage_dir=tmp_path),
        agent_factory=lambda: agent,
        conversation_persistence=persistence,
    )

    await executor._run_agent(
        "执行",
        execution.session_id,
        manual_mode="social",
        task=task,
        execution=execution,
    )

    assert agent.analyze_kwargs["manual_mode"] == "social"
    assert agent.analyze_kwargs["session_storage_mode"] == "assistant"
    assert agent.analyze_kwargs["long_term_memory"] is True
    assert len(persistence.calls) == 1
    assert persistence.calls[0]["agent"] is agent
    assert persistence.calls[0]["task"] is task
    assert persistence.calls[0]["execution"] is execution
    assert [message["type"] for message in persistence.calls[0]["display_history"]] == [
        "user", "final"
    ]


@pytest.mark.asyncio
async def test_executor_forwards_task_long_term_memory_switch(tmp_path):
    agent = RecordingAgent()
    task = ScheduledTask(
        task_id="task-1",
        name="任务",
        description="任务描述",
        execution_mode="social",
        schedule_type="once",
        run_at="2026-07-17T12:00:00",
        prompt="执行",
        long_term_memory=False,
    )
    execution = TaskExecution(
        execution_id="exec-1",
        task_id=task.task_id,
        task_name=task.name,
        session_id="scheduled-session",
        status="running",
        total_steps=1,
    )
    executor = ScheduledTaskExecutor(
        task_storage=TaskStorage(storage_dir=tmp_path),
        execution_storage=ExecutionStorage(storage_dir=tmp_path),
        agent_factory=lambda: agent,
        conversation_persistence=RecordingConversationPersistence(),
    )

    await executor._run_agent(
        "执行",
        execution.session_id,
        manual_mode="social",
        task=task,
        execution=execution,
    )

    assert agent.analyze_kwargs["long_term_memory"] is False


@pytest.mark.asyncio
async def test_executor_injects_task_skill_context(monkeypatch, tmp_path):
    agent = RecordingAgent()
    task = ScheduledTask(
        task_id="task-with-skill",
        name="技能任务",
        description="技能任务",
        execution_mode="expert",
        skill_id="sample-skill",
        schedule_type="once",
        run_at="2026-07-17T12:00:00",
        prompt="执行",
    )
    execution = TaskExecution(
        execution_id="exec-with-skill",
        task_id=task.task_id,
        task_name=task.name,
        session_id="scheduled-with-skill",
        status="running",
        total_steps=1,
    )
    monkeypatch.setattr(
        "app.agent.selection_context.load_skill_selection",
        lambda *args, **kwargs: SimpleNamespace(content="skill-context-marker"),
    )
    executor = ScheduledTaskExecutor(
        task_storage=TaskStorage(storage_dir=tmp_path),
        execution_storage=ExecutionStorage(storage_dir=tmp_path),
        agent_factory=lambda: agent,
        conversation_persistence=RecordingConversationPersistence(),
    )

    await executor._run_agent(
        "执行",
        execution.session_id,
        manual_mode=task.execution_mode,
        task=task,
        execution=execution,
    )

    assert agent.analyze_kwargs["selected_skill_context"] == "skill-context-marker"


@pytest.mark.asyncio
async def test_custom_task_injects_skill_without_tool_compatibility_check(monkeypatch, tmp_path):
    agent = RecordingAgent()
    task = ScheduledTask(
        task_id="custom-task-with-skill",
        name="自定义技能任务",
        description="自定义技能任务",
        execution_mode="custom",
        tool_names=["read_file"],
        skill_id="sample-skill",
        schedule_type="once",
        run_at="2026-07-17T12:00:00",
        prompt="执行",
    )
    execution = TaskExecution(
        execution_id="custom-exec-with-skill",
        task_id=task.task_id,
        task_name=task.name,
        session_id="scheduled-custom-with-skill",
        status="running",
        total_steps=1,
    )
    monkeypatch.setattr(
        "app.agent.selection_context.load_skill_selection",
        lambda skill_id: SimpleNamespace(content=f"skill-context:{skill_id}"),
    )
    executor = ScheduledTaskExecutor(
        task_storage=TaskStorage(storage_dir=tmp_path),
        execution_storage=ExecutionStorage(storage_dir=tmp_path),
        agent_factory=lambda: agent,
        conversation_persistence=RecordingConversationPersistence(),
    )

    await executor._run_agent(
        "执行",
        execution.session_id,
        manual_mode=task.execution_mode,
        task=task,
        execution=execution,
    )

    assert agent.analyze_kwargs["manual_mode"] == "custom"
    assert agent.analyze_kwargs["selected_skill_context"] == (
        "skill-context:sample-skill"
    )


@pytest.mark.asyncio
async def test_timeout_still_persists_partial_runtime_before_returning(tmp_path):
    persistence = RecordingConversationPersistence()
    task = ScheduledTask(
        task_id="task-timeout",
        name="超时任务",
        description="超时任务",
        execution_mode="assistant",
        schedule_type="once",
        run_at="2026-07-17T12:00:00",
        prompt="执行",
        timeout_seconds=1,
    )
    task_storage = TaskStorage(storage_dir=tmp_path)
    task_storage.create(task)
    executor = ScheduledTaskExecutor(
        task_storage=task_storage,
        execution_storage=ExecutionStorage(storage_dir=tmp_path),
        agent_factory=SlowAgent,
        conversation_persistence=persistence,
    )

    execution = await executor.execute_task(task, update_stats=False)

    assert execution.status.value == "timeout"
    assert len(persistence.calls) == 2
    assert persistence.calls[0]["execution"] is execution
    assert persistence.calls[0]["display_history"][-1]["type"] == "error"


class VerificationFailingPersistence:
    """Reproduces transcript verification failing under cancellation."""

    async def persist_agent_session(self, **kwargs):
        raise RuntimeError("scheduled_session_transcript_verification_failed")

    async def publish_conversation(self, **kwargs):
        return True

    async def ensure_terminal_session(self, **kwargs):
        return True


@pytest.mark.asyncio
async def test_timeout_not_masked_by_failing_transcript_verification(tmp_path):
    task = ScheduledTask(
        task_id="task-timeout-masked",
        name="超时任务",
        description="超时任务",
        execution_mode="assistant",
        schedule_type="once",
        run_at="2026-07-17T12:00:00",
        prompt="执行",
        timeout_seconds=1,
    )
    task_storage = TaskStorage(storage_dir=tmp_path)
    task_storage.create(task)
    executor = ScheduledTaskExecutor(
        task_storage=task_storage,
        execution_storage=ExecutionStorage(storage_dir=tmp_path),
        agent_factory=SlowAgent,
        conversation_persistence=VerificationFailingPersistence(),
    )

    execution = await executor.execute_task(task, update_stats=False)

    assert execution.status.value == "timeout"
    assert "Task timeout after" in execution.error_message


@pytest.mark.asyncio
async def test_execution_is_published_only_after_all_steps_finish(tmp_path):
    persistence = RecordingConversationPersistence()
    task_storage = TaskStorage(storage_dir=tmp_path)
    task = ScheduledTask(
        task_id="task-publish",
        name="发布任务",
        description="发布任务",
        execution_mode="social",
        schedule_type="once",
        run_at="2026-07-17T12:00:00",
        prompt="执行",
    )
    task_storage.create(task)
    executor = ScheduledTaskExecutor(
        task_storage=task_storage,
        execution_storage=ExecutionStorage(storage_dir=tmp_path),
        agent_factory=RecordingAgent,
        conversation_persistence=persistence,
    )

    execution = await executor.execute_task(task)

    assert execution.status.value == "success"
    assert len(persistence.calls) == 2
    assert "display_history" in persistence.calls[0]
    assert persistence.calls[1]["published"]["execution"] is execution


@pytest.mark.asyncio
async def test_executor_collects_current_runtime_complete_response(tmp_path):
    executor = ScheduledTaskExecutor(
        task_storage=TaskStorage(storage_dir=tmp_path),
        execution_storage=ExecutionStorage(storage_dir=tmp_path),
        agent_factory=CurrentRuntimeAgent,
    )

    result = await executor._run_agent(
        "处理告警",
        "scheduled-task-session",
        manual_mode="assistant",
    )

    output = parse_event_task_output(result["summary"])
    assert output.success is True
    assert output.broadcast.message == "告警摘要"


@pytest.mark.asyncio
async def test_executor_appends_event_context_to_agent_prompt(tmp_path):
    report = tmp_path / "report.docx"
    report.write_bytes(b"docx")
    agent = FakeAgent(report)
    task_storage = TaskStorage(storage_dir=tmp_path)
    execution_storage = ExecutionStorage(storage_dir=tmp_path)
    task = ScheduledTask(
        task_id="event-task",
        name="event task",
        description="event task",
        execution_mode="social",
        trigger_type="event",
        event_type="xuchang.station_deviation.alert_created",
        broadcast_enabled=True,
        target_user_ids=["admin-1"],
        prompt="处理告警",
    )
    task_storage.create(task)
    executor = ScheduledTaskExecutor(
        task_storage=task_storage,
        execution_storage=execution_storage,
        agent_factory=lambda: agent,
        conversation_persistence=RecordingConversationPersistence(),
    )
    event = TaskEvent(
        event_id="alert-1",
        event_type="xuchang.station_deviation.alert_created",
        attributes={"city": "许昌市"},
        payload={"evidence_dir": "/tmp/evidence"},
    )

    execution = await executor.execute_task(
        task,
        event=event,
        broadcast_user_names=["许昌值班员"],
    )

    assert execution.trigger_type == "event"
    assert execution.event_id == "alert-1"
    assert "alert-1" in agent.prompts[0]
    assert "xuchang.station_deviation.alert_created" in agent.prompts[0]
    assert "/tmp/evidence" in agent.prompts[0]
    assert "broadcast_social_users" in agent.prompts[0]
    assert "许昌值班员" in agent.prompts[0]
    assert "不需要返回 JSON" in agent.prompts[0]


@pytest.mark.asyncio
async def test_executor_compacts_oversized_event_payload_in_agent_prompt(tmp_path):
    report = tmp_path / "report.docx"
    report.write_bytes(b"docx")
    agent = FakeAgent(report)
    task_storage = TaskStorage(storage_dir=tmp_path)
    execution_storage = ExecutionStorage(storage_dir=tmp_path)
    task = ScheduledTask(
        task_id="event-task-oversized",
        name="event task",
        description="event task",
        execution_mode="report",
        trigger_type="event",
        event_type="xuchang.station_deviation.alert_created",
        broadcast_enabled=False,
        prompt="生成回顾报告",
    )
    task_storage.create(task)
    executor = ScheduledTaskExecutor(
        task_storage=task_storage,
        execution_storage=execution_storage,
        agent_factory=lambda: agent,
        conversation_persistence=RecordingConversationPersistence(),
    )
    event = TaskEvent(
        event_id="xuchang-station-daily-review-20260829",
        event_type="xuchang.station_deviation.alert_created",
        attributes={"city": "许昌市", "target_date": "2026-08-29"},
        payload={
            "city": "许昌市",
            "target_date": "2026-08-29",
            "event_count": 7,
            "events": [
                {"station_hourly": [f"row-{index}" for index in range(500)]}
                for _ in range(7)
            ],
            "evidence_package_path": (
                "backend/backend_data_registry/xuchang_station_daily_reviews/20260829.json"
            ),
        },
    )

    await executor.execute_task(task, event=event)

    prompt = agent.prompts[0]
    assert "## 可信事件上下文" in prompt
    assert "event_count" in prompt
    assert "evidence_package_path" in prompt
    assert "row-499" not in prompt
    assert "payload 过大" in prompt
    assert len(prompt) < 20000


@pytest.mark.asyncio
async def test_custom_broadcast_task_adds_broadcast_tool_at_runtime(tmp_path, monkeypatch):
    requested_tools = []

    monkeypatch.setattr(
        "app.scheduled_tasks.executor.task_executor.build_runtime_custom_tool_registry",
        lambda names: requested_tools.extend(names) or {name: name for name in names},
    )
    task = ScheduledTask(
        task_id="custom-broadcast",
        name="custom broadcast",
        description="custom broadcast",
        execution_mode="custom",
        tool_names=["execute_python"],
        schedule_type="once",
        run_at="2026-07-20T12:00:00",
        broadcast_enabled=True,
        target_user_ids=["admin-1"],
        prompt="生成日报",
    )
    executor = ScheduledTaskExecutor(
        task_storage=TaskStorage(storage_dir=tmp_path),
        execution_storage=ExecutionStorage(storage_dir=tmp_path),
        agent_factory=lambda **kwargs: RecordingAgent(),
        conversation_persistence=RecordingConversationPersistence(),
    )

    execution = await executor.execute_task(
        task,
        update_stats=False,
        broadcast_user_names=["日报接收人"],
    )

    assert execution.status.value == "success"
    assert requested_tools == [
        "execute_python",
        "read_file",
        "submit_task_review",
        "broadcast_social_users",
    ]


@pytest.mark.asyncio
async def test_custom_task_invalid_runtime_tools_fail_before_agent_request(tmp_path, monkeypatch):
    factory_calls = []
    monkeypatch.setattr(
        "app.scheduled_tasks.executor.task_executor.build_runtime_custom_tool_registry",
        lambda names: (_ for _ in ()).throw(ValueError("tool disabled")),
    )
    task = ScheduledTask(
        task_id="custom-invalid-runtime",
        name="失效工具任务",
        description="启动前失败",
        execution_mode="custom",
        tool_names=["alpha"],
        schedule_type="once",
        run_at="2026-07-20T12:00:00",
        prompt="执行",
    )
    executor = ScheduledTaskExecutor(
        task_storage=TaskStorage(storage_dir=tmp_path),
        execution_storage=ExecutionStorage(storage_dir=tmp_path),
        agent_factory=lambda **kwargs: factory_calls.append(kwargs),
        conversation_persistence=RecordingConversationPersistence(),
    )

    result = await executor.execute_task(task, update_stats=False)

    assert result.status.value == "failed"
    assert result.error_message == "tool disabled"
    assert factory_calls == []


def test_review_subject_comes_from_trusted_event_attributes(tmp_path):
    task = ScheduledTask(task_id="task-42", name="审核", description="审核", prompt="审核", trigger_type="event", event_type="test.review", review_subject_attribute="business_id")
    execution = TaskExecution(execution_id="exec-42", task_id=task.task_id, task_name=task.name, status="running", total_steps=1, event_attributes={"business_id": "event-42"})
    executor = ScheduledTaskExecutor(task_storage=TaskStorage(storage_dir=tmp_path), execution_storage=ExecutionStorage(storage_dir=tmp_path))
    context = executor._runtime_metadata(task, execution)["scheduled_task"]
    assert context["review_subject_bound"] is True
    assert context["expected_subject_id"] == "event-42"
    execution.event_attributes = {}
    assert executor._runtime_metadata(task, execution)["scheduled_task"]["expected_subject_id"] is None


def test_review_prompt_binds_subject_and_evidence_path(tmp_path):
    task = ScheduledTask(
        task_id="task-review-prompt", name="审核", description="审核", prompt="审核",
        trigger_type="event", event_type="test.review", execution_mode="custom",
        tool_names=["submit_task_review"],
        review_subject_attribute="business_id",
    )
    execution = TaskExecution(
        execution_id="exec-review-prompt", task_id=task.task_id, task_name=task.name,
        status="running", total_steps=1, event_attributes={"business_id": "event-42"},
    )
    prompt = ScheduledTaskExecutor._build_task_prompt("审核数据", task, execution=execution)

    assert "event-42" in prompt
    assert "subject_id 和 event_id 都必须原样填写该编号" in prompt
    assert "真实文件路径" in prompt


GUIDANCE = "诊断指引｜待核假设，不能作证\n- 候选A：查比对邻站"


def _guidance_event(**extra):
    return TaskEvent(event_id="event-guide", event_type="test.review", attributes={"business_id": "event-guide"},
                     payload={"trusted_guidance": GUIDANCE, "evidence_package_path": "backend/x/index.json", **extra})


def _guide_task():
    return ScheduledTask(task_id="task-guide", name="审核", description="审核", prompt="审核",
                         trigger_type="event", event_type="test.review")


def test_trusted_guidance_renders_once_outside_the_event_context():
    """payload 携带可信参考文本时渲染成独立区块：只出现一次，事件上下文 JSON 不再重复携带。"""
    prompt = ScheduledTaskExecutor._build_task_prompt("审核", _guide_task(), event=_guidance_event(),
                                                      execution_id="exec-guide")

    assert prompt.count("诊断指引｜待核假设") == 1
    assert "## 可信指引（待核假设，不作证据）\n" + GUIDANCE in prompt
    event_context = prompt[prompt.find("## 可信事件上下文"):]
    assert "trusted_guidance" not in event_context
    assert '"evidence_package_path": "backend/x/index.json"' in event_context
    # 区块在事件上下文之前，历史案例之后、执行标识之前的分区顺序保持不变
    assert prompt.find("## 可信指引（待核假设，不作证据）") < prompt.find("## 可信事件上下文")


def test_payload_without_guidance_is_unchanged_and_blank_guidance_is_ignored():
    plain = TaskEvent(event_id="event-guide", event_type="test.review", attributes={}, payload={"k": "v"})
    prompt = ScheduledTaskExecutor._build_task_prompt("审核", _guide_task(), event=plain)
    assert "可信指引" not in prompt and '"k": "v"' in prompt
    blank = _guidance_event(trusted_guidance="   ")
    prompt = ScheduledTaskExecutor._build_task_prompt("审核", _guide_task(), event=blank)
    assert "可信指引" not in prompt


def test_trusted_guidance_survives_event_context_compaction_boundaries():
    """超限压缩时区块不参与：payload 整体省略后，独立区块与属性里的证据入口仍完整在首次请求里。"""
    huge = {f"pad{index}": "字" * 300 for index in range(100)}
    prompt = ScheduledTaskExecutor._build_task_prompt("审核", _guide_task(), event=_guidance_event(**huge))
    assert GUIDANCE in prompt                            # 独立区块完整
    event_context = prompt[prompt.find("## 可信事件上下文"):]
    assert "trusted_guidance" not in event_context       # JSON 里不重复
    assert "<payload 过大，已整体省略" in event_context  # 压缩照常发生，不因区块被绕过


def test_stale_guidance_type_in_payload_is_ignored():
    event = TaskEvent(event_id="event-guide", event_type="test.review", attributes={},
                      payload={"trusted_guidance": ["不是字符串"]})
    prompt = ScheduledTaskExecutor._build_task_prompt("审核", _guide_task(), event=event)
    assert "可信指引" not in prompt


class _SubmissionTool:
    expects_submission = True


def _contract_task(**kwargs):
    defaults = dict(
        task_id="task-gate", name="审核", description="审核", prompt="审核",
        trigger_type="event", event_type="test.review",
        result_requirements=[{"field": "decision", "label": "审核建议", "allowed_values": ["approve", "reject"]}],
    )
    defaults.update(kwargs)
    return ScheduledTask(**defaults)


def _agent_with_registry(registry):
    return SimpleNamespace(executor=SimpleNamespace(tool_registry=registry))


def test_result_contract_ignores_tasks_without_requirements():
    task = _contract_task(result_requirements=[])
    ScheduledTaskExecutor._enforce_result_contract(task, None, _agent_with_registry({}), [])


def test_result_contract_ignores_runs_without_submission_tools():
    task = _contract_task()
    agent = _agent_with_registry({"read_file": object()})
    ScheduledTaskExecutor._enforce_result_contract(task, None, agent, [])


def test_result_contract_passes_after_successful_submission():
    task = _contract_task()
    agent = _agent_with_registry({"jiangsu_submit_fault_work_order_review": _SubmissionTool()})
    calls = [{"tool": "jiangsu_submit_fault_work_order_review", "success": True}]
    ScheduledTaskExecutor._enforce_result_contract(task, None, agent, calls)


def test_result_contract_fails_without_submission():
    task = _contract_task()
    agent = _agent_with_registry({"jiangsu_submit_fault_work_order_review": _SubmissionTool()})
    calls = [{"tool": "jiangsu_submit_fault_work_order_review", "success": False}]
    with pytest.raises(RuntimeError, match="结果契约未满足"):
        ScheduledTaskExecutor._enforce_result_contract(task, None, agent, calls)


def test_result_contract_accepts_injected_submit_result_tool():
    task = _contract_task()
    submit_tool = SimpleNamespace(submitted_result={"decision": "reject"}, expects_submission=True)
    ScheduledTaskExecutor._enforce_result_contract(task, submit_tool, _agent_with_registry({}), [])


def _entries_event(**extra):
    return TaskEvent(event_id="event-guide", event_type="test.review", attributes={"business_id": "event-guide"},
                     payload={"trusted_guidance": GUIDANCE, "evidence_event_id": "event-guide",
                              "evidence_package_path": "backend/x/index.json",
                              "evidence_entry_path": "backend/x/entry.json",
                              **extra})


def test_trusted_entries_survive_whole_payload_omission():
    """评审 10.1 P1 证据入口：payload 超限整体省略时，声明的可信入口按原值保留，指引仍只出现一次。"""
    huge = {f"pad{index}": "字" * 300 for index in range(100)}
    event = _entries_event(trusted_entries=["evidence_event_id", "evidence_package_path", "evidence_entry_path"], **huge)
    prompt = ScheduledTaskExecutor._build_task_prompt("审核", _guide_task(), event=event)
    assert prompt.count("诊断指引｜待核假设") == 1
    event_context = prompt[prompt.find("## 可信事件上下文"):]
    assert '"evidence_event_id": "event-guide"' in event_context
    assert '"evidence_package_path": "backend/x/index.json"' in event_context
    assert '"evidence_entry_path": "backend/x/entry.json"' in event_context
    assert "<payload 过大，其余字段已省略" in event_context
    assert "trusted_entries" not in event_context and "trusted_guidance" not in event_context


def test_declared_entries_are_bounded_and_oversized_ones_are_dropped():
    huge = {f"pad{index}": "字" * 300 for index in range(100)}
    oversized = {f"k{i}": "字" * 220 for i in range(10)}   # 压缩后仍超 240 字：整体省略
    event = _entries_event(trusted_entries=["evidence_package_path", "note"], note=oversized, **huge)
    prompt = ScheduledTaskExecutor._build_task_prompt("审核", _guide_task(), event=event)
    event_context = prompt[prompt.find("## 可信事件上下文"):]
    assert '"evidence_package_path": "backend/x/index.json"' in event_context
    assert '"note"' not in event_context          # 超过保留上限的声明项按整体省略处理


def test_non_list_trusted_entries_are_ignored():
    huge = {f"pad{index}": "字" * 300 for index in range(100)}
    event = _entries_event(trusted_entries="evidence_package_path", **huge)
    prompt = ScheduledTaskExecutor._build_task_prompt("审核", _guide_task(), event=event)
    event_context = prompt[prompt.find("## 可信事件上下文"):]
    assert "<payload 过大，已整体省略" in event_context
