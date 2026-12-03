"""插件启用接口（设计 §10.1）：项目默认 + 用户覆盖，没有会话级插件状态。

- ``GET /api/plugins``：当前用户可见的插件、启用状态、预算与不可用原因；
- ``PUT /api/plugins/{id}/enabled``：改用户级开关。项目禁用、不可用、被已启用
  插件依赖、或启用后超出常驻预算时返回 409 并说明原因。

文件与注册表访问都是同步操作，统一放线程执行，不占事件循环。
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, Dict, Tuple

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, StrictBool

from app.agent.plugins.loader import load_plugin_catalog
from app.agent.plugins.models import HOST_TOOL_SCHEMA_TOTAL_CAP, PluginCatalog
from app.agent.plugins.runtime import (
    EnablementResolution,
    host_base_schema_chars,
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


def _resolve_all_hosts(
    catalog: PluginCatalog, overrides: Dict[str, bool]
) -> Dict[str, EnablementResolution]:
    return {
        host_mode: resolve_enabled_plugins(
            catalog, overrides, host_schema_chars=host_base_schema_chars(host_mode)
        )
        for host_mode in catalog.host_modes
    }


def _load_overrides(memory_id: str) -> Tuple[UserPreferences, Dict[str, bool]]:
    manager = UserPreferences(memory_id)
    return manager, manager.get_plugin_overrides()


def _listing(catalog: PluginCatalog, overrides: Dict[str, bool], resolutions) -> Dict[str, Any]:
    enabled_ids = {
        plugin.id for resolution in resolutions.values() for plugin in resolution.enabled.plugins
    }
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
            }
        )
    budget = {
        host_mode: {
            "base_chars": host_base_schema_chars(host_mode),
            "plugins_chars": resolution.enabled.resident_schema_chars,
            "cap": HOST_TOOL_SCHEMA_TOTAL_CAP,
        }
        for host_mode, resolution in resolutions.items()
    }
    return {
        "host_modes": list(catalog.host_modes),
        "plugins": items,
        "unavailable": [item.to_dict() for item in catalog.unavailable],
        "budget": budget,
    }


def _conflict(error: str, message: str, **extra: Any) -> HTTPException:
    return HTTPException(status_code=409, detail={"error": error, "message": message, **extra})


@router.get("")
async def list_plugins(user: AuthenticatedUser):
    """列出当前项目的插件与当前用户的启用状态。"""
    catalog = await asyncio.to_thread(load_plugin_catalog, settings.project_id)
    overrides: Dict[str, bool] = {}
    if catalog.declared:
        _, overrides = await asyncio.to_thread(_load_overrides, web_assistant_memory_id(user))
    resolutions = _resolve_all_hosts(catalog, overrides)
    data = _listing(catalog, overrides, resolutions)
    return {
        "success": True,
        "data": data,
        "summary": f"共 {len(data['plugins'])} 个插件，{sum(1 for item in data['plugins'] if item['enabled'])} 个已启用",
    }


@router.put("/{plugin_id}/enabled")
async def set_plugin_enabled(plugin_id: str, body: PluginEnabledRequest, user: AuthenticatedUser):
    """改一个插件的用户级启用开关，返回更新后的列表。"""
    catalog = await asyncio.to_thread(load_plugin_catalog, settings.project_id)
    if not catalog.declared:
        raise HTTPException(status_code=404, detail={"error": "plugins_not_available", "message": "当前项目未开放插件"})
    unavailable = catalog.unavailable_reason(plugin_id)
    if unavailable is not None:
        raise _conflict(
            unavailable.reason.value,
            f"插件不可用：{unavailable.detail}",
            plugin=unavailable.to_dict(),
        )
    if catalog.get(plugin_id) is None:
        raise HTTPException(status_code=404, detail={"error": "plugin_not_found", "message": f"未知插件：{plugin_id}"})

    manager, overrides = await asyncio.to_thread(_load_overrides, web_assistant_memory_id(user))
    prospective = {**overrides, plugin_id: body.enabled}
    resolutions = _resolve_all_hosts(catalog, prospective)
    if not body.enabled:
        # 禁用时若有已启用的插件依赖它则拒绝：requires 会把依赖方一并启用，关不掉。
        dependents = sorted(
            other.id
            for resolution in resolutions.values()
            for other in resolution.enabled.plugins
            if plugin_id in other.requires
        )
        if dependents:
            raise _conflict(
                "required_by_enabled_plugins",
                f"「{catalog.get(plugin_id).manifest.name}」被已启用的插件依赖（{'、'.join(dependents)}），请先禁用这些插件",
                plugins=dependents,
            )
    for host_mode, resolution in resolutions.items():
        if resolution.over_budget:
            raise _conflict(
                "budget_exceeded",
                f"启用后常驻工具说明超过上限（{HOST_TOOL_SCHEMA_TOTAL_CAP} 字符），请先禁用其他插件",
                host_mode=host_mode,
                dropped=list(resolution.over_budget),
            )

    await asyncio.to_thread(manager.set_plugin_enabled, plugin_id, body.enabled)
    data = _listing(catalog, prospective, resolutions)
    return {
        "success": True,
        "data": data,
        "summary": f"已{'启用' if body.enabled else '禁用'}插件「{catalog.get(plugin_id).manifest.name}」",
    }
