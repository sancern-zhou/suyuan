"""Authenticated personal context for the shared assistant runtime."""

from contextlib import contextmanager
from hashlib import sha256

from app.social.assistant_request import begin_assistant_request, end_assistant_request


def web_assistant_recipient(owner):
    if not owner or owner == "system":
        raise PermissionError("无法确认当前用户")
    return "web:account:" + sha256(owner.encode()).hexdigest()


def web_assistant_memory_id(user):
    """当前用户的助手身份标识：文件系统安全、抗碰撞；不信任客户端传入的 user_id。

    记忆、个人文档与用户偏好（含插件启用开关）都以此键归属。
    """
    from app.auth.identity_matching import primary_owner_id

    owner = primary_owner_id(user.id)
    source = "company" if owner != user.id or user.auth_source == "company" else user.auth_source
    return "web:" + sha256(f"{source}\0{owner}".encode()).hexdigest()


def web_assistant_context(user):
    return assistant_personal_context(web_assistant_memory_id(user))


def web_assistant_memory_id(user) -> str:
    """服务端身份派生的助手记忆 ID；插件开关等用户偏好按此隔离存储。"""
    from app.auth.identity_matching import primary_owner_id

    owner = primary_owner_id(user.id)
    source = "company" if owner != user.id or user.auth_source == "company" else user.auth_source
    return "web:" + sha256(f"{source}\0{owner}".encode()).hexdigest()


def assistant_personal_context(memory_id):
    """Bind a server-resolved identity to its isolated assistant session store.

    助手定位为环境监测分析与运维管理智能体，不保留人格与个人档案：这里不再加载
    soul.md / USER.md。``assistant_user_preferences`` 只承载用户级开关（如插件启用）。
    """
    from app.agent.memory.memory_store import ImprovedMemoryStore
    from app.social.user_preferences import UserPreferences

    manager = UserPreferences(memory_id)
    return {
        "user_identifier": memory_id,
        "assistant_memory_store": ImprovedMemoryStore(user_id=memory_id, mode="assistant"),
        "assistant_user_preferences": manager.get_preferences() or {},
    }


@contextmanager
def web_assistant_request(session_id, user, message, request_id):
    token = begin_assistant_request(
        session_id, message, request_id, delivery_user_id=web_assistant_recipient(user.id)
    )
    try:
        yield
    finally:
        end_assistant_request(token)
