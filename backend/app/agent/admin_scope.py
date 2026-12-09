"""管理员专属工具与技能的项目级访问控制。

项目清单 `backend.admin_only_tools` / `backend.admin_only_skills` 声明后，这些
工具不进非管理员的工具 schema、模式工具名单与 tool_search 候选，技能从目录公告、
`list_skills` 与 `view_skill` 中剔除；执行层按运行时认证身份再硬校验一次，因此
提示词引导、子 Agent 委派、DAG 节点与自定义会话都绕不过。

身份来源只有一处可信：服务端认证中间件把 `CurrentUser.is_admin` 写进
`runtime_metadata["authenticated_is_admin"]`，executor 原样复制到
`ExecutionContext.runtime_metadata`，子 Agent/DAG 节点继承同一份元数据。
客户端请求体永远不能设置该键——api 层重构 `runtime_metadata`，不接受客户端
透传的认证字段。

缺省（项目未声明）时 `admin_only_tools()` 与 `admin_only_skills()` 都返回空集，
所有过滤函数立即短路，其它项目行为逐字节不变。
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any, Iterable

import structlog

logger = structlog.get_logger()

ADMIN_FLAG_KEY = "authenticated_is_admin"
# 拒绝语统一在此，schema 层不暴露该工具时模型不会调用，只有被外部注入
# 工具名（自定义会话、旧会话回放）时才走这条错误。
DENIED_SUMMARY = "该能力仅对管理员开放，当前账号无权使用。"


@lru_cache(maxsize=8)
def _project_admin_scope(project_id: str) -> tuple[frozenset[str], frozenset[str]]:
    """读取项目清单的管理员专属集合；清单异常时不放宽（fail closed）。"""
    from app.project_config.loader import ProjectConfigError, load_project_context

    try:
        manifest = load_project_context(project_id).manifest
    except ProjectConfigError:
        # 清单损坏不能静默退回"无限制"，否则管理员专属就形同虚设。
        raise
    except Exception:
        logger.warning("admin_scope_manifest_unavailable", project_id=project_id)
        return frozenset(), frozenset()
    backend = manifest.backend
    return (
        frozenset(backend.admin_only_tools or ()),
        frozenset(backend.admin_only_skills or ()),
    )


def _active_project_id() -> str:
    from config.settings import settings

    return settings.project_id


def admin_only_tools(project_id: str | None = None) -> frozenset[str]:
    """当前项目声明为仅管理员的工具名集合。"""
    tools, _ = _project_admin_scope(project_id or _active_project_id())
    return tools


def admin_only_skills(project_id: str | None = None) -> frozenset[str]:
    """当前项目声明为仅管理员可读的技能 id 集合。"""
    _, skills = _project_admin_scope(project_id or _active_project_id())
    return skills


def is_admin_runtime(runtime_metadata: Any) -> bool:
    """运行时是否带管理员身份。只认服务端写入的布尔真值。"""
    if not isinstance(runtime_metadata, dict):
        return False
    return runtime_metadata.get(ADMIN_FLAG_KEY) is True


def is_admin_context(context: Any) -> bool:
    """从 ExecutionContext 判定管理员身份（工具执行层使用）。"""
    if context is None:
        return False
    return is_admin_runtime(getattr(context, "runtime_metadata", None))


def restricted_tools_for_admin(is_admin: bool, project_id: str | None = None) -> frozenset[str]:
    """管理员无需裁剪，返回空集；非管理员返回项目声明的受限工具集。"""
    if is_admin:
        return frozenset()
    return admin_only_tools(project_id)


def restricted_skills_for_admin(is_admin: bool, project_id: str | None = None) -> frozenset[str]:
    if is_admin:
        return frozenset()
    return admin_only_skills(project_id)


def filter_tool_names(names: Iterable[str], hidden: frozenset[str]) -> list[str]:
    """按管理员裁剪集过滤工具名列表，保持原顺序且去重。"""
    if not hidden:
        return list(dict.fromkeys(names))
    return [name for name in dict.fromkeys(names) if name not in hidden]


def denied_tool_result(tool_name: str) -> dict[str, Any]:
    """执行层拒绝结果：与工具常规失败同形，模型据此停止重试并如实告知用户。"""
    logger.warning("admin_only_tool_denied", tool=tool_name)
    return {
        "success": False,
        "error": f"tool_admin_only: {tool_name}",
        "summary": DENIED_SUMMARY,
        "admin_only": True,
    }


def reset_admin_scope_cache() -> None:
    """测试与配置热更新用：清空清单缓存。"""
    _project_admin_scope.cache_clear()
