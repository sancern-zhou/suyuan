"""Agent tool for trusted graph-augmented knowledge-base retrieval."""

from __future__ import annotations

from typing import Any

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.utils.error_sanitizer import sanitize_error_text


class KnowledgeGraphQueryTool(LLMTool):
    def __init__(self, service=None) -> None:
        self.service = service
        super().__init__(
            name="knowledge_graph_query",
            description=(
                "在已选择知识库内做可信实体关系检索，返回可追溯原文分块、业务规则和图路径。"
                "适用场景：设备原理与操作规程等背景知识、故障症状—部件—原因等候选关系、"
                "文档中抽取的人员/组织/业务关系。图路径与规则只是候选线索，"
                "必须用实测数据或接口事实核验后才能作为结论。"
            ),
            category=ToolCategory.QUERY,
            function_schema={
                "name": "knowledge_graph_query",
                "description": (
                    "在已选择知识库内进行可信实体关系检索，返回可追溯原文分块、业务规则和图路径。"
                    "适用于检索设备原理、故障处置经验、运维业务关系等背景知识，"
                    "以及症状—部件—原因等候选关系。图路径不能直接当成事实结论，"
                    "须再用监测数据、告警、工单等接口事实核验；未选择知识库时先请用户选择。"
                    "只检索当前部署范围与当前账号可读的知识库，不可访问的库会被剔除并列出。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "自然语言实体或关系问题，如“CO仪器供电异常的常见原因”“某站点责任运维单位”。",
                        },
                        "knowledge_base_ids": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "目标知识库 ID 列表；通常由会话已选知识库自动注入。",
                        },
                        "depth": {"type": "integer", "minimum": 1, "maximum": 2, "description": "图关系展开深度。"},
                        "top_k": {"type": "integer", "minimum": 1, "maximum": 50, "description": "召回分块数量。"},
                    },
                    "required": ["query", "knowledge_base_ids"],
                },
            },
            version="1.1.0",
            requires_context=True,
        )

    async def execute(
        self,
        context: Any = None,
        query: str = "",
        knowledge_base_ids: list[str] | None = None,
        depth: int = 2,
        top_k: int = 10,
        **_: Any,
    ) -> dict[str, Any]:
        kb_ids = list(dict.fromkeys(str(item).strip() for item in (knowledge_base_ids or []) if item))
        if not kb_ids:
            return {
                "status": "failed",
                "success": False,
                "summary": "请先选择至少一个知识库。",
                "data": {"error": "missing_knowledge_base_ids", "chunks": []},
            }

        # 图谱此前直接按 ID 取库，既不校验存储范围也不看归属；这里与检索/原文读取同规则。
        from app.knowledge_base.permissions import (
            KnowledgeBasePermissions,
            readable_knowledge_base_ids,
            visible_knowledge_base_ids,
        )

        user_id, web_entry = KnowledgeBasePermissions.reader_identity(context)
        denied: list[str] = []
        if web_entry:
            kb_ids, denied = await readable_knowledge_base_ids(kb_ids, user_id)
        elif context is not None:
            allowed = await visible_knowledge_base_ids(kb_ids)
            denied = [item for item in kb_ids if item not in allowed]
            kb_ids = allowed
        if not kb_ids:
            return {
                "status": "failed",
                "success": False,
                "summary": "指定的知识库不在当前账号可读范围内，未执行图谱检索。",
                "data": {
                    "error": "knowledge_base_not_accessible",
                    "chunks": [],
                    "inaccessible_knowledge_base_ids": denied,
                },
            }
        service = self.service or self._default_service()
        try:
            chunks = await service.search(
                query=query,
                kb_ids=kb_ids,
                top_k=max(1, min(int(top_k), 50)),
                use_graph_retrieval=True,
                graph_depth=max(1, min(int(depth), 2)),
            )
        except Exception as exc:
            # 规范（query-tool-development §2）：在能确定结果含义的位置显式报 failed，
            # 错误信息去连接信息后再入模型可见内容
            safe_error = sanitize_error_text(exc)
            return {
                "status": "failed",
                "success": False,
                "summary": f"图谱检索执行失败: {safe_error}",
                "data": {"error": safe_error, "chunks": []},
            }
        business_rules = self._unique_nested(chunks, "business_rules", "summary")
        graph_paths = self._unique_nested(chunks, "graph_paths", "relation_id")
        summary = f"从 {len(kb_ids)} 个可读知识库召回 {len(chunks)} 个可追溯分块。"
        if denied:
            summary += f"另有 {len(denied)} 个知识库未检索，当前账号无权读取。"
        return {
            "status": "partial" if denied else ("success" if chunks else "empty"),
            "success": True,
            "summary": summary,
            "data": {
                "chunks": chunks,
                "evidence_chunks": chunks,
                "business_rules": business_rules,
                "graph_paths": graph_paths,
                "knowledge_base_ids": kb_ids,
                "inaccessible_knowledge_base_ids": denied,
            },
            "metadata": {"tool_name": self.name},
        }

    @staticmethod
    def _unique_nested(
        chunks: list[dict[str, Any]], field: str, identity: str
    ) -> list[dict[str, Any]]:
        unique: dict[str, dict[str, Any]] = {}
        for chunk in chunks:
            for item in chunk.get(field) or []:
                key = str(item.get(identity) or item)
                unique.setdefault(key, item)
        return list(unique.values())

    @staticmethod
    def _default_service():
        from app.db.knowledge_database import knowledge_async_session as async_session
        from app.knowledge_base import get_vector_store
        from app.knowledge_base.retrieval_service import KnowledgeRetrievalService

        return KnowledgeRetrievalService(
            session_factory=async_session,
            vector_store=get_vector_store(),
        )
