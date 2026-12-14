"""Exercise same-run browser receipts through AgentRuntime.run.

Set PYTEST_REDIS_SERVER to an absolute redis-server path for the subprocess case.
"""

from __future__ import annotations

import asyncio
from contextlib import aclosing
from copy import deepcopy
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
import pytest_asyncio
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError, TimeoutError as RedisTimeoutError


USER_ID = "receipt-test-user"
QUERY = "请定位当前工作台的两处异常节点"
ANSWER = "视图请求处理完毕。"
WINDOW = [1700000000000, 1700003600000]
BROWSER_REASON = "浏览器已更新视图，业务记录未变更"
RECEIPT_MARKER = "<workbench_view_receipt>"
TOOL_NAME = "workbench_view"


class ReceiptPlanner:
    def __init__(self, *, extra_iteration=False):
        self.calls = []
        self.extra_iteration = extra_iteration

    async def think_and_action_streaming(self, **kwargs):
        self.calls.append(deepcopy(kwargs))
        if len(self.calls) == 1:
            tool_use_id = "toolu_workbench_view"
            args = {"nodes": ["N1", "N2"], "note": "待核对"}
            assert TOOL_NAME in {schema.get("name") for schema in kwargs["tools"]}
            yield {
                "type": "tool_use",
                "data": {"tool_use_id": tool_use_id, "tool_name": TOOL_NAME, "input": args},
            }
            action = {"type": "TOOL_CALL", "tool": TOOL_NAME, "tool_call_id": tool_use_id, "args": args}
        elif self.extra_iteration and len(self.calls) == 2:
            action = {"type": "INTERNAL_COMPACTION"}
        else:
            action = {"type": "PLAIN_TEXT_REPLY", "answer": ANSWER}
        yield {"type": "action", "data": {"action": action}}


def make_runtime(tmp_path, monkeypatch, store, *, timeout, extra_iteration=False):
    from app.agent.context.context_builder import SimplifiedContextBuilder
    from app.agent.core.executor import ToolExecutor
    from app.agent.memory import session_memory
    from app.agent.memory.hybrid_manager import HybridMemoryManager
    from app.agent.runtime import agent_runtime, view_receipts
    from app.agent.runtime.steering import InMemorySteeringStore
    from app.agent.session import session_resolver
    from app.agent.tool_adapter import get_react_agent_tool_registry
    from app.services import context_trajectory
    from config.settings import settings

    monkeypatch.setattr(session_memory, "get_sessions_dir", lambda: tmp_path / "sessions")
    monkeypatch.setattr(session_resolver, "save_context_usage_for_mode", AsyncMock(return_value=False))
    trace_store = context_trajectory.ContextTrajectoryStore(tmp_path / "trace")
    monkeypatch.setattr(context_trajectory, "ContextTrajectoryStore", lambda: trace_store)
    monkeypatch.setattr(agent_runtime.steering_registry, "store", InMemorySteeringStore())
    monkeypatch.setattr(view_receipts.view_receipt_registry, "store", store)
    monkeypatch.setattr(settings, "workbench_view_receipt_timeout_seconds", timeout)

    memory = HybridMemoryManager(session_id=f"receipt-test-{uuid4().hex}")
    planner = ReceiptPlanner(extra_iteration=extra_iteration)
    executor = ToolExecutor(
        tool_registry={TOOL_NAME: get_react_agent_tool_registry()[TOOL_NAME]},
        memory_manager=memory,
        llm_planner=planner,
    )
    executor.runtime_metadata.update(
        authenticated_user_id=USER_ID,
        work_item={
            "workbench_id": "wb",
            "subject_id": "WO-1",
            "review_id": "review-1",
            "view": {
                "following": True,
                "instance": "a" * 32,
                "revision": 3,
                "version": "review-1:2:awaiting_review",
                "nodes": ["N1 | 1700000000000 | 开始", "N2 | 1700003600000 | 恢复"],
            },
        },
    )
    return agent_runtime.AgentRuntime(agent_runtime.AgentRuntimeConfig(
        memory_manager=memory,
        planner=planner,
        tool_executor=executor,
        context_builder=SimplifiedContextBuilder(llm_client=None, memory_manager=memory),
        extra_tool_names=[TOOL_NAME],
        max_iterations=4,
    ))


class ReceiptCatalog:
    def __init__(self, session_id):
        self.session_id = session_id

    async def require_write(self, session_id, user):
        assert (session_id, user.id) == (self.session_id, USER_ID)


async def submit_receipt(tool_event):
    from app.api.agent import WorkbenchViewReceiptRequest, submit_workbench_view_receipt
    from app.auth.models import CurrentUser

    command = tool_event["data"]["result"]["ui_command"]
    session_id = tool_event["session_id"]
    return await submit_workbench_view_receipt(
        session_id,
        WorkbenchViewReceiptRequest(
            request_id=command["request"],
            status="applied",
            instance=command["instance"],
            revision=command["revision"],
            version=command["version"],
            nodes=["N2"],
            window=WINDOW,
            note_shown=True,
            reason=BROWSER_REASON,
        ),
        CurrentUser(id=USER_ID, username=USER_ID, display_name=USER_ID),
        ReceiptCatalog(session_id),
    )


async def run_with_browser(runtime, *, on_command=None, on_receipt=None):
    events = []
    async with aclosing(runtime.run(QUERY)) as stream:
        async for event in stream:
            events.append(event)
            if event["type"] == "tool_result" and on_command:
                await on_command(event)
            if event["type"] == "workbench_view_receipt" and on_receipt:
                await on_receipt(event)
    return events


def _model_text(call):
    # These are the text-bearing inputs delivered to the Planner. Its `query`
    # parameter is also passed for bookkeeping and is not a second user message.
    assert call["user_content"] is None
    return call["user_conversation"] + json.dumps(call["conversation_history"], ensure_ascii=False)


def assert_receipt_loop(runtime, events, outcome, *, iterations=2):
    calls = runtime.planner.calls
    assert [call["iteration"] for call in calls] == list(range(1, iterations + 1))
    first_prompt = _model_text(calls[0])
    assert first_prompt.count(QUERY) == 1
    assert RECEIPT_MARKER not in first_prompt
    for call in calls[1:]:
        model_text = _model_text(call)
        assert model_text.count(QUERY) == 1
        assert model_text.count(RECEIPT_MARKER) == 1

    assert not [event for event in events if event["type"] in {"error", "fatal_error", "interrupted"}]
    tool_event, = [event for event in events if event["type"] == "tool_result"]
    assert tool_event["data"]["tool_name"] == TOOL_NAME
    assert tool_event["data"]["is_error"] is False
    result = tool_event["data"]["result"]
    assert result["data"]["receipt_expected"] is True
    command = result["ui_command"]
    assert command["type"] == TOOL_NAME
    assert command["nodes"] == ["N1", "N2"]
    request_id = command["request"]

    receipt, = [event for event in events if event["type"] == "workbench_view_receipt"]
    complete, = [event for event in events if event["type"] == "complete"]
    assert events.index(tool_event) < events.index(receipt) < events.index(complete)
    assert complete["data"]["answer"] == ANSWER
    assert complete["data"]["iterations"] == iterations
    assert {event["run_id"] for event in events} == {tool_event["run_id"]}
    assert {event["session_id"] for event in events} == {runtime.memory.session_id}
    expected = [{"request_id": request_id, "outcome": outcome}]
    assert receipt["data"]["resolved"] == (expected if outcome == "applied" else [])
    assert receipt["data"]["pending"] == (expected if outcome == "timeout" else [])

    # SessionMemory persists the receipt under its own turn type, while projecting
    # it as model-visible text immediately after the real tool exchange.
    turns = runtime.memory.session.conversation_history
    receipt_turn, = [turn for turn in turns if turn.type == "workbench_receipt"]
    assert [turn.content for turn in turns if turn.type == "user"] == [QUERY]
    prompt = _model_text(calls[1])
    assert f"请求 {request_id}：{outcome}" in prompt
    history_json = json.dumps(calls[1]["conversation_history"], ensure_ascii=False)
    assert json.dumps(receipt_turn.content, ensure_ascii=False)[1:-1] in history_json
    return tool_event, prompt


def assert_applied_prompt(prompt):
    assert "实际节点 ['N2']" in prompt
    assert f"时间窗 {WINDOW}" in prompt
    assert "草稿展示 是" in prompt
    assert BROWSER_REASON in prompt


@pytest.mark.asyncio
async def test_view_receipt_reaches_second_planner_call_in_same_run(tmp_path, monkeypatch):
    from app.agent.runtime.view_receipts import InMemoryViewReceiptStore

    runtime = make_runtime(tmp_path, monkeypatch, InMemoryViewReceiptStore(), timeout=2)
    acks = []

    async def browser(tool_event):
        assert len(runtime.planner.calls) == 1
        acks.append(await submit_receipt(tool_event))

    events = await asyncio.wait_for(run_with_browser(runtime, on_command=browser), timeout=10)
    tool_event, prompt = assert_receipt_loop(runtime, events, "applied")
    assert acks == [{
        "success": True,
        "request_id": tool_event["data"]["result"]["ui_command"]["request"],
        "session_id": tool_event["session_id"],
        "status": "applied",
        "business_object": "WO-1",
        "run_id": tool_event["run_id"],
    }]
    assert_applied_prompt(prompt)


@pytest.mark.asyncio
async def test_missing_view_receipt_times_out_and_run_continues_without_retry(tmp_path, monkeypatch):
    from fastapi import HTTPException

    from app.agent.runtime.view_receipts import InMemoryViewReceiptStore

    store = InMemoryViewReceiptStore()
    runtime = make_runtime(tmp_path, monkeypatch, store, timeout=0.03, extra_iteration=True)
    commands = []

    async def ignore_command(tool_event):
        commands.append(tool_event)

    async def verify_closed(receipt_event):
        request_id = receipt_event["data"]["pending"][0]["request_id"]
        assert (await store.get(request_id)).outcome == "timeout"
        # Even before run cleanup, a late acknowledgement cannot change the outcome.
        with pytest.raises(HTTPException) as late:
            await submit_receipt(commands[0])
        assert late.value.status_code == 409

    events = await asyncio.wait_for(
        run_with_browser(runtime, on_command=ignore_command, on_receipt=verify_closed), timeout=10
    )
    tool_event, prompt = assert_receipt_loop(runtime, events, "timeout", iterations=3)
    assert len(commands) == 1
    assert len([event for event in events if event["type"] == "tool_use"]) == 1
    assert "不得声称已定位" in prompt
    assert "不得自动重试同一命令" in prompt
    assert BROWSER_REASON not in prompt
    assert await store.get(tool_event["data"]["result"]["ui_command"]["request"]) is None


@pytest_asyncio.fixture
async def isolated_redis(tmp_path):
    binary = os.environ.get("PYTEST_REDIS_SERVER")
    if not binary:
        pytest.skip("set PYTEST_REDIS_SERVER to run the real Redis process test")
    assert Path(binary).is_absolute() and Path(binary).is_file()

    with socket.socket() as port_probe:
        port_probe.bind(("127.0.0.1", 0))
        port = port_probe.getsockname()[1]

    redis_dir = tmp_path / "redis"
    redis_dir.mkdir()
    password = uuid4().hex
    config = redis_dir / "redis.conf"
    config.write_text(
        f"bind 127.0.0.1\nport {port}\nrequirepass {password}\nsave \"\"\nappendonly no\n",
        encoding="ascii",
    )
    url = f"redis://:{password}@127.0.0.1:{port}/0"
    client = Redis.from_url(url, decode_responses=True, socket_connect_timeout=0.2, socket_timeout=1)
    log_path = redis_dir / "redis.log"
    with log_path.open("wb") as log:
        server = subprocess.Popen([binary, str(config)], cwd=redis_dir, stdout=log, stderr=log)
        try:
            for _ in range(100):
                assert server.poll() is None, log_path.read_text(errors="replace")
                try:
                    await client.ping()
                    break
                except (RedisConnectionError, RedisTimeoutError, OSError):
                    await asyncio.sleep(0.05)
            else:
                pytest.fail(f"isolated Redis did not start\n{log_path.read_text(errors='replace')}")
            assert (await client.info("server"))["process_id"] == server.pid
            yield url, client
        finally:
            await client.aclose()
            if server.poll() is None:
                server.terminate()
                try:
                    await asyncio.to_thread(server.wait, timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    await asyncio.to_thread(server.wait, timeout=5)


async def _submit_in_new_process(url, key_prefix, tool_event):
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-B", str(Path(__file__).resolve()),
        cwd=Path(__file__).resolve().parents[1],
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        payload = json.dumps({"url": url, "key_prefix": key_prefix, "tool_event": tool_event})
        stdout, stderr = await asyncio.wait_for(process.communicate(payload.encode()), timeout=40)
        assert process.returncode == 0, (stdout.decode(errors="replace"), stderr.decode(errors="replace"))
        result = json.loads(stdout.splitlines()[-1])
        assert result["pid"] == process.pid != os.getpid()
        return result["ack"]
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@pytest.mark.asyncio
async def test_real_redis_receipt_crosses_process_boundary_into_second_planner_call(
    tmp_path, monkeypatch, isolated_redis
):
    from app.agent.runtime.view_receipts import RedisViewReceiptStore

    url, client = isolated_redis
    key_prefix = f"test-receipt:{uuid4().hex}"
    store = RedisViewReceiptStore(client, key_prefix=key_prefix)
    runtime = make_runtime(tmp_path, monkeypatch, store, timeout=40)
    child = None

    async def browser(tool_event):
        nonlocal child
        assert child is None
        run_id = tool_event["run_id"]
        request_id = tool_event["data"]["result"]["ui_command"]["request"]
        assert await client.smembers(f"{key_prefix}:run:{run_id}") == {request_id}
        child = asyncio.create_task(_submit_in_new_process(url, key_prefix, tool_event))

    async def verify_consumed(receipt_event):
        resolved, = receipt_event["data"]["resolved"]
        request_id = resolved["request_id"]
        stored = await store.get(request_id)
        assert stored.outcome == "applied"
        assert await client.hget(f"{key_prefix}:req:{request_id}", "consumed") == "1"

    try:
        events = await asyncio.wait_for(
            run_with_browser(runtime, on_command=browser, on_receipt=verify_consumed), timeout=50
        )
        assert child is not None
        ack = await child
    finally:
        if child is not None and not child.done():
            child.cancel()
            await asyncio.gather(child, return_exceptions=True)

    tool_event, prompt = assert_receipt_loop(runtime, events, "applied")
    assert ack["success"] is True
    assert ack["status"] == "applied"
    assert ack["run_id"] == tool_event["run_id"]
    assert ack["session_id"] == tool_event["session_id"]
    assert ack["request_id"] == tool_event["data"]["result"]["ui_command"]["request"]
    assert_applied_prompt(prompt)
    assert await store.get(ack["request_id"]) is None
    assert not await client.exists(f"{key_prefix}:run:{ack['run_id']}")


async def _receipt_process_main():
    from app.agent.runtime.view_receipts import RedisViewReceiptStore, view_receipt_registry

    payload = json.load(sys.stdin)
    client = Redis.from_url(payload["url"], decode_responses=True, socket_connect_timeout=1, socket_timeout=2)
    view_receipt_registry.store = RedisViewReceiptStore(client, key_prefix=payload["key_prefix"])
    try:
        ack = await submit_receipt(payload["tool_event"])
    finally:
        await client.aclose()
    print(json.dumps({"pid": os.getpid(), "ack": ack}))


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import conftest  # noqa: F401  # Reuse the Windows fcntl shim in the fresh interpreter.

    asyncio.run(_receipt_process_main())
