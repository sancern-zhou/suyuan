"""
记忆替换工具（replace_memory）

更新事实层（facts/*.md）中的既有事实。后台记忆整合器专用，不进任何交互面：
写入目标取自整合器运行上下文的记忆范围；常驻长期记忆（MEMORY.md）由会话
Agent 通过 edit_file 直接维护。
"""

from typing import Any, Dict
import asyncio
import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.agent.memory.curated_facts import fact_store_for

logger = structlog.get_logger(__name__)


class ReplaceMemoryTool(LLMTool):
    """
    记忆替换工具（写事实层 facts/*.md）

    使用场景：
    - 事实层中的信息已过时或被修正
    - 事实描述需要更新但不改变其身份
    """

    def __init__(self):
        super().__init__(
            name="replace_memory",
            description="更新事实层记忆（facts/*.md）中的既有事实",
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
            "name": "replace_memory",
            "description": "更新事实层记忆（facts/*.md）中的既有事实",
            "parameters": {
                "type": "object",
                "properties": {
                    "old_text": {
                        "type": "string",
                        "description": "要替换的旧内容（子串匹配）"
                    },
                    "new_text": {
                        "type": "string",
                        "description": "新的内容"
                    },
                    "category": {
                        "type": "string",
                        "enum": ["用户偏好", "领域知识", "模式方法论", "环境信息"],
                        "description": "事实类别（可选，用于精确匹配）"
                    }
                },
                "required": ["old_text", "new_text"]
            }
        }

    async def execute(
        self, old_text: str, new_text: str, category: str = None,
        context: Any = None, **kwargs
    ) -> Dict[str, Any]:
        """
        执行记忆替换

        Args:
            old_text: 要替换的旧内容
            new_text: 新的内容
            category: 事实类别（可选）
            context: 运行上下文（adapter 注入，携带记忆范围）

        Returns:
            执行结果
        """
        def _replace_sync() -> dict:
            store = fact_store_for(context)
            replacement = store.replace(old_text, new_text, category)
            result_payload = {
                "success": replacement == "replaced",
                "status": replacement,
                "summary": f"事实更新结果：{replacement}",
            }
            if replacement == "not_found":
                suggestions = store.suggest(old_text, category)
                if suggestions:
                    result_payload["error"] = (
                        "未找到匹配条目，请确认后使用以下候选的完整原文重试："
                        + "；".join(item["fact"] for item in suggestions)
                    )
                else:
                    # 无相近候选时也要给出可执行的下一步，否则模型只能反复改字重试
                    # （2026-12-16 实测同一会话 4 次 not_found）。常驻层 MEMORY.md
                    # 不属事实层，改它是另一个工具的事。
                    result_payload["error"] = (
                        "事实层没有与 old_text 匹配的条目：old_text 必须是既有条目的原文子串。"
                        "若要新增请用 remember_fact；只有目标内容属于常驻层 MEMORY.md 时才用"
                        " edit_file 修改该文件，不要继续用本工具试探。"
                    )
            return result_payload

        try:
            # 匹配、改写、候选建议都要扫描整个 facts 目录并等文件锁：整体放到
            # 线程里执行，避免阻塞事件循环。
            return await asyncio.to_thread(_replace_sync)

        except ValueError as exc:
            # 目标未绑定或非法：可纠正的输入问题，不按系统故障记栈。
            logger.warning("replace_memory_rejected", error=str(exc))
            return {
                "success": False,
                "error": str(exc),
                "summary": "记忆替换失败"
            }
        except Exception as e:
            logger.error(
                "failed_to_replace_memory",
                error=str(e),
                exc_info=True
            )
            return {
                "success": False,
                "error": str(e),
                "summary": "记忆替换失败"
            }
