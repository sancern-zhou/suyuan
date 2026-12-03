"""插件运行时：启用解析、工具注入、单工具超时与 ``publish`` 确认（设计 §4–§8、§21）。

启用即可见：工具集每轮按「项目默认 + 用户覆盖」组装，没有会话内激活态。
插件工具与助手同进程、同事件循环——插件是逻辑上独立的单元，不是微服务；
隔离靠加载期拒绝坏清单、单工具超时与执行器的错误捕获。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from redis.exceptions import RedisError
import structlog

from app.agent.plugins.loader import load_plugin_catalog
from app.agent.plugins.models import (
    HOST_TOOL_SCHEMA_TOTAL_CAP,
    PLUGIN_HOST_MODE,
    AvailablePlugin,
    EnabledPlugins,
    PluginCatalog,
    PluginRisk,
    schema_chars,
)

logger = structlog.get_logger(__name__)

# 旧版会话授权字段，仅用于清理历史元数据。Web 助手授权以 Redis 为准。
PUBLISH_GRANT_METADATA_KEY = "plugin_publish_grant"

@dataclass(frozen=True)
class EnablementResolution:
    """生效工具集、未满足的依赖与初始 schema 预算。"""

    enabled: EnabledPlugins
    auto_enabled: Tuple[str, ...] = ()  # 兼容旧的运行日志字段；依赖不会再自动启用。
    over_budget: Tuple[str, ...] = ()
    blocked_dependencies: Mapping[str, Tuple[str, ...]] = field(default_factory=dict)
    base_schema_chars: int = 0
    plugins_schema_chars: int = 0


def _tool_search_schema(host_mode: str) -> Dict[str, Any]:
    from app.tools.agent_tools.tool_search_tool import ToolSearchTool

    return ToolSearchTool(mode=host_mode).get_function_schema()


def host_initial_schema_budget(host_mode: str) -> Tuple[int, int]:
    """返回基础列表体积及插件首次引入 ToolSearch 的增量。"""
    from app.agent.prompts.tool_registry import (
        compute_deferred_tool_names,
        get_tools_by_mode,
        resolve_deferred_tool_config,
    )
    from app.agent.runtime.mode_capabilities import WEB_ASSISTANT_HIDDEN_TOOLS
    from app.agent.tool_adapter import apply_deferred_tool_stubs, get_tool_schemas

    hidden_tools = WEB_ASSISTANT_HIDDEN_TOOLS if host_mode == PLUGIN_HOST_MODE else frozenset()
    names = [name for name in get_tools_by_mode(host_mode) if name not in hidden_tools]
    config = resolve_deferred_tool_config(host_mode)
    deferred = compute_deferred_tool_names(host_mode, config) - hidden_tools if config else frozenset()
    schemas, _, _ = apply_deferred_tool_stubs(
        get_tool_schemas(mode=host_mode, allowed_tool_names=names), deferred_names=deferred
    )
    search_schema = _tool_search_schema(host_mode)
    if deferred:
        schemas.append(search_schema)
    return len(json.dumps(schemas, ensure_ascii=False, default=str)), (
        0 if deferred else schema_chars(search_schema) + 2
    )


def host_base_schema_chars(host_mode: str) -> int:
    """Web 助手在无插件且无历史发现时的初始基础 schema 列表体积。"""
    return host_initial_schema_budget(host_mode)[0]


def resolve_enabled_plugins(
    catalog: PluginCatalog,
    user_overrides: Optional[Mapping[str, bool]],
    *,
    host_schema_chars: int = 2,
    tool_search_extra_chars: Optional[int] = None,
) -> EnablementResolution:
    """依赖必须由项目默认或用户开关独立启用，预算按首个 schema 列表计算。

    目录按依赖在前排序；预算超限时从后向前移除，保留的插件不会失去依赖。
    """
    overrides = user_overrides or {}
    selected: List[AvailablePlugin] = []
    selected_ids: set[str] = set()
    blocked_dependencies: Dict[str, Tuple[str, ...]] = {}
    for plugin in catalog.plugins:
        override = overrides.get(plugin.id)
        requested = override if isinstance(override, bool) else plugin.base_enabled
        if not requested:
            continue
        blockers = tuple(dependency for dependency in plugin.requires if dependency not in selected_ids)
        if blockers:
            blocked_dependencies[plugin.id] = blockers
            continue
        selected.append(plugin)
        selected_ids.add(plugin.id)

    deferred_plugins = sum(bool(plugin.deferred) for plugin in selected)
    search_cost = tool_search_extra_chars
    if search_cost is None:
        search_cost = schema_chars(_tool_search_schema(PLUGIN_HOST_MODE)) + 2 if deferred_plugins else 0
    plugins_chars = sum(plugin.initial_schema_chars for plugin in selected)
    if deferred_plugins:
        plugins_chars += search_cost

    over_budget: List[str] = []
    while host_schema_chars + plugins_chars > HOST_TOOL_SCHEMA_TOTAL_CAP and selected:
        dropped = selected.pop()
        over_budget.append(dropped.id)
        plugins_chars -= dropped.initial_schema_chars
        if dropped.deferred:
            deferred_plugins -= 1
            if not deferred_plugins:
                plugins_chars -= search_cost
    if over_budget:
        logger.warning(
            "plugin_budget_exceeded",
            dropped=over_budget,
            total_chars=host_schema_chars + plugins_chars,
            cap=HOST_TOOL_SCHEMA_TOTAL_CAP,
        )

    resident: List[str] = []
    deferred: List[str] = []
    publish: List[str] = []
    timeouts: Dict[str, int] = {}
    plugin_by_tool: Dict[str, str] = {}
    for plugin in selected:
        for tool_name in (*plugin.resident, *plugin.deferred):
            plugin_by_tool[tool_name] = plugin.id
            timeouts[tool_name] = plugin.timeout_for(tool_name)
            (resident if tool_name in plugin.resident else deferred).append(tool_name)
        if plugin.risk is PluginRisk.PUBLISH:
            publish.extend(plugin.publish_tools)
    enabled = EnabledPlugins(
        plugins=tuple(selected),
        resident_tools=tuple(resident),
        deferred_tools=tuple(deferred),
        tool_timeouts=timeouts,
        plugin_by_tool=plugin_by_tool,
        publish_tools=tuple(publish),
        resident_schema_chars=sum(plugin.resident_schema_chars for plugin in selected),
    )
    return EnablementResolution(
        enabled=enabled,
        over_budget=tuple(over_budget),
        blocked_dependencies=blocked_dependencies,
        base_schema_chars=host_schema_chars,
        plugins_schema_chars=plugins_chars,
    )


def resolve_host_plugins(
    host_mode: str,
    user_overrides: Optional[Mapping[str, bool]],
    *,
    project_id: Optional[str] = None,
    entry_id: Optional[str] = None,
) -> Optional[EnablementResolution]:
    """宿主模式的插件启用解析；项目未开放插件机制或该模式不是宿主时返回 None。

    同步函数（读清单文件与注册表），在 async 代码里经 ``asyncio.to_thread`` 调用。
    ``entry_id`` 是助手入口预设：只收敛默认集合，不改变权限模型。
    """
    from config.settings import settings

    if host_mode != PLUGIN_HOST_MODE:
        return None
    catalog = load_plugin_catalog(project_id or settings.project_id)
    if host_mode not in catalog.host_modes:
        return None
    catalog = catalog.for_entry(entry_id)
    host_schema_chars, tool_search_extra_chars = host_initial_schema_budget(host_mode)
    return resolve_enabled_plugins(
        catalog,
        user_overrides,
        host_schema_chars=host_schema_chars,
        tool_search_extra_chars=tool_search_extra_chars,
    )


def _args_digest(args: Tuple[Any, ...], kwargs: Mapping[str, Any]) -> str:
    """工具参数摘要：用户确认的是「这一次调用的参数」，参数变了就要重新确认。"""
    payload = {
        "args": [repr(item) for item in args],
        "kwargs": {key: value for key, value in kwargs.items() if key != "__execution_context"},
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def _is_unattended(context: Any) -> bool:
    metadata = getattr(context, "runtime_metadata", None) or {}
    try:
        depth = int(metadata.get("agent_depth", 0) or 0)
    except (TypeError, ValueError):
        depth = 0
    return bool(metadata.get("scheduled_task")) or depth > 0


def _audit_plugin_blocked(context: Any, *, plugin_id: str, tool_name: str, cause: str) -> None:
    from app.agent.workflow.route_decisions import record_route_decision

    metadata = getattr(context, "runtime_metadata", None) or {}
    record_route_decision(
        session_id=getattr(context, "session_id", None),
        user_identifier=metadata.get("user_identifier"),
        parent_mode=metadata.get("mode"),
        target_modes=[plugin_id],
        reason_code="plugin_blocked",
        reason_values={"plugin": plugin_id, "tool": tool_name, "cause": cause},
    )


def build_publish_confirmation(
    plugin: AvailablePlugin, tool_name: str, digest: str, target: str = "",
) -> Dict[str, Any]:
    """``publish`` 工具的确认提问（复用 ask_user_question 的结构化提问通道）。

    ``approve_option_index`` 指向「同意执行」选项；交互解决端点据此落一次性授权，
    不依赖选项文案。
    """
    return {
        "success": True,
        "status": "awaiting_user",
        "data": {},
        "summary": "等待用户确认后执行",
        "metadata": {
            "schema_version": "v2.0",
            "interaction_required": {
                "kind": "structured_question",
                "title": "需要你的确认",
                "questions": [
                    {
                        "question": (
                            f"「{plugin.manifest.name}」插件请求执行 {tool_name}。"
                            f"{target}"
                            "该操作会改变外部系统或对外发送内容，是否执行？"
                        ),
                        "header": "发布确认",
                        "options": [
                            {"label": "取消", "description": "不执行这一次调用"},
                            {"label": "同意执行", "description": "执行这一次调用"},
                        ],
                        "multiSelect": False,
                    }
                ],
                "plugin_publish": {
                    "plugin": plugin.id,
                    "tool": tool_name,
                    "args_digest": digest,
                    "approve_option_index": 1,
                },
            },
        },
    }


def normalize_publish_descriptor(interaction: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """从工具结果的 ``interaction_required`` 里取出发布描述子；字段不全视为无效。"""
    raw = interaction.get("plugin_publish") if isinstance(interaction, Mapping) else None
    if not isinstance(raw, Mapping):
        return None
    descriptor = {key: raw.get(key) for key in ("plugin", "tool", "args_digest", "approve_option_index")}
    if not all(isinstance(descriptor[key], str) and descriptor[key] for key in ("plugin", "tool", "args_digest")):
        return None
    if not isinstance(descriptor["approve_option_index"], int) or isinstance(descriptor["approve_option_index"], bool):
        return None
    return descriptor


def build_publish_grant(pending: Mapping[str, Any], validated_answers: list) -> Optional[Dict[str, Any]]:
    """用户在确认提问里恰好选择了「同意执行」时返回一次性授权，否则 None。

    只认选项序号（``approve_option_index``），不依赖选项文案。
    """
    descriptor = normalize_publish_descriptor(pending)
    if descriptor is None or not validated_answers:
        return None
    answer = validated_answers[0]
    if not isinstance(answer, dict) or answer.get("custom"):
        return None
    if answer.get("selected") != [descriptor["approve_option_index"]]:
        return None
    return {
        "plugin": descriptor["plugin"],
        "tool": descriptor["tool"],
        "args_digest": descriptor["args_digest"],
    }


async def _publish_gate(
    executor: Any,
    context: Any,
    *,
    plugin: AvailablePlugin,
    tool_name: str,
    digest: str,
    target: str,
) -> Optional[Dict[str, Any]]:
    """返回非 None 表示不执行工具、改返回该观察。"""
    if context is None or _is_unattended(context):
        _audit_plugin_blocked(context, plugin_id=plugin.id, tool_name=tool_name, cause="unattended")
        return {
            "success": False,
            "status": "failed",
            "data": {},
            "summary": (
                f"{tool_name} 属于对外发布类操作，需要用户确认后才能执行；"
                "无人值守任务不能执行，请在结果中说明需要用户确认的事项。"
            ),
        }
    if getattr(executor, "web_assistant_interactive", False) is not True:
        _audit_plugin_blocked(context, plugin_id=plugin.id, tool_name=tool_name, cause="entry_unsupported")
        return {
            "success": False,
            "status": "failed",
            "data": {},
            "summary": (
                f"{tool_name} 属于对外发布类操作，需要用户确认后才能执行；"
                "当前入口不支持发布确认，请告知用户改在网页端对话中完成。"
            ),
        }
    grant = getattr(executor, "plugin_publish_grant", None)
    consume = grant.get("consume") if isinstance(grant, dict) else None
    if callable(consume):
        try:
            if await consume(plugin.id, tool_name, digest):
                executor.plugin_publish_grant = None
                return None
        except RedisError:
            _audit_plugin_blocked(context, plugin_id=plugin.id, tool_name=tool_name, cause="store_unavailable")
            return {"success": False, "status": "failed", "data": {},
                    "summary": "发布确认服务暂不可用，本次未发布。"}
    _audit_plugin_blocked(
        context, plugin_id=plugin.id, tool_name=tool_name, cause="awaiting_confirmation"
    )
    return build_publish_confirmation(plugin, tool_name, digest, target)


def wrap_plugin_tool(
    inner: Callable[..., Any],
    *,
    tool_name: str,
    plugin: AvailablePlugin,
    executor: Any,
) -> Callable[..., Any]:
    """给插件工具实例包上单工具超时与 publish 确认。

    约束：包装器不持有跨运行状态（每次运行重新包装），执行上下文原样透传；
    ``is_read_only`` 等并发语义属性从原实例复制，流式执行器的并发判定不受影响。
    """
    timeout = plugin.timeout_for(tool_name)
    publish = tool_name in plugin.publish_tools

    async def plugin_tool(*args: Any, **kwargs: Any) -> Any:
        context = kwargs.get("__execution_context")
        if publish:
            report_id = kwargs.get("report_id") if tool_name == "publish_report" else None
            target = f"报告编号：{report_id[:160]}。" if isinstance(report_id, str) else ""
            gate = await _publish_gate(
                executor,
                context,
                plugin=plugin,
                tool_name=tool_name,
                digest=_args_digest(args, kwargs),
                target=target,
            )
            if gate is not None:
                return gate

        logger.info("assistant_plugin_tool_started", plugin=plugin.id, tool=tool_name,
                    session_id=getattr(context, "session_id", None))
        outcome: Dict[str, bool] = {"inner_raised": False}

        async def guarded() -> Any:
            try:
                return await inner(*args, **kwargs)
            except asyncio.CancelledError:
                raise
            except BaseException:
                outcome["inner_raised"] = True
                raise

        try:
            result = await asyncio.wait_for(guarded(), timeout=timeout)
        except asyncio.TimeoutError:
            if outcome["inner_raised"]:
                raise  # 工具自己抛出的超时，交执行器按工具错误处理
            logger.warning("plugin_tool_timeout", plugin=plugin.id, tool=tool_name, timeout=timeout)
            return {
                "success": False,
                "error": "tool_timeout",
                "plugin": plugin.id,
                "summary": (
                    f"工具 {tool_name} 超过 {timeout} 秒未返回，本次调用已终止；"
                    "可缩小查询范围或拆分任务后重试。"
                ),
            }
        if isinstance(result, dict):
            result = {**result, "plugin": plugin.id}
        return result

    plugin_tool.__name__ = tool_name
    plugin_tool.__qualname__ = f"plugin_tool[{plugin.id}.{tool_name}]"
    plugin_tool.__doc__ = getattr(inner, "__doc__", None)
    for attribute in ("is_read_only", "concurrency_policy"):
        if hasattr(inner, attribute):
            setattr(plugin_tool, attribute, getattr(inner, attribute))
    plugin_tool.plugin_id = plugin.id
    return plugin_tool


def inject_plugin_tools(executor: Any, enabled: EnabledPlugins) -> EnabledPlugins:
    """把已启用插件的工具实例从全量注册表复制进本轮执行注册表。

    实例共享、逐次调用注入执行上下文；注册表缺项的工具有告警地剔除，
    不留悬空工具名（否则模型看得见、调不到）。
    """
    source = getattr(executor, "delegation_tool_registry", None) or {}
    injected: List[str] = []
    for tool_name in (*enabled.resident_tools, *enabled.deferred_tools):
        inner = source.get(tool_name)
        if inner is None:
            logger.warning(
                "plugin_tool_not_injectable",
                plugin=enabled.plugin_id_for(tool_name),
                tool=tool_name,
            )
            continue
        plugin = next(item for item in enabled.plugins if item.id == enabled.plugin_id_for(tool_name))
        executor.tool_registry[tool_name] = wrap_plugin_tool(
            inner, tool_name=tool_name, plugin=plugin, executor=executor
        )
        injected.append(tool_name)
    effective = enabled.restricted_to(injected)
    executor.plugin_tools = effective if effective.resident_tools or effective.deferred_tools else None
    return effective
