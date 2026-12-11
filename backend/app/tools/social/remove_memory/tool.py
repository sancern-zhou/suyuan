"""
记忆删除工具（remove_memory）

从事实层（facts/*.md）删除过时或错误的事实。后台记忆整合器专用，不进任何
交互面：写入目标取自整合器运行上下文的记忆范围；常驻长期记忆（MEMORY.md）
由会话 Agent 通过 edit_file 直接维护。
"""

from typing import Any, Dict
import asyncio
import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.agent.memory.curated_facts import fact_store_for

logger = structlog.get_logger(__name__)


class RemoveMemoryTool(LLMTool):
    """
    记忆删除工具（写事实层 facts/*.md）

    使用场景：
    - 删除已失效或被证伪的事实
    - 清理重复条目
    """

    def __init__(self):
        super().__init__(
            name="remove_memory",
            description="从事实层记忆（facts/*.md）删除事实",
            category=ToolCategory.TASK_MANAGEMENT,
            function_schema=self._build_schema(),  # ✅ 传递 schema
            version="1.0.0",
            requires_context=False
        )
        # 供 adapter 以 kwargs 注入 ExecutionContext：写入目标取自 context.memory_scope。
        self.wants_context = True

    def _build_schema(self) -> Dict[str, Any]:
        """构建工具schema"""
        return {
            "name": "remove_memory",
            "description": "从事实层记忆（facts/*.md）删除事实",
            "parameters": {
                "type": "object",
                "properties": {
                    "old_text": {
                        "type": "string",
                        "description": "要删除的内容（子串匹配）"
                    },
                    "category": {
                        "type": "string",
                        "enum": ["用户偏好", "领域知识", "模式方法论", "环境信息"],
                        "description": "事实类别（可选，用于精确匹配）"
                    }
                },
                "required": ["old_text"]
            }
        }

    async def execute(
        self, old_text: str, category: str = None, context: Any = None, **kwargs
    ) -> Dict[str, Any]:
        """
        执行记忆删除

        Args:
            old_text: 要删除的内容（参数名改为 old_text，与 replace_memory 保持一致）
            category: 事实类别（可选）
            context: 运行上下文（adapter 注入，携带记忆范围）

        Returns:
            执行结果
        """
        def _remove_sync() -> dict:
            store = fact_store_for(context)
            removal = store.remove(old_text, category)
            result_payload = {
                "success": removal == "removed",
                "status": removal,
                "summary": f"事实删除结果：{removal}",
            }
            if removal == "not_found":
                suggestions = store.suggest(old_text, category)
                if suggestions:
                    result_payload["error"] = (
                        "未找到匹配条目，请确认后使用以下候选的完整原文重试："
                        + "；".join(item["fact"] for item in suggestions)
                    )
            return result_payload

        try:
            # 匹配、删除、候选建议都要扫描整个 facts 目录并等文件锁：整体放到
            # 线程里执行，避免阻塞事件循环。
            return await asyncio.to_thread(_remove_sync)

        except ValueError as exc:
            # 目标未绑定或非法：可纠正的输入问题，不按系统故障记栈。
            logger.warning("remove_memory_rejected", error=str(exc))
            return {
                "success": False,
                "error": str(exc),
                "summary": "记忆删除失败"
            }
        except Exception as e:
            logger.error(
                "failed_to_remove_memory",
                error=str(e),
                exc_info=True
            )
            return {
                "success": False,
                "error": str(e),
                "summary": "记忆删除失败"
            }
