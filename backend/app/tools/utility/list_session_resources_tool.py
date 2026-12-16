"""Discover durable resource refs from the current authorized session."""
from __future__ import annotations

from typing import Any

import structlog

from app.agent.resources.contracts import ResourceKind, ResourceStatus
from app.agent.resources.resource_service import SessionResourceService
from app.tools.base.tool_interface import LLMTool, ToolCategory

logger = structlog.get_logger()


class ListSessionResourcesTool(LLMTool):
    def __init__(self, *, service=None) -> None:
        super().__init__(
            name="list_session_resources",
            description="列出当前已授权会话中跨请求保存的数据、文件、产物、URL和可视化引用",
            category=ToolCategory.QUERY,
            function_schema={
                "name": "list_session_resources",
                "description": (
                    "列出当前会话保存的资源引用，不读取资源正文。复用 Python 或业务图表工具生成的静态图片制作文档时，"
                    "设置 logical_key=chart-image，并按生成工具筛选；"
                    "取结果中的 file_path；只有需要完整 locator 时才设置 include_locator=true。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": [kind.value for kind in ResourceKind]},
                        "status": {"type": "string", "enum": [status.value for status in ResourceStatus]},
                        "label": {"type": "string"},
                        "tool_name": {"type": "string"},
                        "run_id": {"type": "string"},
                        "logical_key": {
                            "type": "string",
                            "description": "资源键，如 chart-image（静态图表图片）或 chart-spec（图表配置）。",
                        },
                        "query": {"type": "string", "description": "按名称、摘要或逻辑键搜索"},
                        "cursor": {"type": "string"},
                        "include_locator": {
                            "type": "boolean", "default": False,
                            "description": "是否额外返回完整 locator；文件资源默认已返回 file_path。",
                        },
                        "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 50},
                    },
                    "required": [],
                    "additionalProperties": False,
                },
            },
            version="1.0.0",
            requires_context=True,
        )
        self.service = service or SessionResourceService.database()

    def _failed(self, error_code: str, summary: str) -> dict[str, Any]:
        """失败结果：未获得数据用 data=None，不与合法零行([])混淆；error 保留机器可读错误码。"""
        return {
            "status": "failed",
            "success": False,
            "data": None,
            "error": error_code,
            "metadata": {"tool_name": self.name, "error_code": error_code},
            "summary": summary,
        }

    async def execute(
        self,
        context=None,
        kind: str | None = None,
        status: str | None = None,
        label: str | None = None,
        tool_name: str | None = None,
        run_id: str | None = None,
        logical_key: str | None = None,
        query: str | None = None,
        cursor: str | None = None,
        include_locator: bool = False,
        limit: int = 50,
        **_: Any,
    ) -> dict[str, Any]:
        session_id = getattr(context, "session_id", None)
        if not session_id:
            return self._failed(
                "current_session_context_required",
                "缺少当前会话上下文（current_session_context_required），未执行查询。",
            )
        try:
            kind_filter = ResourceKind(kind) if kind else None
            status_filter = ResourceStatus(status) if status else None
        except ValueError as exc:
            return self._failed("invalid_filter", f"筛选参数无效：{exc}；未执行查询。")
        bounded_limit = min(max(int(limit), 1), 100)
        try:
            match_offset = max(int(cursor or 0), 0)
        except ValueError:
            return self._failed("invalid_cursor", "cursor 参数无效（invalid_cursor）；未执行查询。")
        try:
            # Filtering belongs in the catalog query path. Until every filter
            # is represented by a DB column, scan bounded pages rather than
            # filtering only the first page and silently losing matches.
            scanned = []
            store_cursor = None
            while len(scanned) < 1000:
                page = await self.service.list_resources(
                    session_id,
                    kind=kind_filter.value if kind_filter else None,
                    status=status_filter.value if status_filter else None,
                    limit=100,
                    cursor=store_cursor,
                )
                scanned.extend(page.resources)
                store_cursor = page.next_cursor
                if not store_cursor:
                    break
            version = await self.service.catalog_version(session_id)
        except Exception as exc:
            logger.warning("session_resources_list_failed", error=str(exc))
            return self._failed(
                "resource_store_unavailable",
                "会话资源存储不可用（resource_store_unavailable），未获得数据；请稍后重试。",
            )
        query_text = (query or "").casefold()
        matches = [
            r for r in scanned
            if (not label or label.casefold() in r.label.casefold())
            and (not tool_name or r.tool_name == tool_name)
            and (not run_id or r.run_id == run_id)
            and (not logical_key or r.resource_key == logical_key)
            and (
                not query_text
                or query_text in r.label.casefold()
                or query_text in r.resource_key.casefold()
                or query_text in str((r.metadata or {}).get("summary") or "").casefold()
            )
        ]

        def compact(resource):
            item = {
                "resource_id": resource.resource_id,
                "kind": resource.kind,
                "role": resource.role,
                "label": resource.label,
                "logical_key": resource.resource_key,
                "summary": (resource.metadata or {}).get("summary"),
                "mime_type": (resource.metadata or {}).get("mime_type"),
                "tool_name": resource.tool_name,
                "turn_sequence": resource.turn_sequence,
                "updated_at": (
                    resource.updated_at.isoformat()
                    if resource.updated_at is not None
                    else None
                ),
            }
            file_path = str((resource.locator or {}).get("path") or "").strip()
            if file_path:
                item["file_path"] = file_path
            if include_locator:
                item["locator"] = resource.locator
            return item

        selected = matches[match_offset:match_offset + bounded_limit]
        next_match_cursor = (
            str(match_offset + bounded_limit)
            if match_offset + bounded_limit < len(matches)
            else None
        )
        truncated = next_match_cursor is not None or bool(store_cursor)
        return {
            "status": "success" if selected else "empty",
            "success": True,
            "data": [compact(r) for r in selected],
            "total_matches": len(matches),
            "truncated": truncated,
            "next_cursor": next_match_cursor,
            "resource_version": version,
            "metadata": {
                "tool_name": self.name,
                "total_matches": len(matches),
                "returned": len(selected),
                "truncated": truncated,
                "next_cursor": next_match_cursor,
                "resource_version": version,
            },
            "summary": (
                f"匹配 {len(matches)} 条会话资源，返回 {len(selected)} 条"
                + ("；还有更多匹配，可用 next_cursor 翻页。" if truncated else "。")
                if selected
                else f"已扫描 {len(scanned)} 条会话资源，当前筛选条件下匹配 0 条。"
            ),
        }
