import asyncio
import json
import os
from contextlib import aclosing
from types import SimpleNamespace
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from redis import asyncio as redis

from app.agent.memory.session_memory import SessionMemory
from app.agent.runtime import agent_runtime as runtime_module
from app.agent.runtime.agent_runtime import AgentRuntimeConfig
from app.agent.runtime.cancellation_state import RedisCancellationStateStore
from app.agent.runtime.question_interactions import RedisQuestionInteractionStore, new_question_interaction
from app.agent.runtime.types import PlannerResult, RunState

from app.agent.runtime.agent_runtime import AgentRuntime
from app.agent.session.models import Session
from app.agent.user_questions import QuestionSet, validate_answers
from app.api import agent as agent_api
from app.tools.social.ask_user_question_tool import AskUserQuestionTool


QUESTIONS = [
    {
        "question": "选择输出格式？",
        "header": "格式",
        "options": [
            {"label": "PDF", "description": "固定版式"},
            {"label": "HTML", "description": "网页浏览"},
        ],
        "multiSelect": False,
    },
    {
        "question": "需要哪些章节？",
        "header": "章节",
        "options": [
            {"label": "摘要", "description": "概览"},
            {"label": "附录", "description": "原始数据"},
        ],
        "multiSelect": True,
    },
]


def test_question_validation_and_answers():
    assert len(QuestionSet.model_validate({"questions": QUESTIONS}).questions) == 2
    with pytest.raises(ValueError):
        QuestionSet.model_validate({"questions": [QUESTIONS[0]] * 2})
    with pytest.raises(ValueError):
        QuestionSet.model_validate({"questions": [{
            **QUESTIONS[0], "options": [QUESTIONS[0]["options"][0]] * 2,
        }]})
    assert validate_answers(QUESTIONS, [
        {"selected": [0]}, {"selected": [0, 1], "custom": "图表"},
    ])[1]["custom"] == "图表"
    for invalid in (
        [{"selected": [0, 1]}, {"selected": [0]}],
        [{"selected": [3]}, {"selected": [0]}],
        [{"selected": []}, {"selected": [0]}],
        [{"selected": [0]}, {"selected": [1, 1]}],
        [{"selected": [True]}, {"selected": [0]}],
    ):
        with pytest.raises(ValueError):
            validate_answers(QUESTIONS, invalid)


def _option_with_preview(preview):
    return {**QUESTIONS[0], "options": [{**QUESTIONS[0]["options"][0], "preview": preview}, QUESTIONS[0]["options"][1]]}


def test_preview_must_be_safe_html_fragment():
    # 纯文本与安全 HTML 片段放行
    for preview in ("纯文本对比说明", "<div class=\"mock\">布局示意</div>", "<!-- 注释 -->\n<table>...</table>"):
        assert len(QuestionSet.model_validate({"questions": [_option_with_preview(preview)]}).questions) == 1
    # 文档级标签、脚本样式、只有标记没有标签均拒绝
    for preview in (
        "<html><body>整页</body></html>",
        "<!doctype html><div>x</div>",
        "<div onclick=\"x\"><script>1</script></div>",
        "<style>.a{}</style>",
        "<!-- 只有注释没有标签 -->",
    ):
        with pytest.raises(ValueError):
            QuestionSet.model_validate({"questions": [_option_with_preview(preview)]})


@pytest.mark.asyncio
async def test_tool_result_exposes_interaction_and_parallel_runtime_recognizes_it():
    result = await AskUserQuestionTool().execute(questions=QUESTIONS)
    assert result["success"] is True
    assert result["status"] == "awaiting_user"
    assert result["data"] == {}
    assert result["metadata"]["schema_version"] == "v2.0"
    assert AgentRuntime._interaction_from_observation(result)["kind"] == "structured_question"
    parallel = {"tool_results": [{"result": result}]}
    assert AgentRuntime._interaction_from_observation(parallel)["questions"][0]["options"][0]["label"] == "PDF"


@pytest.mark.asyncio
async def test_unattended_call_cannot_pause_for_a_user():
    class Context:
        runtime_metadata = {"agent_depth": 1}

    result = await AskUserQuestionTool().execute(Context(), QUESTIONS)
    assert result["success"] is False
    assert AgentRuntime._interaction_from_observation(result) is None


@pytest.mark.asyncio
async def test_answer_resolution_persists_and_rejects_stale_or_invalid(monkeypatch):
    session = Session(
        session_id="question-session", query="制作报告",
        metadata={"pending_interaction": {
            "interaction_id": "interaction-1",
            "kind": "structured_question",
            "questions": QUESTIONS,
            "mode": "assistant",
        }},
    )

    class Manager:
        async def load_session(self, session_id):
            return session

        async def save_session_metadata(self, value):
            return True

    class Catalog:
        async def require_write(self, session_id, user):
            pass

    monkeypatch.setattr(agent_api, "get_session_manager", lambda: Manager())
    with pytest.raises(HTTPException) as invalid:
        await agent_api.resolve_agent_interaction(
            "question-session", "interaction-1",
            agent_api.AgentInteractionResolution(decision="answer", answers=[{"selected": [0]}]),
            user=object(), catalog=Catalog(),
        )
    assert invalid.value.status_code == 422
    assert "pending_interaction" in session.metadata

    response = await agent_api.resolve_agent_interaction(
        "question-session", "interaction-1",
        agent_api.AgentInteractionResolution(
            decision="answer", answers=[{"selected": [0]}, {"selected": [1]}]
        ),
        user=object(), catalog=Catalog(),
    )
    assert response["mode"] == "assistant"
    assert "PDF" in response["resume_query"]
    assert "附录" in response["resume_query"]
    assert "pending_interaction" not in session.metadata
    with pytest.raises(HTTPException) as stale:
        await agent_api.resolve_agent_interaction(
            "question-session", "interaction-1",
            agent_api.AgentInteractionResolution(decision="reject"),
            user=object(), catalog=Catalog(),
        )
    assert stale.value.status_code == 404


@pytest_asyncio.fixture
async def question_redis(monkeypatch):
    url = os.getenv("TEST_QUESTION_REDIS_URL")
    if not url:
        pytest.skip("set TEST_QUESTION_REDIS_URL to run real Redis question tests")
    prefix = f"test:question:{uuid4().hex}"
    async with redis.Redis.from_url(url, decode_responses=True) as client:
        async with redis.Redis.from_url(url, decode_responses=True) as api_client:
            store = RedisQuestionInteractionStore(client, key_prefix=prefix, cancellation_key_prefix=prefix)
            api_store = RedisQuestionInteractionStore(api_client, key_prefix=prefix, cancellation_key_prefix=prefix)
            cancellation = RedisCancellationStateStore(client, key_prefix=prefix, ttl_seconds=60)
            monkeypatch.setattr(runtime_module, "question_interaction_store", store)
            monkeypatch.setattr(agent_api, "question_interaction_store", api_store)
            try:
                yield store, cancellation
            finally:
                keys = [key async for key in client.scan_iter(match=f"{prefix}:*")]
                if keys:
                    await client.delete(*keys)


def _item(**changes):
    return {"workbench_id": "workbench", "kind": "item", "subject_id": "item-1", **changes}


@pytest.mark.asyncio
@pytest.mark.parametrize("review_changes_after_post", [False, True])
async def test_same_run_planner_continues_after_authenticated_answer(
    question_redis, monkeypatch, tmp_path, review_changes_after_post,
):
    from app.services import task_review

    store, cancellation = question_redis
    review = {"subject_id": "item-1", "version": 1}
    work_item = _item(review_id="review-id", review_version=1)
    monkeypatch.setattr(task_review, "load_review", lambda review_id: dict(review))
    state = RunState(session_id="question-session", user_query="制作报告", mode="expert")
    assert await cancellation.register(state.session_id, state.run_id)
    memory = SessionMemory(state.session_id, base_dir=str(tmp_path), use_llm_compression=False)
    runtime = AgentRuntime(AgentRuntimeConfig(
        memory_manager=SimpleNamespace(session=memory, add_iteration=lambda **kwargs: None),
        planner=SimpleNamespace(),
        tool_executor=SimpleNamespace(runtime_metadata={
            "same_run_questions": True, "work_item": work_item, "authenticated_user_id": "owner",
        }),
        context_builder=SimpleNamespace(first_turn_evidence=False),
        max_iterations=3,
        cancel_event=asyncio.Event(),
    ))

    async def no_events(*args, **kwargs):
        if False:
            yield

    async def context(state):
        return {}, memory.get_messages_for_llm()

    planner_calls = []
    action = {"type": "TOOL_CALL", "tool": "ask_user_question", "tool_call_id": "q1", "args": {"questions": QUESTIONS}}

    async def planner_stream(state, context, history):
        planner_calls.append(state.run_id)
        if len(planner_calls) == 1:
            result = PlannerResult(action=action)
        else:
            expected = "审核版本已变更" if review_changes_after_post else "PDF"
            assert any(row["role"] == "user" and expected in str(row["content"]) for row in history)
            result = PlannerResult(action={"type": "PLAIN_TEXT_REPLY", "answer": expected})
        yield {"type": "_planner_done", "planner_result": result, "streaming_tool_executor": SimpleNamespace(total_count=0)}

    async def execute(state, action):
        result = await AskUserQuestionTool().execute(questions=QUESTIONS)
        return result, [{"tool_name": "ask_user_question", "tool_use_id": "q1", "tool_input": action["args"], "result": result, "is_error": False}], []

    monkeypatch.setattr(runtime, "_build_context", context)
    monkeypatch.setattr(runtime, "_run_planner_stream", planner_stream)
    monkeypatch.setattr(runtime.tool_coordinator, "execute_legacy_action", execute)
    monkeypatch.setattr(runtime, "_apply_steering_inputs", no_events)
    monkeypatch.setattr(runtime, "_apply_view_receipts", no_events)
    monkeypatch.setattr(runtime, "_absorb_background_delegations", no_events)

    session = Session(session_id=state.session_id, query=state.user_query)

    async def load_session(session_id):
        return session

    async def require_write(session_id, user):
        assert session_id == state.session_id

    monkeypatch.setattr(agent_api, "get_session_manager", lambda: SimpleNamespace(load_session=load_session))

    async def respond(interaction_id, *, user="owner", run_id=state.run_id, item=None, answers=None):
        return await agent_api.resolve_agent_interaction(
            state.session_id, interaction_id,
            agent_api.AgentInteractionResolution(
                decision="answer", run_id=run_id, work_item=item or work_item,
                answers=answers if answers is not None else [{"selected": [0]}, {"selected": [1]}],
            ), user=SimpleNamespace(id=user), catalog=SimpleNamespace(require_write=require_write),
        )

    async with aclosing(runtime._run(state, None)) as stream:
        async for event in stream:
            if event["type"] == "interaction_required":
                pending = event["data"]
                break
        assert planner_calls == [state.run_id]
        assert not state.task_completed and pending["continuation"] == "same_run"
        session.metadata["pending_interaction"] = pending
        interaction_id = pending["interaction_id"]
        for kwargs, expected in (
            ({"user": "other"}, 404),
            ({"run_id": "other-run"}, 409),
            ({"item": {**work_item, "subject_id": "item-2"}}, 409),
            ({"item": {**work_item, "review_version": None}}, 409),
            ({"answers": []}, 422),
        ):
            with pytest.raises(HTTPException) as exc:
                await respond(interaction_id, **kwargs)
            assert exc.value.status_code == expected

        first, second = await asyncio.gather(respond(interaction_id), respond(interaction_id), return_exceptions=True)
        accepted = [item for item in (first, second) if isinstance(item, dict)]
        refused = [item for item in (first, second) if isinstance(item, HTTPException)]
        assert len(accepted) == len(refused) == 1 and refused[0].status_code == 409
        assert accepted[0] == {"status": "resolved", "decision": "answer", "run_id": state.run_id,
                               "interaction_id": interaction_id, "continuation": "same_run"}
        if review_changes_after_post:
            review["version"] = 2
        remainder = [event async for event in stream]

    assert planner_calls == [state.run_id, state.run_id]
    result = next(event["data"] for event in remainder if event["type"] == "interaction_resolved")
    assert result["run_id"] == state.run_id and result["interaction_id"] == interaction_id
    if review_changes_after_post:
        assert result["status"] == "cancelled"
        assert result["reason"] == "interaction_review_changed"
        assert "answers" not in result
    else:
        assert result["status"] == "resolved"
        assert result["answers"][0]["selected"] == [0]
    assert remainder[-1]["type"] == "complete"
    assert (await store.get(interaction_id))["status"] == "answered"
    agent_api._record_same_run_question_close(session, result)
    assert "pending_interaction" not in session.metadata
    assert session.metadata["last_interaction"]["status"] == result["status"]
    assert session.metadata["last_interaction"].get("answers") == result.get("answers")


@pytest.mark.asyncio
async def test_redis_question_expiration_and_cancellation(question_redis):
    store, cancellation = question_redis
    scope = {"user_id": "owner", "session_id": "s", "run_id": "r"}
    assert await cancellation.register("s", "r")
    questions = {"questions": QUESTIONS}

    async def register():
        question = new_question_interaction(questions, _item(), timeout_seconds=1)
        assert await store.register(question, **scope, timeout_seconds=1)
        return question["interaction_id"], json.dumps(question, ensure_ascii=False)

    expired_id, registered = await register()
    expired = await asyncio.wait_for(store.wait(expired_id, cancel_event=None), timeout=3)
    assert expired == {"status": "expired"}
    assert await store.resolve(expired_id, **scope, registered_question=registered, resolution={}) == "expired"

    pending_id, registered = await register()
    assert await cancellation.request_cancel("s", "r", "user_paused")
    assert await store.resolve(pending_id, **scope, registered_question=registered, resolution={}) == "inactive"
    cancelled = asyncio.Event()
    cancelled.set()
    assert await store.wait(pending_id, cancel_event=cancelled) == {"status": "cancelled"}
    assert await store.resolve(pending_id, **scope, registered_question=registered, resolution={}) == "cancelled"
