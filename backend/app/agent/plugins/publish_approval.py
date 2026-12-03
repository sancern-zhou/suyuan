"""Cross-worker approval state for interactive Web assistant publishing."""

import hashlib
import json

from redis.exceptions import RedisError


class PublishApprovalStore:
    TTL_SECONDS = 900
    # Keep the terminal state until the original deadline. A duplicate approval
    # request cannot recreate a consumed grant or extend its lifetime.
    _TRANSITION = """
    local current = redis.call('GET', KEYS[1])
    if not current then return -1 end
    if current ~= ARGV[1] then return 0 end
    local ttl = redis.call('PTTL', KEYS[1])
    if ttl <= 0 then return -1 end
    redis.call('PSETEX', KEYS[1], ttl, ARGV[2])
    return 1
    """

    def __init__(self, redis, *, project_id: str, user_id: str, session_id: str, interaction_id: str):
        self.redis = redis
        scope = json.dumps([project_id, user_id, session_id, interaction_id], ensure_ascii=False)
        self.key = f"suyuan:plugin-publish:{hashlib.sha256(scope.encode()).hexdigest()}"

    @staticmethod
    def _value(state: str, plugin: str, tool: str, digest: str) -> str:
        return json.dumps([state, plugin, tool, digest], ensure_ascii=False)

    async def register(self, plugin: str, tool: str, digest: str) -> bool:
        if self.redis is None:
            raise RedisError("publish confirmation store unavailable")
        return bool(await self.redis.set(
            self.key, self._value("pending", plugin, tool, digest), ex=self.TTL_SECONDS, nx=True,
        ))

    async def _transition(self, source: str, target: str, plugin: str, tool: str, digest: str) -> int:
        if self.redis is None:
            raise RedisError("publish confirmation store unavailable")
        return int(await self.redis.eval(
            self._TRANSITION, 1, self.key,
            self._value(source, plugin, tool, digest), self._value(target, plugin, tool, digest),
        ))

    async def resolve(self, plugin: str, tool: str, digest: str, *, approved: bool) -> bool:
        result = await self._transition("pending", "approved" if approved else "rejected", plugin, tool, digest)
        # Expired cards can be dismissed. A competing decision cannot overwrite one already made.
        return result == 1 or (result == -1 and not approved)

    async def consume(self, plugin: str, tool: str, digest: str) -> bool:
        return await self._transition("approved", "consumed", plugin, tool, digest) == 1
