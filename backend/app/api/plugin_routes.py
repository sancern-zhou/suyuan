"""插件启用接口（设计 §10.1）：项目默认 + 用户覆盖，没有会话级插件状态。

- ``GET /api/plugins``：当前用户可见的插件、启用状态、预算与不可用原因；
- ``PUT /api/plugins/{id}/enabled``：改用户级开关。不可用、依赖未启用、停用
  后影响已启用插件，或启用超出初始 schema 预算时返回 409 并说明原因。

文件与注册表访问都是同步操作，统一放线程执行，不占事件循环。
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Dict, Tuple

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool

from app.agent.plugins.loader import load_plugin_catalog
from app.agent.plugins.models import EMPTY_CATALOG, HOST_TOOL_SCHEMA_TOTAL_CAP, PLUGIN_HOST_MODE, PluginCatalog
from app.agent.plugins.runtime import (
    EnablementResolution,
    host_initial_schema_budget,
    resolve_enabled_plugins,
)
from app.auth.dependencies import CurrentUser, require_current_user
from app.social.user_preferences import UserPreferences
from app.social.web_assistant import web_assistant_memory_id
from config.settings import settings

router = APIRouter(prefix="/api/plugins", tags=["plugins"])
AuthenticatedUser = Annotated[CurrentUser, Depends(require_current_user)]


class PluginEnabledRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: StrictBool


class AssistantEntryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_id: str


def _load_assistant_catalog() -> PluginCatalog:
    catalog = load_plugin_catalog(settings.project_id)
    return catalog if PLUGIN_HOST_MODE in catalog.host_modes else EMPTY_CATALOG


def _current_entry(manager: UserPreferences) -> str:
    """当前入口预设；未选择时是内置综合入口。"""
    value = manager.get_preferences().get("assistant_entry")
    return value if isinstance(value, str) and value else "general"


def _resolve_assistant(
    catalog: PluginCatalog, overrides: Dict[str, bool], budget: Tuple[int, int]
) -> EnablementResolution:
    base_chars, search_chars = budget
    return resolve_enabled_plugins(
        catalog, overrides, host_schema_chars=base_chars, tool_search_extra_chars=search_chars
    )


def _load_overrides(memory_id: str) -> Tuple[UserPreferences, Dict[str, bool]]:
    manager = UserPreferences(memory_id)
    return manager, manager.get_plugin_overrides()


def _disabled_reason(resolution: EnablementResolution, plugin_id: str) -> Dict[str, Any] | None:
    blockers = resolution.blocked_dependencies.get(plugin_id)
    if blockers:
        return {
            "reason": "dependency_not_enabled",
            "detail": f"请先启用依赖插件：{'、'.join(blockers)}",
            "plugins": list(blockers),
        }
    if plugin_id in resolution.over_budget:
        return {
            "reason": "budget_exceeded",
            "detail": f"初始工具说明超过上限（{HOST_TOOL_SCHEMA_TOTAL_CAP} 字符），请先禁用其他插件",
            "plugins": list(resolution.over_budget),
        }
    return None


def _listing(
    catalog: PluginCatalog, overrides: Dict[str, bool], resolution: EnablementResolution,
    entry_id: str = "general",
) -> Dict[str, Any]:
    enabled_ids = {plugin.id for plugin in resolution.enabled.plugins}
    items = []
    for plugin in catalog.plugins:
        items.append(
            {
                "id": plugin.id,
                "name": plugin.manifest.name,
                "description": plugin.manifest.description,
                "risk": plugin.manifest.risk.value,
                "requires": list(plugin.requires),
                "required_by": [other.id for other in catalog.plugins if plugin.id in other.requires],
                "skills": list(plugin.manifest.skills),
                "resident": list(plugin.resident),
                "deferred": list(plugin.deferred),
                "default_enabled": plugin.base_enabled,
                "user_override": overrides.get(plugin.id),
                "enabled": plugin.id in enabled_ids,
                "disabled_reason": _disabled_reason(resolution, plugin.id),
            }
        )
    budget = {}
    if catalog.declared:
        budget[PLUGIN_HOST_MODE] = {
            "base_chars": resolution.base_schema_chars,
            "plugins_chars": resolution.plugins_schema_chars,
            "cap": HOST_TOOL_SCHEMA_TOTAL_CAP,
        }
    return {
        "host_modes": list(budget),
        "plugins": items,
        "unavailable": [item.to_dict() for item in catalog.unavailable],
        "budget": budget,
        "entries": [entry.to_dict() for entry in catalog.entries],
        "current_entry": entry_id,
    }


def _conflict(error: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(status_code=409, detail={"error": error, "message": message, **extra})


@router.get("")
async def list_plugins(user: AuthenticatedUser):
    """列出当前入口下的插件与当前用户的启用状态。"""
    catalog = EMPTY_CATALOG if getattr(user, "auth_source", "") == "app" else await asyncio.to_thread(_load_assistant_catalog)
    overrides: Dict[str, bool] = {}
    budget = (0, 0)
    entry_id = "general"
    if catalog.declared:
        manager, overrides = await asyncio.to_thread(_load_overrides, web_assistant_memory_id(user))
        entry_id = await asyncio.to_thread(_current_entry, manager)
        catalog = catalog.for_entry(entry_id)
        budget = await asyncio.to_thread(host_initial_schema_budget, PLUGIN_HOST_MODE)
    data = _listing(catalog, overrides, _resolve_assistant(catalog, overrides, budget), entry_id)
    return {
        "success": True,
        "data": data,
        "summary": f"共 {len(data['plugins'])} 个插件，{sum(1 for item in data['plugins'] if item['enabled'])} 个已启用",
    }


@router.put("/entry")
async def set_assistant_entry(body: AssistantEntryRequest, user: AuthenticatedUser):
    """切换 Web 助手入口（能力预设），下一轮对话生效。"""
    if getattr(user, "auth_source", "") == "app":
        raise HTTPException(status_code=403, detail="web_assistant_plugins_only")
    catalog = await asyncio.to_thread(_load_assistant_catalog)
    if not catalog.declared:
        raise HTTPException(status_code=404, detail={"error": "plugins_not_available", "message": "当前项目未开放插件"})
    if body.entry_id != "general" and catalog.entry(body.entry_id) is None:
        raise HTTPException(status_code=404, detail={"error": "entry_not_found", "message": f"未知入口：{body.entry_id}"})

    manager, overrides = await asyncio.to_thread(_load_overrides, web_assistant_memory_id(user))
    await asyncio.to_thread(manager.set_preferences, assistant_entry=body.entry_id)
    catalog = catalog.for_entry(body.entry_id)
    budget = await asyncio.to_thread(host_initial_schema_budget, PLUGIN_HOST_MODE)
    resolution = _resolve_assistant(catalog, overrides, budget)
    data = _listing(catalog, overrides, resolution, body.entry_id)
    name = catalog.entry(body.entry_id).name if catalog.entry(body.entry_id) else "综合"
    return {"success": True, "data": data, "summary": f"已切换到「{name}」入口，下一轮对话生效"}


@router.put("/{plugin_id}/enabled")
async def set_plugin_enabled(plugin_id: str, body: PluginEnabledRequest, user: AuthenticatedUser):
    """改一个插件的用户级启用开关，返回更新后的列表。"""
    if getattr(user, "auth_source", "") == "app":
        raise HTTPException(status_code=403, detail="web_assistant_plugins_only")
    catalog = await asyncio.to_thread(_load_assistant_catalog)
    if not catalog.declared:
        raise HTTPException(status_code=404, detail={"error": "plugins_not_available", "message": "当前项目未开放插件"})
    manager, overrides = await asyncio.to_thread(_load_overrides, web_assistant_memory_id(user))
    entry_id = await asyncio.to_thread(_current_entry, manager)
    catalog = catalog.for_entry(entry_id)
    unavailable = catalog.unavailable_reason(plugin_id)
    if unavailable is not None:
        raise _conflict(
            unavailable.reason.value,
            f"插件不可用：{unavailable.detail}",
            plugin=unavailable.to_dict(),
        )
    plugin = catalog.get(plugin_id)
    if plugin is None:
        raise HTTPException(status_code=404, detail={"error": "plugin_not_found", "message": f"未知插件：{plugin_id}"})
    budget = await asyncio.to_thread(host_initial_schema_budget, PLUGIN_HOST_MODE)
    current = _resolve_assistant(catalog, overrides, budget)
    prospective = {**overrides, plugin_id: body.enabled}
    resolution = _resolve_assistant(catalog, prospective, budget)
    if body.enabled:
        blockers = resolution.blocked_dependencies.get(plugin_id)
        if blockers:
            raise _conflict(
                "dependency_not_enabled", f"请先启用依赖插件：{'、'.join(blockers)}", plugins=list(blockers)
            )
        # 允许修复已有超限状态；禁止本次开启自身被挤出或挤出原本生效的插件。
        current_ids = {item.id for item in current.enabled.plugins}
        dropped = [item for item in resolution.over_budget if item == plugin_id or item in current_ids]
        if dropped:
            raise _conflict(
                "budget_exceeded",
                f"启用后初始工具说明超过上限（{HOST_TOOL_SCHEMA_TOTAL_CAP} 字符），请先禁用其他插件",
                host_mode=PLUGIN_HOST_MODE,
                dropped=dropped,
            )
    else:
        dependents = sorted(other.id for other in current.enabled.plugins if plugin_id in other.requires)
        if dependents:
            raise _conflict(
                "required_by_enabled_plugins",
                f"「{plugin.manifest.name}」被已启用的插件依赖（{'、'.join(dependents)}），请先禁用这些插件",
                plugins=dependents,
            )

    await asyncio.to_thread(manager.set_plugin_enabled, plugin_id, body.enabled)
    data = _listing(catalog, prospective, resolution, entry_id)
    return {
        "success": True,
        "data": data,
        "summary": f"已{'启用' if body.enabled else '禁用'}插件「{plugin.manifest.name}」",
    }
