import json

import pytest

from app.agent.runtime.steering import RedisSteeringStore, SteeringRegistry


class FakeRedis:
    """Small shared Redis script harness for steering registry contract tests."""

    def __init__(self, *, unavailable: bool = False):
        self.unavailable = unavailable
        self.hashes = {}
        self.lists = {}

    async def eval(self, script, numkeys, *args):
        if self.unavailable:
            raise ConnectionError("redis unavailable")

        keys = list(args[:numkeys])
        argv = list(args[numkeys:])
        # Script name is the token after the leading "--" comment marker; the
        # first line may carry trailing annotations (e.g. Redis 3.x HSET note).
        marker = script.splitlines()[0].split()[1]

        if marker == "steering:register":
            active_key, queue_key = keys
            run_id, mode, _ttl, steerable = argv
            if steerable != "1":
                self.hashes.pop(active_key, None)
                self.lists.pop(queue_key, None)
                return 0
            self.hashes[active_key] = {
                "run_id": run_id,
                "mode": mode,
                "status": "accepting",
            }
            self.lists.pop(queue_key, None)
            return 1

        if marker == "steering:add":
            active_key, queue_key = keys
            active = self.hashes.get(active_key)
            if not active or active.get("status") != "accepting":
                return 0
            self.lists.setdefault(queue_key, []).append(argv[0])
            return 1

        if marker == "steering:drain":
            active_key, queue_key = keys
            active = self.hashes.get(active_key)
            if not active or active.get("run_id") != argv[0]:
                return []
            return self.lists.pop(queue_key, [])

        if marker == "steering:begin_completion":
            active_key, queue_key = keys
            active = self.hashes.get(active_key)
            if not active or active.get("run_id") != argv[0]:
                return ["missing"]
            items = self.lists.pop(queue_key, [])
            if items:
                return ["drained", *items]
            active["status"] = "closing"
            return ["closing"]

        if marker == "steering:mark_closing":
            active_key = keys[0]
            active = self.hashes.get(active_key)
            if not active or active.get("run_id") != argv[0]:
                return 0
            active["status"] = "closing"
            return 1

        if marker == "steering:close_and_drain":
            active_key, queue_key = keys
            active = self.hashes.get(active_key)
            if not active or active.get("run_id") != argv[0]:
                return []
            active["status"] = "closing"
            return self.lists.pop(queue_key, [])

        if marker == "steering:unregister":
            active_key, queue_key = keys
            active = self.hashes.get(active_key)
            if not active or active.get("run_id") != argv[0]:
                return 0
            self.hashes.pop(active_key, None)
            self.lists.pop(queue_key, None)
            return 1

        if marker == "steering:is_active":
            active = self.hashes.get(keys[0])
            if not active:
                return []
            return [active["run_id"], active["mode"], active["status"]]

        raise AssertionError(f"unknown script marker: {marker}")

    async def aclose(self):
        return None


@pytest.mark.asyncio
async def test_accepts_and_drains_steering_for_active_assistant_run():
    registry = SteeringRegistry()
    await registry.register("session-1", "run-1", "assistant")

    accepted = await registry.add_input("session-1", "请改成表格")
    drained = await registry.drain("session-1", "run-1")

    assert accepted is True
    assert [item.content for item in drained] == ["请改成表格"]
    assert await registry.drain("session-1", "run-1") == []


@pytest.mark.asyncio
async def test_preserves_client_steering_input_id_through_queue():
    registry = SteeringRegistry()
    await registry.register("session-1", "run-1", "assistant")

    assert await registry.add_input(
        "session-1",
        "请改成表格",
        input_id="client-steer-1",
    ) is True

    [item] = await registry.drain("session-1", "run-1")
    assert item.input_id == "client-steer-1"


@pytest.mark.asyncio
async def test_rejects_steering_when_run_is_not_active_or_not_steerable():
    registry = SteeringRegistry()
    await registry.register("session-1", "run-1", "query")

    assert await registry.add_input("session-1", "补充条件") is False
    assert await registry.add_input("missing-session", "补充条件") is False
    assert await registry.drain("session-1", "run-1") == []


@pytest.mark.asyncio
async def test_redis_store_shares_active_run_and_fifo_queue_across_registry_instances():
    redis = FakeRedis()
    first_worker = SteeringRegistry(
        store=RedisSteeringStore(redis, key_prefix="test-steering", ttl_seconds=60)
    )
    second_worker = SteeringRegistry(
        store=RedisSteeringStore(redis, key_prefix="test-steering", ttl_seconds=60)
    )

    assert await first_worker.register("session/shared", "run-1", "assistant") is True
    assert await second_worker.add_input("session/shared", "重复") is True
    assert await second_worker.add_input("session/shared", "重复") is True

    drained = await first_worker.drain("session/shared", "run-1")

    assert [item.content for item in drained] == ["重复", "重复"]
    assert all(json.loads(item.to_json())["input_id"] for item in drained)


@pytest.mark.asyncio
async def test_begin_completion_atomically_closes_empty_run_and_rejects_late_input():
    redis = FakeRedis()
    registry = SteeringRegistry(
        store=RedisSteeringStore(redis, key_prefix="test-steering", ttl_seconds=60)
    )
    await registry.register("session-1", "run-1", "assistant")
    await registry.add_input("session-1", "先应用我")

    drained = await registry.begin_completion("session-1", "run-1")
    assert [item.content for item in drained] == ["先应用我"]
    assert await registry.add_input("session-1", "仍可进入下一轮") is True
    assert [item.content for item in await registry.begin_completion("session-1", "run-1")] == [
        "仍可进入下一轮"
    ]

    assert await registry.begin_completion("session-1", "run-1") == []
    assert await registry.add_input("session-1", "太晚了") is False


@pytest.mark.asyncio
async def test_unregister_from_old_run_does_not_remove_new_run_registration():
    redis = FakeRedis()
    registry = SteeringRegistry(
        store=RedisSteeringStore(redis, key_prefix="test-steering", ttl_seconds=60)
    )
    assert await registry.register("session-1", "run-old", "assistant") is True
    await registry.register("session-1", "run-new", "assistant")

    await registry.unregister("session-1", "run-old")

    assert await registry.add_input("session-1", "发给新任务") is True
    assert [item.content for item in await registry.drain("session-1", "run-new")] == ["发给新任务"]


@pytest.mark.asyncio
async def test_redis_failure_degrades_to_not_accepted_without_raising():
    registry = SteeringRegistry(
        store=RedisSteeringStore(
            FakeRedis(unavailable=True),
            key_prefix="test-steering",
            ttl_seconds=60,
        )
    )

    assert await registry.register("session-1", "run-1", "assistant") is False
    assert await registry.add_input("session-1", "转为排队") is False
    assert await registry.drain("session-1", "run-1") == []
    assert await registry.begin_completion("session-1", "run-1") == []


@pytest.mark.asyncio
async def test_non_steerable_run_clears_stale_redis_registration_for_session():
    redis = FakeRedis()
    registry = SteeringRegistry(
        store=RedisSteeringStore(redis, key_prefix="test-steering", ttl_seconds=60)
    )
    assert await registry.register("session-1", "run-old", "assistant") is True

    assert await registry.register("session-1", "run-query", "query") is False
    assert await registry.add_input("session-1", "不应发给旧任务") is False


@pytest.mark.asyncio
async def test_abnormal_close_atomically_drains_already_accepted_inputs():
    redis = FakeRedis()
    registry = SteeringRegistry(
        store=RedisSteeringStore(redis, key_prefix="test-steering", ttl_seconds=60)
    )
    await registry.register("session-1", "run-1", "assistant")
    await registry.add_input("session-1", "终止前已接受")

    deferred = await registry.close_and_drain("session-1", "run-1")

    assert [item.content for item in deferred] == ["终止前已接受"]
    assert await registry.add_input("session-1", "终止后到达") is False


def test_project_steerable_modes_extend_shared_defaults(monkeypatch):
    import app.agent.runtime.steering as steering

    monkeypatch.setattr(steering, "_project_steerable_modes", lambda: {"jiangsu_review_chat"})
    assert steering.is_steerable_mode("assistant") is True
    assert steering.is_steerable_mode("jiangsu_review_chat") is True
    assert steering.is_steerable_mode("query") is False


def test_steering_input_roundtrip_preserves_target_snapshot():
    from app.agent.runtime.steering import SteeringInput

    original = SteeringInput(
        content="现场正在洒水",
        work_item={"subject_id": "WO-1", "review_id": "review-1"},
    )
    restored = SteeringInput.from_json(original.to_json())
    assert restored.work_item == original.work_item
    assert restored.input_id == original.input_id


def test_target_reason_matrix():
    from app.agent.runtime.agent_runtime import AgentRuntime

    current = {
        "subject_id": "WO-1",
        "review_id": "review-1",
        "view": {"instance": "a" * 32, "version": "review-1:2:awaiting_review"},
    }
    same = type("Item", (), {"work_item": {
        "subject_id": "WO-1", "review_id": "review-1",
        "view": {"instance": "a" * 32, "version": "review-1:2:awaiting_review"},
    }})()
    assert AgentRuntime._steering_target_reason(same, current) == ""

    other = type("Item", (), {"work_item": {"subject_id": "WO-2"}})()
    assert AgentRuntime._steering_target_reason(other, current) == "subject_changed"

    old_review = type("Item", (), {"work_item": {
        "subject_id": "WO-1", "review_id": "review-0",
    }})()
    assert AgentRuntime._steering_target_reason(old_review, current) == "review_changed"

    old_version = type("Item", (), {"work_item": {
        "subject_id": "WO-1",
        "view": {"instance": "a" * 32, "version": "review-1:1:awaiting_review"},
    }})()
    assert AgentRuntime._steering_target_reason(old_version, current) == "review_version_changed"


@pytest.mark.asyncio
async def test_runtime_rejects_steering_for_another_work_item(monkeypatch):
    from app.agent.runtime import agent_runtime as runtime_module
    import app.agent.runtime.steering as steering
    from app.agent.runtime.agent_runtime import AgentRuntime, AgentRuntimeConfig
    from app.agent.runtime.steering import InMemorySteeringStore
    from app.agent.runtime.types import RunState

    class FakeSession:
        def __init__(self):
            self.messages = []

        def add_user_message(self, content):
            self.messages.append(content)

        def add_assistant_message(self, content, **_kwargs):
            self.messages.append(content)

    class FakeMemory:
        session_id = "session-steer-target"

        def __init__(self):
            self.session = FakeSession()

        def add_iteration(self, **_kwargs):
            return None

    class FakeExecutor:
        runtime_metadata = {
            "work_item": {"subject_id": "WO-B", "review_id": "review-B"}
        }

    memory = FakeMemory()
    runtime = AgentRuntime(AgentRuntimeConfig(
        memory_manager=memory, planner=object(), tool_executor=FakeExecutor(),
        context_builder=object(),
    ))
    registry = steering.SteeringRegistry(store=InMemorySteeringStore())
    monkeypatch.setattr(runtime_module, "steering_registry", registry)
    state = RunState(
        session_id=memory.session_id, user_query="补充", mode="assistant",
        run_id="run-steer-target",
    )
    await registry.register(state.session_id, state.run_id, state.mode)
    await registry.add_input(
        state.session_id, "A 的补充", work_item={"subject_id": "WO-A"}
    )

    events = [event async for event in runtime._apply_steering_inputs(state)]

    assert [event["type"] for event in events] == ["steering_rejected"]
    assert events[0]["data"]["inputs"][0]["reason"] == "subject_changed"
    assert memory.session.messages == []
    assert await registry.drain(state.session_id, state.run_id) == []
