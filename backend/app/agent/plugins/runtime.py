"""插件运行时：启用解析、工具注入、单工具超时与 ``publish`` 确认（设计 §4–§8、§21）。

启用即可见：工具集每轮按「项目默认 + 用户覆盖」组装，没有会话内激活态。
插件工具与助手同进程、同事件循环——插件是逻辑上独立的单元，不是微服务；
隔离靠加载期拒绝坏清单、单工具超时与执行器的错误捕获。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

import structlog

from app.agent.plugins.loader import load_plugin_catalog
from app.agent.plugins.models import (
    HOST_TOOL_SCHEMA_TOTAL_CAP,
    AvailablePlugin,
    EnabledPlugins,
    PluginCatalog,
    PluginRisk,
    schema_chars,
)

logger = structlog.get_logger(__name__)

# 用户确认对外发布后，会话元数据里存放一次性授权的键（由交互解决端点写入，
# 由下一次对话请求取出并传入运行；不随会话元数据回写，避免旧副本重放）。
PUBLISH_GRANT_METADATA_KEY = "plugin_publish_grant"

# 入口能力标记：只有能把「用户确认 → 一次性授权 → 下一轮请求带入」走通的对话入口，
# 才在 runtime_metadata 里声明 ``publish_confirmation = "grant"``。其余入口
# （App 渠道、内部调用）调用 publish 类工具会被直接拒绝并说明原因，不会陷入确认循环。
PUBLISH_CONFIRMATION_CAPABILITY = "publish_confirmation"
PUBLISH_CONFIRMATION_GRANT = "grant"


@dataclass(frozen=True)
class EnablementResolution:
    """一次启用解析的结果：生效的插件工具集，以及为此自动一并启用/挤出的插件。"""

    enabled: EnabledPlugins
    auto_enabled: Tuple[str, ...] = ()
    over_budget: Tuple[str, ...] = ()


def host_base_schema_chars(host_mode: str) -> int:
    """宿主基础集的 schema 总字符数（与运行时组装同源，含项目的模式接管与禁用）。"""
    from app.agent.prompts.tool_registry import get_tools_by_mode
    from app.agent.tool_adapter import get_tool_schemas

    names = list(get_tools_by_mode(host_mode).keys())
    return sum(schema_chars(schema) for schema in get_tool_schemas(mode=host_mode, allowed_tool_names=names))


def resolve_enabled_plugins(
    catalog: PluginCatalog,
    user_overrides: Optional[Mapping[str, bool]],
    *,
    host_schema_chars: int = 0,
) -> EnablementResolution:
    """项目默认 + 用户覆盖 → 本轮生效的插件。

    - 用户覆盖优先于 ``base_enabled``；项目硬禁用与不可用已在目录层排除，用户改不了。
    - 启用某插件时其 ``requires`` 一并启用。
    - 常驻 schema 总量（宿主基础集 + 已启用插件）不超过 ``HOST_TOOL_SCHEMA_TOTAL_CAP``；
      超出时从后往前挤出（被依赖者排在前面，先挤出的总是依赖方），并告警。
    """
    overrides = user_overrides or {}
    requested: Dict[str, bool] = {}
    for plugin in catalog.plugins:
        override = overrides.get(plugin.id)
        requested[plugin.id] = plugin.base_enabled if not isinstance(override, bool) else override
    auto_enabled: List[str] = []
    for plugin in catalog.plugins:
        if not requested[plugin.id]:
            continue
        for dependency in plugin.requires:
            if dependency in requested and not requested[dependency]:
                requested[dependency] = True
                auto_enabled.append(dependency)

    selected = [plugin for plugin in catalog.plugins if requested[plugin.id]]
    total = host_schema_chars + sum(plugin.resident_schema_chars for plugin in selected)
    over_budget: List[str] = []
    while total > HOST_TOOL_SCHEMA_TOTAL_CAP and selected:
        dropped = selected.pop()
        over_budget.append(dropped.id)
        total -= dropped.resident_schema_chars
    if over_budget:
        logger.warning(
            "plugin_budget_exceeded",
            dropped=over_budget,
            total_chars=total,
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
        auto_enabled=tuple(sorted(auto_enabled)),
        over_budget=tuple(over_budget),
    )


def resolve_host_plugins(
    host_mode: str,
    user_overrides: Optional[Mapping[str, bool]],
    *,
    project_id: Optional[str] = None,
) -> Optional[EnablementResolution]:
    """宿主模式的插件启用解析；项目未开放插件机制或该模式不是宿主时返回 None。

    同步函数（读清单文件与注册表），在 async 代码里经 ``asyncio.to_thread`` 调用。
    """
    from config.settings import settings

    catalog = load_plugin_catalog(project_id or settings.project_id)
    if host_mode not in catalog.host_modes:
        return None
    return resolve_enabled_plugins(
        catalog,
        user_overrides,
        host_schema_chars=host_base_schema_chars(host_mode),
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


def build_publish_confirmation(plugin: AvailablePlugin, tool_name: str, digest: str) -> Dict[str, Any]:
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


def take_publish_grant(session_metadata: Optional[Mapping[str, Any]]) -> Optional[Dict[str, Any]]:
    """对话请求入口调用：从会话元数据取出一次性授权并移除。

    取出即从元数据删除——它只经 ``analyze(plugin_publish_grant=...)`` 进入本轮运行，
    不留在会话元数据里被后续保存回放。字段不全的授权视为无效。
    """
    if not isinstance(session_metadata, dict):
        return None
    grant = session_metadata.pop(PUBLISH_GRANT_METADATA_KEY, None)
    if not (
        isinstance(grant, Mapping)
        and all(isinstance(grant.get(key), str) and grant[key] for key in ("tool", "args_digest"))
    ):
        return None
    return {
        "plugin": grant.get("plugin"),
        "tool": grant["tool"],
        "args_digest": grant["args_digest"],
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
) -> Optional[Dict[str, Any]]:
    """返回非 None 表示不执行工具、改返回该观察。"""
    metadata = getattr(context, "runtime_metadata", None) or {}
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
    if metadata.get(PUBLISH_CONFIRMATION_CAPABILITY) != PUBLISH_CONFIRMATION_GRANT:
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
    if (
        isinstance(grant, dict)
        and grant.get("tool") == tool_name
        and grant.get("args_digest") == digest
    ):
        executor.plugin_publish_grant = None  # 一次性授权，用后即清
        return None
    _audit_plugin_blocked(
        context, plugin_id=plugin.id, tool_name=tool_name, cause="awaiting_confirmation"
    )
    return build_publish_confirmation(plugin, tool_name, digest)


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
            gate = await _publish_gate(
                executor,
                context,
                plugin=plugin,
                tool_name=tool_name,
                digest=_args_digest(args, kwargs),
            )
            if gate is not None:
                return gate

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
