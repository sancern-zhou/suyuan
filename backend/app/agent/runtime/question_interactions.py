"""Redis handoff between a paused runtime and the authenticated answer endpoint."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import redis.asyncio as redis

from config.settings import settings


SAME_RUN = "same_run"
# Keep a short tombstone after the answer deadline so expiry/duplicate races
# can be distinguished from an unknown interaction. Redis PTTL is the clock.
_RETENTION_MS = 60_000


class QuestionInteractionUnavailable(RuntimeError):
    """The active run could not complete its question handoff."""


class QuestionTargetStale(ValueError):
    """The review is no longer the business item/version attached to the run."""


async def bind_question_target(work_item: dict[str, Any]) -> dict[str, Any]:
    """Project a compact binding and verify review-backed items against storage."""
    target = {
        key: work_item[key]
        for key in ("workbench_id", "kind", "subject_id", "review_id", "review_version")
        if work_item.get(key) is not None
    }
    if view := work_item.get("view"):
        target["view"] = {key: view[key] for key in ("instance", "version", "revision")}
    if review_id := target.get("review_id"):
        from app.services.task_review import load_review

        try:
            record = await asyncio.to_thread(load_review, review_id)
        except ValueError as exc:
            raise QuestionTargetStale("interaction_review_changed") from exc
        if not record or record.get("subject_id") != target["subject_id"]:
            raise QuestionTargetStale("interaction_review_changed")
        # The opaque page version cannot prove which review the user saw.
        if target.get("review_version") != record["version"]:
            raise QuestionTargetStale("interaction_review_changed")
    return target


def new_question_interaction(
    interaction: dict[str, Any], work_item: dict[str, Any], *, timeout_seconds: int,
) -> dict[str, Any]:
    return {
        "kind": "structured_question",
        "title": interaction.get("title") or "需要你的选择",
        "questions": interaction["questions"],
        "interaction_id": f"interaction_{uuid4().hex}",
        "continuation": SAME_RUN,
        "work_item": work_item,
        "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=timeout_seconds)).isoformat(),
    }


def question_target_matches(expected: dict[str, Any], current: dict[str, Any]) -> bool:
    """Match the business item and page version, rejecting older selections."""
    identity = ("workbench_id", "kind", "subject_id", "review_id", "review_version")
    if any(expected.get(key) != current.get(key) for key in identity):
        return False
    expected_view = expected.get("view")
    if expected_view is None:
        return True
    current_view = current.get("view")
    if current_view is None:
        return False
    return (
        expected_view.get("instance") == current_view.get("instance")
        and expected_view.get("version") == current_view.get("version")
        and current_view.get("revision", 0) >= expected_view.get("revision", 0)
    )


class RedisQuestionInteractionStore:
    """One short-lived hash per interaction. All state changes are atomic."""

    _RUN_IS_ACTIVE = """
local function run_is_active(run_id)
  return redis.call('HGET', KEYS[2], 'run_id') == run_id
     and redis.call('HGET', KEYS[2], 'status') == 'running'
end
"""
    REGISTER = "-- question_interaction:register\n" + _RUN_IS_ACTIVE + """
if not run_is_active(ARGV[3]) or redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
redis.call('HSET', KEYS[1], 'user_id', ARGV[1])
redis.call('HSET', KEYS[1], 'session_id', ARGV[2])
redis.call('HSET', KEYS[1], 'run_id', ARGV[3])
redis.call('HSET', KEYS[1], 'question', ARGV[4])
redis.call('HSET', KEYS[1], 'status', 'pending')
redis.call('PEXPIRE', KEYS[1], ARGV[5])
return 1
"""
    RESOLVE = "-- question_interaction:resolve\n" + _RUN_IS_ACTIVE + """
if redis.call('HGET', KEYS[1], 'user_id') ~= ARGV[1]
    or redis.call('HGET', KEYS[1], 'session_id') ~= ARGV[2] then return 'missing' end
if redis.call('HGET', KEYS[1], 'run_id') ~= ARGV[3]
    or redis.call('HGET', KEYS[1], 'question') ~= ARGV[4] then return 'stale' end
local status = redis.call('HGET', KEYS[1], 'status')
if status ~= 'pending' then return status end
if not run_is_active(ARGV[3]) then return 'inactive' end
if redis.call('PTTL', KEYS[1]) <= tonumber(ARGV[6]) then return 'expired' end
redis.call('HSET', KEYS[1], 'resolution', ARGV[5])
redis.call('HSET', KEYS[1], 'status', 'answered')
return 'accepted'
"""
    CLOSE = """-- question_interaction:close
local status = redis.call('HGET', KEYS[1], 'status')
if not status then return {'missing'} end
if status == 'pending' then
  if ARGV[1] == 'expired' and redis.call('PTTL', KEYS[1]) > tonumber(ARGV[2]) then
    return {'pending'}
  end
  redis.call('HSET', KEYS[1], 'status', ARGV[1])
  return {ARGV[1]}
end
return {status, redis.call('HGET', KEYS[1], 'resolution') or ''}
"""

    def __init__(self, client: Any, *, key_prefix: str, cancellation_key_prefix: str) -> None:
        self.redis = client
        self.key_prefix = key_prefix
        self.cancellation_key_prefix = cancellation_key_prefix

    def _key(self, interaction_id: str) -> str:
        return f"{self.key_prefix}:{interaction_id}"

    def _cancellation_key(self, session_id: str) -> str:
        return f"{self.cancellation_key_prefix}:state:{session_id}"

    async def register(
        self, question: dict[str, Any], *, user_id: str, session_id: str, run_id: str,
        timeout_seconds: int,
    ) -> bool:
        return bool(await self.redis.eval(
            self.REGISTER, 2, self._key(question["interaction_id"]), self._cancellation_key(session_id),
            user_id, session_id, run_id, json.dumps(question, ensure_ascii=False),
            timeout_seconds * 1000 + _RETENTION_MS,
        ))

    async def get(self, interaction_id: str) -> dict[str, str]:
        return await self.redis.hgetall(self._key(interaction_id))

    async def resolve(
        self, interaction_id: str, *, user_id: str, session_id: str, run_id: str,
        registered_question: str, resolution: dict[str, Any],
    ) -> str:
        return await self.redis.eval(
            self.RESOLVE, 2, self._key(interaction_id), self._cancellation_key(session_id),
            user_id, session_id, run_id, registered_question,
            json.dumps(resolution, ensure_ascii=False), _RETENTION_MS,
        )

    async def close(self, interaction_id: str, *, status: str) -> tuple[str, dict[str, Any]]:
        outcome, *data = await self.redis.eval(
            self.CLOSE, 1, self._key(interaction_id), status, _RETENTION_MS,
        )
        return outcome, json.loads(data[0]) if data and data[0] else {}

    async def wait(self, interaction_id: str, *, cancel_event: asyncio.Event | None) -> dict[str, Any]:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                await self.close(interaction_id, status="cancelled")
                return {"status": "cancelled"}
            status, resolution = await self.close(interaction_id, status="expired")
            if status == "answered":
                return resolution
            if status != "pending":
                return {"status": "expired" if status == "missing" else status}
            await asyncio.sleep(0.25)


question_interaction_store = RedisQuestionInteractionStore(
    redis.Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=5),
    key_prefix=f"{settings.agent_steering_redis_prefix}:question",
    cancellation_key_prefix=f"{settings.agent_steering_redis_prefix}:cancellation",
)
