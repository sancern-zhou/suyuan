"""Inspect and control real personal child/workflow executions."""

import structlog

from app.tools.base import LLMTool, ToolCategory
from app.utils.argument_coercion import coerce_number


class ManageAssistantRunsTool(LLMTool):
    def __init__(self, service=None):
        self.service = service
        description = (
            "管理本人的办公或专业委派运行：list/get 查询真实运行，result 分页读取完整结果，"
            "cancel 请求停止，steer 向仍接受输入的单个办公子 Agent 补充文本要求。"
            "使用委派返回的 assistant_run_id/run_id，不是长期事项或调度计划 ID。"
            "get 支持 wait_seconds 阻塞等待到终态——需要等结果时一次 get 传 wait_seconds（如 120），"
            "禁止对同一 running 运行反复无等待地查询。"
            "补充要求或停止仅在 accepted=true 时受理；再次查询才能确认结束。"
            "unknown 表示执行器状态无法确认，不代表完成，不能自动重跑。"
        )
        super().__init__(
            name="manage_assistant_runs",
            description=description,
            summary="跟踪本人委派的后台运行：查状态、读结果、取消、补充要求。",
            category=ToolCategory.TASK_MANAGEMENT,
            requires_context=True,
            function_schema={
                "name": "manage_assistant_runs",
                "description": description,
                "parameters": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "get", "result", "cancel", "steer"],
                        },
                        "run_id": {"type": "string"},
                        "wait_seconds": {
                            "type": "number",
                            "minimum": 0,
                            "maximum": 600,
                            "description": (
                                "仅 action=get 生效：阻塞等待该运行到终态再返回（0-600 秒，默认 0 不等待）。"
                                "委派未完成时传 wait_seconds 一次等待，代替反复轮询。"
                            ),
                        },
                        "message": {"type": "string", "maxLength": 20000},
                        "offset": {"type": "integer", "minimum": 0},
                        "limit": {"type": "integer", "minimum": 1, "maximum": 20000},
                    },
                    "required": ["action"],
                },
            },
        )

    async def execute(
        self,
        context=None,
        action=None,
        run_id=None,
        message=None,
        offset=0,
        limit=None,
        wait_seconds=0,
        data_context_manager=None,
        **kwargs,
    ):
        try:
            from app.social.assistant_runs import AssistantRunService

            if kwargs or getattr(context, "runtime_mode", None) != "assistant":
                raise PermissionError("只允许当前助手会话管理本人的委派")
            limit = limit if limit is not None else (12000 if action == "result" else 20)
            # 数字可能以字符串送达（历史轨迹实测 wait_seconds="180"、limit="20000"）：
            # 按数值读，读不出数字的原样交给下面的校验报错。
            offset = coerce_number(offset)
            limit = coerce_number(limit)
            if (
                type(offset) is not int
                or offset < 0
                or type(limit) is not int
                or not 1 <= limit <= 20000
            ):
                raise ValueError("分页参数无效")
            wait_seconds = 0 if wait_seconds is None else coerce_number(wait_seconds)
            if not isinstance(wait_seconds, (int, float)) or isinstance(wait_seconds, bool):
                raise ValueError("wait_seconds 须为数字")
            wait_seconds = float(wait_seconds)
            if not 0 <= wait_seconds <= 600:
                raise ValueError("wait_seconds 须在 0-600 秒之间")
            service = self.service or AssistantRunService()
            data = await service.command(
                context,
                action=action,
                run_id=run_id,
                message=message,
                offset=offset,
                limit=limit,
                wait_seconds=wait_seconds,
            )
            return {"success": True, "status": "success", "data": data}
        except (ValueError, PermissionError) as exc:
            return {"success": False, "status": "failed", "error": str(exc)}
        except Exception:
            structlog.get_logger(__name__).exception("assistant_run_operation_failed")
            return {
                "success": False,
                "status": "failed",
                "error": "委派状态服务暂不可用，未自动重试执行",
            }
