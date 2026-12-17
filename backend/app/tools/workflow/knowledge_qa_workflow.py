"""
知识库检索工作流 (KnowledgeQAWorkflow)

从知识库中检索相关文档，为主Agent提供参考资料。

设计理念：
- 只负责检索，不生成回答
- 主Agent根据检索结果和对话上下文生成最终回答
- 避免重复LLM调用，提高效率

流程：
1. 检索：基于“原问题全文 + 主Agent补充关键词”的组合检索词从知识库检索相关文档
2. 全局精排：跨知识库汇总候选后通过远端 reranker 统一排序
3. 返回：将检索结果返回给主Agent

适用场景：
- 需要查询专业标准、规范、技术文档
- 需要参考政策法规、学术文献
- 需要获取专业领域的权威资料

参数：
- query: 原问题全文 + 3-8个补充关键词/同义词/标准号不同写法/文件简称/英文缩写
- knowledge_base_ids: 知识库ID列表（可选，默认使用所有可用知识库）
- top_k: 检索文档数量（默认5）
- reranker: 兼容参数，知识工作流固定启用全局精排

返回：
标准UDF v2.0格式，包含：
- query: 原始查询
- sources: 检索到的文档列表
- total_retrieved: 检索到的文档总数
- retrieval_summary: 检索结果摘要
"""

from typing import Dict, Any, List, Optional
import structlog

from app.utils.error_sanitizer import sanitize_error_text

from .workflow_tool import WorkflowTool
from .enforcement_exam_knowledge import (
    ENFORCEMENT_EXAM_KNOWLEDGE_BASE_NAME,
    is_enforcement_exam_context,
    resolve_enforcement_exam_knowledge_base_ids,
)

logger = structlog.get_logger()

# sources 单块正文字符上限：保证 5 块 + 元数据的工具结果总量远低于 20K 压缩阈值，
# 避免整包被截断后模型转向逐块精读。需要更多上下文按 document_read_targets 精读。
_SOURCE_CONTENT_MAX_CHARS = 1200


def _build_document_read_targets(documents: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """按文档聚合命中chunk，给Agent后续阅读相邻块或全文块的目标。"""
    targets_by_key: Dict[tuple, Dict[str, Any]] = {}

    for doc in documents:
        kb_id = doc.get("knowledge_base_id")
        doc_id = doc.get("document_id")
        if not kb_id or not doc_id:
            continue

        key = (kb_id, doc_id)
        chunk_index = doc.get("chunk_index")
        target = targets_by_key.setdefault(key, {
            "knowledge_base_id": kb_id,
            "knowledge_base_name": doc.get("knowledge_base_name", ""),
            "document_id": doc_id,
            "document_name": doc.get("document_name", ""),
            "matched_chunk_indices": [],
            "matched_sections": [],
            "matched_topics": [],
            "best_score": doc.get("score", 0.0),
            "suggested_reading": {
                "default_mode": "neighbor_chunks",
                "neighbor_window": 2,
                "full_document_mode": "all_chunks",
                "reader_tool": "knowledge_document_reader"
            },
            "read_reason": "命中chunk只是定位证据；严肃知识问答应按document_id和chunk_index读取相邻块后再回答。"
        })

        if chunk_index is not None and chunk_index not in target["matched_chunk_indices"]:
            target["matched_chunk_indices"].append(chunk_index)

        section = doc.get("section")
        if section and section not in target["matched_sections"]:
            target["matched_sections"].append(section)

        topic = doc.get("topic")
        if topic and topic not in target["matched_topics"]:
            target["matched_topics"].append(topic)

        target["best_score"] = max(float(target.get("best_score") or 0), float(doc.get("score") or 0))

    targets = list(targets_by_key.values())
    for target in targets:
        target["matched_chunk_indices"].sort()

    targets.sort(key=lambda item: item.get("best_score", 0), reverse=True)
    return targets


class KnowledgeQAWorkflow(WorkflowTool):
    """
    知识库检索工作流

    从知识库中检索相关文档，为主Agent提供参考资料。
    只负责检索，不生成回答。
    """

    name = "knowledge_qa_workflow"
    description = (
        "固定执行本地召回、重排、分块和文档元数据预取；"
        "只返回证据，不生成答案，由主Agent决定是否重检索、读邻近块或完整原文。"
    )
    version = "1.0.0"
    category = "knowledge_qa"
    requires_context = True

    def __init__(self):
        """初始化知识问答工作流"""
        super().__init__()

    async def execute(
        self,
        context=None,
        query: Optional[str] = None,
        question: Optional[str] = None,  # 别名，兼容 LLM 调用
        knowledge_base_ids: Optional[List[str]] = None,  # 知识库ID列表
        top_k: int = 5,
        reranker: str = "always",
        **_: Any,
    ) -> Dict[str, Any]:
        """
        执行知识库检索

        Args:
            query: 用户问题
            question: 用户问题（别名，兼容 LLM 调用）
            knowledge_base_ids: 知识库ID列表（可选）
            top_k: 检索文档数量
            reranker: 兼容参数；知识工作流固定使用跨知识库全局精排

        Returns:
            标准UDF v2.0格式，包含检索结果
        """
        self._start_timer()

        # 参数别名处理：LLM 可能传递 question 而不是 query
        actual_query = query or question
        if not actual_query:
            return self._build_udf_v2_result(
                status="failed",
                success=False,
                data={
                    "query": None,
                    "sources": [],
                    "total_retrieved": 0,
                    "error": "缺少必需参数：query 或 question"
                },
                summary="知识检索失败：缺少查询参数"
            )

        try:
            from app.knowledge_base.permissions import (
                KnowledgeBasePermissions,
                readable_knowledge_base_ids,
            )

            user_id, web_entry = KnowledgeBasePermissions.reader_identity(context)
            inaccessible_kb_ids: List[str] = []
            if web_entry:
                # Web 助手按服务端认证身份收敛可读库：范围可见，且公开或本人所有。
                knowledge_base_ids, inaccessible_kb_ids = await readable_knowledge_base_ids(
                    knowledge_base_ids, user_id
                )
                if not knowledge_base_ids:
                    summary = (
                        "指定的知识库不在当前账号可读范围内"
                        if inaccessible_kb_ids
                        else "当前账号没有可检索的知识库"
                    )
                    # 规范（query-tool-development §2 边界表）：覆盖边界确认、检索
                    # 未执行 → failed；empty 只表示"执行后零行"
                    return self._build_udf_v2_result(
                        status="failed",
                        success=False,
                        data={
                            "query": actual_query,
                            "sources": [],
                            "total_retrieved": 0,
                            "inaccessible_knowledge_base_ids": inaccessible_kb_ids,
                            "retrieval_summary": f"{summary}，检索未执行",
                        },
                        summary=f"{summary}，检索未执行",
                    )
            if is_enforcement_exam_context(context):
                knowledge_base_ids = await resolve_enforcement_exam_knowledge_base_ids(user_id)
                if not knowledge_base_ids:
                    # 规范（query-tool-development §2 边界表）：检索未执行 → failed
                    summary = (
                        f"未找到可访问的“{ENFORCEMENT_EXAM_KNOWLEDGE_BASE_NAME}”知识库，检索未执行"
                    )
                    return self._build_udf_v2_result(
                        status="failed",
                        success=False,
                        data={
                            "query": actual_query,
                            "sources": [],
                            "total_retrieved": 0,
                            "retrieval_summary": summary,
                        },
                        summary=summary,
                    )

            self._record_step("knowledge_retrieval_start", "running", {
                "query": actual_query[:100] if actual_query else "",
                "top_k": top_k,
                "reranker": "always"
            })

            # 导入检索函数
            from app.api.knowledge_qa import search_knowledge_bases

            # 1. 检索相关文档；需要扩展词时由主 Agent 拼入 query。
            self._record_step("knowledge_retrieval", "running")
            search_results = await search_knowledge_bases(
                query=actual_query,
                user_id=user_id,
                knowledge_base_ids=knowledge_base_ids,  # 传递知识库ID列表
                use_reranker="always",
                top_k=min(top_k, 10)  # 限制最大10篇
            )

            # search_results 是一个列表，不是字典
            documents = search_results if search_results else []
            self._record_step("knowledge_retrieval", "success", {
                "retrieved_count": len(documents)
            })

            if not documents:
                # 规范（query-tool-development §2）：empty 须含"已执行的范围 + 零行事实"
                scope_note = f"已在 {len(knowledge_base_ids or [])} 个知识库中检索"
                return self._build_udf_v2_result(
                    status="empty",
                    success=True,
                    data={
                        "query": actual_query,
                        "sources": [],
                        "total_retrieved": 0,
                        "retrieval_summary": f"{scope_note}，未找到相关文档"
                    },
                    summary=f"{scope_note}，未检索到相关文档",
                    extra_metadata={
                        "retrieval_only": True,
                        "documents_count": 0,
                        "knowledge_base_count": len(knowledge_base_ids or []),
                    }
                )

            # ✅ 不生成回答，只返回检索结果，让主 Agent 决定如何使用
            # 构建来源信息（用于data字段）
            sources = []
            retrieval_metadata = documents[0].get("retrieval_metadata", {}) if documents else {}
            web_evidence = retrieval_metadata.get("web_evidence", {}) if retrieval_metadata else {}
            document_read_targets = _build_document_read_targets(documents)
            for doc in documents[:5]:  # 最多返回5篇参考文档
                # 紧凑摘要：单块截断到 _SOURCE_CONTENT_MAX_CHARS。
                # 此前返回全文导致工具结果超 20K 被压缩截断，模型读不到完整证据，
                # 只能逐块调 knowledge_document_reader（实测一轮连读 20+ 次）。
                # 需要更多上下文时按 document_read_targets 定点精读即可。
                content = doc.get("content", "") or ""
                content_truncated = len(content) > _SOURCE_CONTENT_MAX_CHARS
                if content_truncated:
                    content = content[:_SOURCE_CONTENT_MAX_CHARS]
                sources.append({
                    "title": doc.get("document_name", "未知标题"),
                    "source": doc.get("knowledge_base_name", "未知来源"),
                    "relevance": doc.get("score", 0.0),
                    "rerank_score": doc.get("rerank_score"),
                    "original_score": doc.get("original_score"),
                    "document_id": doc.get("document_id"),
                    "document": doc.get("document", {}),
                    "has_original_file": doc.get("has_original_file", False),
                    "download_url": doc.get("download_url"),
                    "preview_url": doc.get("preview_url"),
                    "knowledge_base_id": doc.get("knowledge_base_id"),
                    "chunk_index": doc.get("chunk_index"),
                    "section": doc.get("section"),
                    "topic": doc.get("topic"),
                    "retrieval_route": doc.get("retrieval_route"),
                    "retrieval_routes": doc.get("retrieval_routes", []),
                    "retrieval_metadata": doc.get("retrieval_metadata", {}),
                    "content": content,
                    "content_truncated": content_truncated,
                })

            self._record_step("knowledge_retrieval_complete", "success", {
                "sources_count": len(sources),
                "total_retrieved": len(documents)
            })

            # 构建数据：只返回检索结果，不生成回答
            reading_requirement = {
                "applies_to": "严肃知识问答、标准条款解释、计算方法、表格/公式解读、跨章节总结",
                "required_action": "先判断当前chunk是否足以支持答案；仅在证据不足、结果冲突、需要跨章节总结或用户明确要求全文时，按document_read_targets调用knowledge_document_reader读取相邻chunks或all_chunks。",
                "content_format": "sources.content 为紧凑摘要（单块≤1200字符，content_truncated=true 表示已截断）；整包完整可读，不会整体截断。需要更多上下文时按 document_read_targets 定点精读。",
                "do_not_answer_from_chunks_only": False,
            }
            if web_evidence:
                # 仅在确实拿到网页摘要时才提示其定位；无外网项目不该出现网络来源语义。
                reading_requirement["web_evidence_role"] = "网页摘要仅作补充线索，优先使用本地知识库证据。"
            data = {
                "query": actual_query,
                "sources": sources,
                "document_read_targets": document_read_targets,
                "reading_requirement": reading_requirement,
                "total_retrieved": len(documents),
                "retrieval_metadata": retrieval_metadata,
                "web_evidence": web_evidence,
                "inaccessible_knowledge_base_ids": inaccessible_kb_ids,
                "retrieval_summary": f"从知识库中检索到 {len(documents)} 篇相关文档"
            }

            # 让主 Agent 决定如何使用检索结果
            # 规范（query-tool-development §2）：sources 截到前 5 篇时必须声明，
            # 不能让"找到 N 篇"掩盖截断事实
            source_note = (
                f"，返回前 {len(sources)} 篇详情，其余按 document_read_targets 定点精读"
                if len(documents) > len(sources) else ""
            )
            return self._build_udf_v2_result(
                status="success",
                success=True,
                data=data,
                summary=f"知识检索完成，找到{len(documents)}篇相关文档{source_note}",
                extra_metadata={
                    "retrieval_only": True,  # ✅ 标记：仅检索，不生成回答
                    "documents_count": len(documents),
                    "sources_count": len(sources),
                    "document_read_targets_count": len(document_read_targets),
                    "retrieval_metadata": retrieval_metadata
                }
            )

        except Exception as e:
            # 规范（query-tool-development §3）：错误信息去密钥、连接信息后再入模型可见内容
            safe_error = sanitize_error_text(e)
            logger.error(
                "knowledge_qa_workflow_failed",
                query=actual_query[:100] if actual_query else "",
                error=str(e),
                exc_info=True
            )

            self._record_step("knowledge_retrieval_failed", "failed", {
                "error": safe_error
            })

            return self._build_udf_v2_result(
                status="failed",
                success=False,
                data={
                    "query": actual_query,
                    "sources": [],
                    "total_retrieved": 0,
                    "error": safe_error
                },
                summary=f"知识检索失败: {safe_error}"
            )

    def _description(self) -> str:
        """工具路由描述；无外网项目不再宣称会获取网页摘要。"""
        from app.agent.prompts.project_prompt import project_web_tools_disabled

        local_scope = "固定执行本地召回、重排、分块和文档元数据预取；"
        if project_web_tools_disabled():
            head = local_scope + "本部署无外网检索，只返回本地知识库证据；"
        else:
            head = local_scope + "并发获取最多2条网页短摘要；"
        return head + "只返回证据，不生成答案，由主Agent决定是否重检索、读邻近块或完整原文。"

    def get_function_schema(self) -> Dict[str, Any]:
        """
        生成OpenAI Function Schema

        Returns:
            OpenAI Function Schema格式
        """
        return {
            "name": self.name,
            "description": self._description(),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "原问题+补充关键词/同义词。"
                    },
                    "question": {
                        "type": "string",
                        "description": "query别名。"
                    },
                    "knowledge_base_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "知识库ID。"
                    },
                    "top_k": {
                        "type": "integer",
                        "description": "返回数量。",
                        "default": 5,
                        "minimum": 1,
                        "maximum": 10
                    },
                    "reranker": {
                        "type": "string",
                        "enum": ["always"],
                        "description": "跨知识库全局精排（固定启用）。",
                        "default": "always"
                    }
                },
                "required": []  # query 和 question 都可选，因为有一个即可
            }
        }
