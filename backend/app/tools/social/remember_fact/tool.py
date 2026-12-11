"""
记忆添加工具（remember_fact）

把稳定事实写入事实层（facts/*.md，带来源、适用条件与可选失效日期，过期自动
遗忘）。后台记忆整合器专用，不进任何交互面：写入目标取自整合器运行上下文的
记忆范围；常驻长期记忆（MEMORY.md）由会话 Agent 通过 edit_file 直接维护。
"""

from typing import Any, Dict
import asyncio
import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.agent.memory.curated_facts import fact_store_for

logger = structlog.get_logger(__name__)


class RememberFactTool(LLMTool):
    """
    记忆添加工具（写事实层 facts/*.md）

    使用场景：
    - 后台记忆整合器把值得长期保留的稳定事实写入事实层
    - 时间敏感信息必须携带 valid_until
    """

    def __init__(self):
        super().__init__(
            name="remember_fact",
            description="写入事实层记忆（facts/*.md；带来源与适用条件，可选失效日期，过期自动遗忘）",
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
            "name": "remember_fact",
            "description": "写入事实层记忆（facts/*.md；带来源与适用条件，可选失效日期，过期自动遗忘）",
            "parameters": {
                "type": "object",
                "properties": {
                    "fact": {
                        "type": "string",
                        "description": "要记住的事实（简洁明确，一句话）"
                    },
                    "category": {
                        "type": "string",
                        "enum": ["用户偏好", "领域知识", "模式方法论", "环境信息"],
                        "description": "事实类别"
                    },
                    "source_ref": {"type": "string", "description": "来源消息或会话引用，必须可核验。"},
                    "applies_when": {"type": "string", "description": "该事实适用的模式、任务或条件。"},
                    "valid_until": {"type": "string", "description": "可选失效日期，格式 YYYY-MM-DD；时间敏感信息必填。"}
                },
                "required": ["fact", "category", "source_ref", "applies_when"]
            }
        }

    async def execute(
        self, fact: str, category: str, source_ref: str = "", applies_when: str = "",
        valid_until: str = "", context: Any = None, **kwargs
    ) -> Dict[str, Any]:
        """
        执行记忆添加

        Args:
            fact: 要记住的事实
            category: 事实类别
            source_ref: 来源消息或会话引用
            applies_when: 适用的模式、任务或条件
            valid_until: 可选失效日期（YYYY-MM-DD）
            context: 运行上下文（adapter 注入，携带记忆范围）

        Returns:
            执行结果
        """
        def _add() -> dict:
            return fact_store_for(context).add(
                fact=fact,
                category=category,
                source_ref=source_ref,
                applies_when=applies_when,
                valid_until=valid_until,
            )

        try:
            # 事实库要扫描并解析整个 facts 目录、等文件锁、fsync 落盘：全是阻塞
            # 调用，必须离开事件循环，否则整合期间会把整个 web worker 卡住。
            result = await asyncio.to_thread(_add)
            return {"success": True, "summary": f"记忆事实{result['status']}: {fact[:50]}", **result}

        except ValueError as exc:
            # 目标未绑定或非法、事实校验不过（缺来源、失效日期已过）：可纠正的输入问题。
            logger.warning("remember_fact_rejected", error=str(exc))
            return {
                "success": False,
                "error": str(exc),
                "summary": "记忆添加失败"
            }
        except Exception as e:
            logger.error(
                "failed_to_remember_fact",
                error=str(e),
                exc_info=True
            )
            return {
                "success": False,
                "error": str(e),
                "summary": "记忆添加失败"
            }
