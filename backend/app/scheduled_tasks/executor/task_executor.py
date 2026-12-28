"""
定时任务执行器
负责执行任务步骤，与ReAct Agent集成
"""
import asyncio
import contextlib
import json
import structlog
from datetime import datetime
from typing import Optional
from uuid import uuid4

from ..models.task import ScheduledTask
from ..models.event import TaskEvent
from ..models.execution import (
    TaskExecution,
    StepExecution,
    ExecutionStatus
)
from ..storage import TaskStorage, ExecutionStorage
from ..storage import DatabaseTaskResultStorage, task_result_db_enabled
from ..storage.task_case_storage import TaskCaseStorage
from ..history_learning import build_history_section, finalize_execution
from ..business_memory import read_business_memory
from ..result_extraction import extract_task_result
from ..conversation_persistence import ScheduledTaskConversationPersistence

logger = structlog.get_logger()

# 与 event_bus._sanitize_result 的日志截断上限保持一致量级：事件上下文超限时
# 仅保留摘要与文件路径字段，完整证据必须通过持久化文件传递。
EVENT_CONTEXT_MAX_CHARS = 8000
_COMPACT_VALUE_MAX_CHARS = 200
_COMPACT_CONTAINER_MAX_CHARS = 400
SCHEDULED_HISTORY_SEARCH_TOOL = "search_scheduled_task_history"
SCHEDULED_BROADCAST_TOOL = "broadcast_social_users"
# 事件发布方可在 payload 里携带一段可信参考文本（如诊断指引），任务执行器把它渲染成
# 独立区块（不参与事件上下文 JSON，不参与超限压缩，避免同一内容重复注入或被截断）。
# 本层只做通用渲染，不解释内容；是否携带、写什么由事件发布方决定，默认不携带。
TRUSTED_GUIDANCE_KEY = "trusted_guidance"
TRUSTED_GUIDANCE_TITLE = "## 可信指引（待核假设，不作证据）"
# 事件发布方可在 payload 里声明哪些键是可信入口（事件 ID、证据全景与增量入口等）。
# payload 超限被整体省略时，执行器独立保留这些键（小字段按原值），避免只剩知识或省略摘要。
TRUSTED_ENTRIES_KEY = "trusted_entries"
_TRUSTED_ENTRY_LIMIT = 8
_TRUSTED_ENTRY_MAX_CHARS = 240
_RENDER_CONTROL_KEYS = frozenset({TRUSTED_GUIDANCE_KEY, TRUSTED_ENTRIES_KEY})


def _trusted_entry_keys(payload) -> list:
    """payload 声明的可信入口键名（字符串列表，去重保序，限 8 个）；非法声明按空处理。"""
    keys = payload.get(TRUSTED_ENTRIES_KEY) if isinstance(payload, dict) else None
    if not isinstance(keys, list):
        return []
    ordered = [key for key in keys if isinstance(key, str) and key and key not in _RENDER_CONTROL_KEYS]
    return list(dict.fromkeys(ordered))[:_TRUSTED_ENTRY_LIMIT]


def task_model_scope(task: ScheduledTask):
    """任务指定了模型通道时，整次执行（智能体与工具内的模型调用）都走这条通道；没指定就不干预全局主配置。

    作用域内工具新建的 LLMService 也沿用这条链（keep_on_init），否则语义复核这类自己建实例的
    工具会把它悄悄改回默认模型。回退链仍取全局 LLM_FALLBACKS；模型档位另行叠加，思考开关不受影响。
    """

    from app.services.llm_service import llm_service

    provider = str(getattr(task, "llm_provider", None) or "").strip().lower()
    if not provider:
        return contextlib.nullcontext()
    return llm_service.use_provider_chain(
        provider, str(task.llm_model or "").strip() or None, None, keep_on_init=True
    )


def _is_path_like(value: str) -> bool:
    return "/" in value or "\\" in value


def _compact_value(value):
    """Shrink one payload entry: keep scalars, paths and short containers."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if len(value) <= _COMPACT_VALUE_MAX_CHARS or _is_path_like(value):
            return value
        return value[:_COMPACT_VALUE_MAX_CHARS] + "…<已截断>"
    if isinstance(value, list):
        if len(json.dumps(value, ensure_ascii=False, default=str)) <= _COMPACT_CONTAINER_MAX_CHARS:
            return value
        return f"<列表共 {len(value)} 项，已省略>"
    if isinstance(value, dict):
        if len(json.dumps(value, ensure_ascii=False, default=str)) <= _COMPACT_CONTAINER_MAX_CHARS:
            return value
        return {key: _compact_value(item) for key, item in value.items()}
    return str(value)


def _render_event_context(event) -> str:
    """Render trusted event context, compacting oversized payloads."""
    data = event.model_dump(mode="json")
    payload = data.get("payload")
    entry_keys: list = []
    if isinstance(payload, dict):
        entry_keys = _trusted_entry_keys(payload)
        if _RENDER_CONTROL_KEYS & payload.keys():
            # 可信指引在独立区块里出现一次（见 _build_task_prompt）；trusted_entries 是渲染控制键。
            # 两者都不进事件上下文 JSON。
            data["payload"] = {key: value for key, value in payload.items() if key not in _RENDER_CONTROL_KEYS}
    rendered = json.dumps(data, ensure_ascii=False, indent=2, default=str)
    if len(rendered) <= EVENT_CONTEXT_MAX_CHARS:
        return f"## 可信事件上下文\n{rendered}"
    note = (
        "注意：该事件 payload 过大，以上仅保留摘要、计数与文件路径等关键字段，"
        "超长字符串与大型列表已省略；完整证据必须通过 payload 中给出的文件路径"
        "（如 evidence_package_path）读取，不得凭空补写被省略的内容。"
    )
    data["payload"] = {key: _compact_value(value) for key, value in data.get("payload", {}).items()}
    rendered = json.dumps(data, ensure_ascii=False, indent=2, default=str)
    if len(rendered) > EVENT_CONTEXT_MAX_CHARS:
        # 整体省略也要保留发布方声明的可信入口（事件 ID、证据全景与增量入口、获准的详情入口）：
        # 小字段按原值保留，其余省略；没有声明或声明项全部过大时退回整体省略。
        kept = {
            key: data["payload"][key] for key in entry_keys
            if key in data["payload"]
            and len(json.dumps(data["payload"][key], ensure_ascii=False, default=str)) <= _TRUSTED_ENTRY_MAX_CHARS
        }
        if kept:
            data["payload"] = {**kept, "_omitted": "<payload 过大，其余字段已省略；声明的可信入口按原值保留>"}
            rendered = json.dumps(data, ensure_ascii=False, indent=2, default=str)
        if len(rendered) > EVENT_CONTEXT_MAX_CHARS:
            data["payload"] = "<payload 过大，已整体省略，请使用事件关联的持久化文件>"
            rendered = json.dumps(data, ensure_ascii=False, indent=2, default=str)
    return f"## 可信事件上下文\n{rendered}\n\n{note}"


def build_runtime_custom_tool_registry(tool_names):
    """Validate and freeze the selected global tools for one custom task run."""
    from app.agent.tool_adapter import get_react_agent_tool_registry
    from app.services.lifecycle_manager import get_tool_registry
    from ..custom_agent import build_custom_tool_registry

    return build_custom_tool_registry(
        tool_names,
        get_tool_registry(),
        get_react_agent_tool_registry(),
    )


class ScheduledTaskExecutor:
    """定时任务执行器"""

    def __init__(
        self,
        task_storage: TaskStorage,
        execution_storage: ExecutionStorage,
        agent_factory: Optional[callable] = None,
        conversation_persistence=None,
        task_result_storage=None,
    ):
        self.task_storage = task_storage
        self.execution_storage = execution_storage
        self.agent_factory = agent_factory  # 用于创建ReAct Agent实例
        self.conversation_persistence = (
            conversation_persistence or ScheduledTaskConversationPersistence()
        )
        self.task_result_storage = task_result_storage or DatabaseTaskResultStorage()
        self._persisted_execution_ids: set[str] = set()
        self._case_storages: dict[str, TaskCaseStorage] = {}

    def _get_case_storage(self, task: ScheduledTask) -> TaskCaseStorage | None:
        """任务专属历史记忆存储；任务关闭 history_learning 时返回 None。"""
        if not task.history_learning.enabled:
            return None
        storage = self._case_storages.get(task.task_id)
        if storage is None:
            storage = TaskCaseStorage(task.task_id)
            self._case_storages[task.task_id] = storage
        return storage

    def _runtime_extra_tool_names(self, task: ScheduledTask) -> list[str]:
        """Tools automatically available only inside this scheduled task run.

        ``read_file`` is mandatory for every agent scheduled task: task evidence
        packages are persisted as project-relative files and both prompts and
        skills instruct the agent to read them directly. Without it the agent
        only sees the inline event clues and silently reports captured evidence
        as missing.

        ``submit_task_review`` is an optional tool: prompts and skills decide
        when a human-confirmable review card is warranted, so tasks never have
        to declare it in ``tool_names`` and tasks that produce no reviews
        simply never call it.
        """
        names: list[str] = ["read_file", "submit_task_review"]
        if task.broadcast_enabled:
            names.append(SCHEDULED_BROADCAST_TOOL)
        if (
            task.history_learning.enabled
            and task.execution_mode != "workflow"
            and task.history_learning.active_retrieval_enabled
        ):
            names.append(SCHEDULED_HISTORY_SEARCH_TOOL)
        return list(dict.fromkeys(names))

    def _runtime_metadata(
        self,
        task: ScheduledTask,
        execution: TaskExecution,
        business_memory: dict | None = None,
    ) -> dict:
        """System-only metadata injected into ExecutionContext for tools."""
        scheduled: dict = {
            "task_id": task.task_id,
            "task_name": task.name,
            "execution_id": execution.execution_id,
            "tags": list(task.tags or []),
            "history_learning": task.history_learning.model_dump(mode="json"),
            "result_requirements": [rule.model_dump(mode="json") for rule in task.result_requirements],
            "model_tier": task.model_tier,
            "allow_archived_review_reopen": task.allow_archived_review_reopen,
            "review_subject_bound": bool(task.review_subject_attribute),
            "expected_subject_id": (execution.event_attributes or {}).get(task.review_subject_attribute) if task.review_subject_attribute else None,
        }
        if business_memory is not None:
            # 执行轨迹据此定位实际注入的业务记忆版本；候选生成成功不等于已注入。
            scheduled["business_memory"] = business_memory
        return {"scheduled_task": scheduled}

    @staticmethod
    def _read_business_memory(task: ScheduledTask, event: TaskEvent | None) -> dict:
        """业务记忆读取结果；读取自身故障只降级为空，不改变任务行为。"""
        try:
            read = read_business_memory(task, event)
        except Exception as error:  # noqa: BLE001 - 记忆读取不得中断执行
            logger.warning("scheduled_task_business_memory_read_crashed", task_id=task.task_id, error=str(error))
            read = None
        audit = dict(read.audit) if read is not None else {
            "task_id": task.task_id, "mode": str(task.business_memory.mode.value), "version": None,
            "injected_entries": 0, "chars": 0, "skipped": {}, "reason": "read_crashed",
        }
        return {"section": read.section if read is not None else None, "audit": audit}

    async def execute_task(
        self,
        task: ScheduledTask,
        event: TaskEvent | None = None,
        update_stats: bool = True,
        broadcast_user_names: list[str] | None = None,
        trigger_type: str | None = None,
    ) -> TaskExecution:
        """执行任务"""
        # 为整个任务创建统一的 session_id（保持所有步骤的上下文连续）
        task_session_id = self._generate_session_id(task.task_id)

        # 创建执行记录
        execution = TaskExecution(
            execution_id=self._generate_execution_id(task.task_id),
            task_id=task.task_id,
            task_name=task.name,
            session_id=task_session_id,  # ✅ 保存 session_id
            status=ExecutionStatus.RUNNING,
            started_at=datetime.now(),
            total_steps=1,
            # 手动触发的执行没有对应的计划槽位，不能把下一个 cron 时间标成 scheduled_time
            scheduled_time=task.next_run_at if (event is None and trigger_type is None) else None,
            trigger_type=trigger_type or ("event" if event else "scheduled"),
            event_id=event.event_id if event else None,
            event_type=event.event_type if event else None,
            event_attributes=event.attributes if event else {},
        )

        # 保存执行记录（执行存储走 run_db 阻塞等待，下放线程避免卡住 worker 事件循环）
        await asyncio.to_thread(self.execution_storage.create, execution)
        logger.info(
            f"Started execution: {execution.execution_id} for task: {task.name}, "
            f"session_id: {task_session_id}"
        )

        # 历史执行记忆：任务专属案例库 + 长期记忆（不跨任务共享）
        case_storage = self._get_case_storage(task)
        history_section = (
            await asyncio.to_thread(build_history_section, task, case_storage, event=event)
            if case_storage is not None else None
        )
        # 业务记忆是独立链路：从本任务合格业务案例归纳，关闭旧执行历史时仍可读取。
        business_read = await asyncio.to_thread(self._read_business_memory, task, event)
        business_audit = business_read["audit"]
        logger.info(
            "scheduled_task_business_memory_read",
            execution_id=execution.execution_id,
            **business_audit,
        )
        runtime_extra_tool_names = self._runtime_extra_tool_names(task)
        # 即使执行中途失败/超时，也已收集到部分执行材料，供收尾时入案例库
        collected: dict = {}

        # Event-driven tasks may target a dedicated mode while retaining a
        # shared scheduled-task definition for compatibility.
        execution_mode = str((event.attributes if event else {}).get("agent_mode") or task.execution_mode)
        is_workflow = execution_mode == "workflow"
        try:
            if is_workflow:
                from ..workflow_tasks import execute_workflow_task

                workflow_result = await asyncio.wait_for(
                    execute_workflow_task(
                        task, execution, event=event, history_section=history_section
                    ),
                    timeout=task.timeout_seconds,
                )
                execution.steps.append(StepExecution(
                    step_id="workflow",
                    status=ExecutionStatus.SUCCESS,
                    agent_prompt=f"workflow:{task.workflow_name}",
                    agent_response=workflow_result.get("final_message")
                    or workflow_result.get("summary", ""),
                    result_data_ids=workflow_result.get("data_ids", []),
                    tool_calls=[{
                        "tool": task.workflow_name,
                        "success": True,
                        **(workflow_result.get("tool_call_details") or {}),
                    }],
                ))
                execution.completed_steps += 1
                # 工作流结论进入历史学习案例库，与 Agent 执行同口径收尾。
                collected.update({
                    "summary": workflow_result.get("final_message")
                    or workflow_result.get("summary", ""),
                    "workflow_result": workflow_result,
                    "tool_calls": execution.steps[-1].tool_calls,
                })
                await asyncio.to_thread(self.execution_storage.update, execution)
                # 只有工作流正常返回且未抛异常时才算执行成功。
                if execution.status == ExecutionStatus.RUNNING:
                    execution.status = ExecutionStatus.SUCCESS
            else:
                shared_agent = None
                if execution_mode == "custom":
                    if not self.agent_factory:
                        raise RuntimeError("Agent factory not configured")
                    runtime_tool_names = list(task.tool_names or [])
                    for tool_name in runtime_extra_tool_names:
                        if tool_name not in runtime_tool_names:
                            runtime_tool_names.append(tool_name)
                    fixed_tools = build_runtime_custom_tool_registry(runtime_tool_names)
                    shared_agent = self.agent_factory(
                        tool_registry=fixed_tools,
                        enable_memory=False,
                    )

                # 一个任务就是一次完整的 Agent 执行：Agent 自行规划工具调用，
                # 只受任务级 timeout_seconds 约束。
                prompt = self._build_task_prompt(
                    task.prompt,
                    task=task,
                    event=event,
                    execution=execution,
                    execution_id=execution.execution_id,
                            broadcast_user_names=broadcast_user_names,
                            history_section=history_section,
                            business_section=business_read["section"],
                        )
                from app.services.llm_service import llm_service

                with (
                    llm_service.use_model_tier(task.model_tier),
                    task_model_scope(task),
                    llm_service.use_opencode_session(
                        f"scheduled-{execution.execution_id}"
                    ),
                ):
                    result = await asyncio.wait_for(
                        self._run_agent(
                            prompt, task_session_id,
                            manual_mode=execution_mode,
                            task=task, execution=execution, agent=shared_agent,
                            collected=collected,
                            extra_tool_names=runtime_extra_tool_names,
                            runtime_metadata=self._runtime_metadata(task, execution, business_audit),
                        ),
                        timeout=task.timeout_seconds,
                    )
                execution.steps.append(self._result_to_execution(result, prompt, "task"))
                execution.completed_steps += 1
                await asyncio.to_thread(self.execution_storage.update, execution)

                # 只有工作流或 Agent 正常返回且未抛异常时才算执行成功。
                if execution.status == ExecutionStatus.RUNNING:
                    execution.status = ExecutionStatus.SUCCESS

        except asyncio.TimeoutError:
            execution.status = ExecutionStatus.TIMEOUT
            execution.error_message = f"Task timeout after {task.timeout_seconds}s"
            logger.error(
                "scheduled_task_timeout",
                task_id=task.task_id,
                timeout_seconds=task.timeout_seconds,
            )
        except Exception as e:
            logger.error(f"Task execution failed: {e}", exc_info=True)
            execution.status = ExecutionStatus.FAILED
            execution.error_message = str(e)

        finally:
            # 完成执行
            execution.completed_at = datetime.now()
            execution.duration_seconds = (
                execution.completed_at - execution.started_at
            ).total_seconds()

            try:
                if not is_workflow and execution.execution_id not in self._persisted_execution_ids:
                    await self.conversation_persistence.ensure_terminal_session(
                        task=task,
                        execution=execution,
                    )
                if not is_workflow and (execution.execution_id in self._persisted_execution_ids or execution.session_id):
                    await self.conversation_persistence.publish_conversation(
                        task=task,
                        execution=execution,
                    )
            except Exception as publish_error:
                execution.status = ExecutionStatus.FAILED
                execution.error_message = (
                    f"Scheduled conversation publication failed: {publish_error}"
                )
            finally:
                self._persisted_execution_ids.discard(execution.execution_id)

            # 历史记忆收尾：案例入库与长期记忆维护完成前，本次执行不算结束；
            # 收尾自身失败只记录告警，不改变执行结果。
            result_case = None
            if case_storage is not None:
                try:
                    result_case = await finalize_execution(
                        task=task,
                        execution=execution,
                        event=event,
                        agent_result=collected,
                        storage=case_storage,
                    )
                except Exception as learn_error:  # noqa: BLE001 - 收尾失败只降级不中断执行
                    logger.warning(
                        "scheduled_task_history_finalize_failed",
                        task_id=task.task_id,
                        execution_id=execution.execution_id,
                        error=str(learn_error),
                    )

            # 结构化执行结论入库：时间/城市/站点/污染物/结论/图片/文档路径。
            # 写入失败只降级记录，不影响执行状态。
            try:
                await asyncio.to_thread(
                    self._persist_task_result,
                    task=task,
                    execution=execution,
                    event=event,
                    agent_result=collected,
                    case=result_case,
                )
            except Exception as result_error:  # noqa: BLE001 - 结论入库失败不改变执行结果
                logger.warning(
                    "scheduled_task_result_persist_failed",
                    task_id=task.task_id,
                    execution_id=execution.execution_id,
                    error=str(result_error),
                )

            # 保存最终状态
            await asyncio.to_thread(self.execution_storage.update, execution)

            # 更新任务统计
            if update_stats:
                await asyncio.to_thread(
                    self.task_storage.update_run_stats,
                    task_id=task.task_id,
                    success=(execution.status == ExecutionStatus.SUCCESS),
                    next_run_at=None  # 由调度器更新
                )

            logger.info(
                f"Execution completed: {execution.execution_id}, "
                f"status: {execution.status}, "
                f"duration: {execution.duration_seconds:.2f}s"
            )

        return execution

    def _result_to_execution(self, result: dict, prompt: str, step_id: str = "task") -> StepExecution:
        return StepExecution(
            step_id=step_id,
            status=ExecutionStatus.SUCCESS,
            agent_prompt=prompt,
            agent_response=result.get("summary", ""),
            result_data_ids=result.get("data_ids", []),
            result_visuals=result.get("visuals", []),
            agent_thoughts=result.get("thoughts", []),
            tool_calls=result.get("tool_calls", []),
            iterations=result.get("iterations", 0),
        )

    @staticmethod
    async def _assistant_task_context(task):
        """Use persisted server ownership, never the scheduled prompt, for identity."""
        from app.auth.models import CurrentUser
        from app.conversations.dependencies import get_conversation_catalog
        from app.conversations.schemas import ConversationSource
        from app.social.assistant_identity import assistant_account_context
        from app.social.web_assistant import assistant_personal_context, web_assistant_context

        if task is None or not task.owner_user_id or task.owner_user_id == "system":
            # 旧版允许无归属的 assistant 定时任务（owner 缺省 system）。
            # 缺归属只降级为不带个人上下文执行，不能让整次执行硬失败——
            # 否则超时/部分产物语义会被 PermissionError 掩盖。
            logger.warning(
                "assistant_task_context_skipped_without_owner",
                task_id=getattr(task, "task_id", None),
            )
            return {}, None
        user = CurrentUser(
            id=task.owner_user_id,
            username=task.owner_username,
            display_name=task.owner_display_name,
        )
        source = (
            await get_conversation_catalog().find(task.source_session_id)
            if task.source_session_id else None
        )
        if source is not None and source.owner_user_id != user.id:
            raise PermissionError("助手计划来源与归属不匹配")
        context = (
            assistant_personal_context(user.id)
            if source is not None and source.source == ConversationSource.SOCIAL
            else web_assistant_context(user)
        )
        return context, assistant_account_context(user)

    async def _run_agent(
        self,
        prompt: str,
        session_id: str,
        manual_mode: str,
        task: ScheduledTask | None = None,
        execution: TaskExecution | None = None,
        agent=None,
        collected: dict | None = None,
        extra_tool_names: list[str] | None = None,
        runtime_metadata: dict | None = None,
    ) -> dict:
        """
        运行Agent步骤

        Args:
            prompt: Agent提示词
            session_id: 会话ID（保持整个任务的上下文连续）

        Returns:
            包含执行结果的字典
        """
        if not self.agent_factory:
            raise RuntimeError("Agent factory not configured")

        # custom 模式由任务执行器创建一个固定工具集的 Agent 并在所有步骤间复用。
        agent = agent or self.agent_factory()

        submit_tool = self._inject_submit_result(agent, manual_mode)

        selected_skill_context = None
        if task is not None and task.skill_id:
            from app.agent.selection_context import load_skill_selection

            selection = load_skill_selection(task.skill_id)
            selected_skill_context = selection.content

        logger.info(
            f"Running agent step with session_id: {session_id}, "
            f"prompt: {prompt[:100]}..."
        )

        knowledge_base_ids = None
        if task is not None and task.knowledge_base_binding:
            from app.knowledge_base.project_bindings import resolve_project_knowledge_base_ids

            knowledge_base_ids = await resolve_project_knowledge_base_ids(
                task.knowledge_base_binding
            )
            if not knowledge_base_ids:
                logger.warning(
                    "scheduled_task_knowledge_base_unavailable",
                    task_id=task.task_id,
                    binding=task.knowledge_base_binding,
                )

        # 收集Agent响应
        data_ids = []
        visuals = []
        summary_parts = []
        thoughts = []
        tool_calls = []
        iterations = 0
        display_history = [{
            "type": "user",
            "content": prompt,
            "timestamp": datetime.now().isoformat(),
        }]
        live_persistence = getattr(
            self.conversation_persistence,
            "persist_running_agent_session",
            None,
        )

        create_live_session = getattr(
            self.conversation_persistence,
            "create_running_agent_session",
            None,
        )
        if callable(create_live_session) and task is not None and execution is not None:
            try:
                await create_live_session(
                    task=task,
                    execution=execution,
                    display_history=display_history,
                )
                logger.info(
                    "scheduled_agent_live_session_created",
                    execution_id=execution.execution_id,
                    session_id=session_id,
                )
            except Exception as persist_error:  # noqa: BLE001 - visibility must not fail the task
                logger.warning(
                    "scheduled_agent_live_session_creation_failed",
                    execution_id=execution.execution_id,
                    session_id=session_id,
                    error=str(persist_error),
                )

        async def persist_live_transcript() -> None:
            if (
                not callable(live_persistence)
                or task is None
                or execution is None
            ):
                return
            try:
                persisted = bool(await live_persistence(
                    agent=agent,
                    task=task,
                    execution=execution,
                    display_history=display_history,
                ))
                if persisted:
                    logger.info(
                        "scheduled_agent_live_session_updated",
                        execution_id=execution.execution_id,
                        session_id=session_id,
                    )
            except Exception as persist_error:  # noqa: BLE001 - live visibility must not fail the task
                logger.warning(
                    "scheduled_agent_live_session_publish_failed",
                    execution_id=execution.execution_id,
                    session_id=session_id,
                    error=str(persist_error),
                )

        assistant_context = {}
        metadata = dict(runtime_metadata or {})
        if manual_mode == "assistant":
            assistant_context, account = await self._assistant_task_context(task)
            if account:
                metadata["authenticated_account"] = account

        if submit_tool is not None:
            prompt = (
                prompt
                + "\n\n## 结构化交付要求\n完成取数与计算后，必须调用 submit_result 工具提交结构化结果"
                  "（字段结构见工具定义），随后用一句话简述结论即可结束。"
            )

        # ✅ 执行Agent分析，传入 session_id 以复用上下文
        analysis_error: BaseException | None = None
        try:
            async for event in agent.analyze(
                prompt,
                session_id=session_id,
                manual_mode=manual_mode,
                session_storage_mode=("custom" if manual_mode == "custom" else "assistant"),
                selected_skill_context=selected_skill_context,
                knowledge_base_ids=knowledge_base_ids,
                extra_tool_names=extra_tool_names or [],
                runtime_metadata=metadata,
                long_term_memory=getattr(task, "long_term_memory", True),
                **assistant_context,
            ):
                event_type = event.get("type")
                event_data = event.get("data") if isinstance(event.get("data"), dict) else {}

                if event_type in {"thought", "tool_use", "tool_result"}:
                    frontend_message = {
                        "type": event_type,
                        "data": event_data,
                        "timestamp": event_data.get("timestamp") or datetime.now().isoformat(),
                    }
                    if event_type == "thought":
                        frontend_message["content"] = event_data.get("thought") or event.get("content", "")
                    elif event_type == "tool_use":
                        tool_name = event_data.get("tool_name") or event.get("tool_name", "")
                        frontend_message["content"] = f"调用工具: {tool_name}" if tool_name else "执行行动"
                    else:
                        result = event_data.get("result")
                        if isinstance(result, dict):
                            frontend_message["content"] = result.get("summary_text") or result.get("summary") or "获得结果"
                        else:
                            frontend_message["content"] = str(result or event.get("summary") or "获得结果")
                    display_history.append(frontend_message)
                    if event_type == "tool_result":
                        await persist_live_transcript()

                if event_type in {"complete", "agent_finish", "final_response"}:
                    await persist_live_transcript()

                # 记录思考过程
                if event_type == "thought":
                    thought = event_data.get("thought") or event.get("content", "")
                    if thought:
                        thoughts.append(thought)

                # 记录工具调用
                elif event_type in {"tool_call", "tool_use"}:
                    tool_name = event_data.get("tool_name") or event.get("tool_name", "")
                    tool_args = event_data.get("input") or event.get("args", {})
                    tool_calls.append({
                        "tool": tool_name,
                        "args": tool_args,
                        "timestamp": datetime.now().isoformat()
                    })

                # 记录工具结果
                elif event_type == "tool_result":
                    result = event_data.get("result")
                    if tool_calls:
                        tool_calls[-1]["success"] = not event_data.get("is_error", False)
                        tool_calls[-1]["result"] = result or event.get("summary", "")
                        from app.scheduled_tasks.result_extraction import declared_file_paths
                        tool_calls[-1]["media"] = declared_file_paths(result)

                elif event_type == "iteration":
                    iterations = event.get("iteration", 0)
                elif event_type == "data_saved":
                    data_id = event.get("data_id")
                    if data_id:
                        data_ids.append(data_id)
                elif event_type == "visual_generated":
                    visual = event.get("visual")
                    if visual:
                        visuals.append(visual)
                elif event_type == "final_response":
                    summary_parts[:] = [event.get("content", "")]
                elif event_type == "agent_finish":
                    summary_parts[:] = [event.get("answer") or event_data.get("answer", "")]
                elif event_type == "complete":
                    data = event.get("data") or {}
                    summary_parts[:] = [data.get("answer") or data.get("response") or ""]
                elif event_type == "fatal_error":
                    error = event_data.get("error") or event.get("error") or "Agent execution failed"
                    raise RuntimeError(error)
        except BaseException as error:
            analysis_error = error
            display_history.append({
                "type": "error",
                "content": str(error) or type(error).__name__,
                "timestamp": datetime.now().isoformat(),
            })
            raise
        finally:
            final_answer = "\n".join(summary_parts)
            if final_answer:
                display_history.append({
                    "type": "final",
                    "role": "assistant",
                    "content": final_answer,
                    "data": {"answer": final_answer},
                    "timestamp": datetime.now().isoformat(),
                })
            # 中途失败/超时也能保留已收集的执行材料，供历史记忆收尾使用
            if collected is not None:
                collected.update({
                    "summary": final_answer,
                    "data_ids": list(data_ids),
                    "visuals": list(visuals),
                    "thoughts": list(thoughts),
                    "tool_calls": list(tool_calls),
                    "iterations": iterations,
                })
            if task is not None and execution is not None:
                try:
                    persisted = await self.conversation_persistence.persist_agent_session(
                        agent=agent,
                        task=task,
                        execution=execution,
                        display_history=display_history,
                    )
                except Exception as persist_error:
                    if analysis_error is None:
                        raise
                    # 取消/超时已在向外传播，此时 transcript 校验失败不应掩盖原始错误，
                    # 否则 wait_for 的 TimeoutError 会被替换成 FAILED 且报错信息失真。
                    logger.error(
                        "scheduled_agent_session_persist_failed_after_abort",
                        execution_id=execution.execution_id,
                        error=str(persist_error),
                    )
                else:
                    if persisted:
                        self._persisted_execution_ids.add(execution.execution_id)

        # 结果契约闸门：要求结构化交付的任务没有成功提交就按失败收口，
        # 文本结论不构成业务交付（熔断收尾曾以假成功掩盖这类空转）。
        self._enforce_result_contract(task, submit_tool, agent, tool_calls)

        submitted_payload = (
            getattr(submit_tool, "submitted_result", None) if submit_tool is not None else None
        )
        summary = "\n".join(summary_parts)
        if isinstance(submitted_payload, dict) and not summary.strip():
            import json as _json

            summary = _json.dumps(submitted_payload, ensure_ascii=False)
        return {
            "summary": summary,
            "structured_result": submitted_payload if isinstance(submitted_payload, dict) else None,
            "data_ids": data_ids,
            "visuals": visuals,
            "thoughts": thoughts,
            "tool_calls": tool_calls,
            "iterations": iterations
        }

    @staticmethod
    def _enforce_result_contract(task, submit_tool, agent, tool_calls) -> None:
        """声明了 result_requirements 的任务整轮未成功提交 → 抛错按失败处理。

        无进展熔断/步数耗尽的收尾是停工具后的纯文本总结：结论留在会话文本里，
        执行却记 success、事件认领 succeeded，工单停在待研判且不重试
        （2026-12-17/19 江苏工单审核连续复现）。闸门只约束"任务声明了结果契约
        且运行里有提交工具可用"的执行；两者都不满足的运行（纯报表、工作流）
        不受影响。异常沿 execute_task 的既有失败路径落库：执行 failed、认领
        failed、统计记败、案例库按失败沉淀。
        """
        if task is None or not task.result_requirements:
            return
        registry = getattr(getattr(agent, "executor", None), "tool_registry", None)
        names = {
            name
            for name, tool in (registry or {}).items()
            if getattr(tool, "expects_submission", False)
        }
        if submit_tool is not None:
            names.add("submit_result")
        if not names:
            return
        submitted = bool(getattr(submit_tool, "submitted_result", None)) or any(
            isinstance(call, dict) and call.get("tool") in names and call.get("success")
            for call in tool_calls
        )
        if not submitted:
            raise RuntimeError(
                "结果契约未满足：本轮未成功调用提交工具（" + "、".join(sorted(names))
                + "），没有可交付的结构化结果；会话中的文本结论不构成业务交付。"
            )

    @staticmethod
    def _inject_submit_result(agent, manual_mode: str | None):
        """固定工作流叶子模式的 deliver 阶段会清空工具到只剩 submit_result。

        定时任务以叶子模式执行时必须注入交付工具，否则子 Agent 无法把
        已取到的数据结构化回传（结果丢失）；submit_result 在阶段白名单
        中豁免，交付后模型仍可输出一句话结论。
        """
        if not manual_mode or manual_mode == "custom":
            return None
        try:
            from app.agent.workflow.mode_workflows import get_mode_workflow

            if get_mode_workflow(manual_mode) is None:
                return None
            from app.tools.agent_tools.submit_result_tool import SubmitResultTool

            registry = getattr(getattr(agent, "executor", None), "tool_registry", None)
            if not isinstance(registry, dict) or "submit_result" in registry:
                return registry.get("submit_result") if isinstance(registry, dict) else None
            submit_tool = SubmitResultTool({"type": "object", "additionalProperties": True})
            registry["submit_result"] = submit_tool
            return submit_tool
        except Exception as exc:
            logger.warning("scheduled_submit_result_inject_failed", mode=manual_mode, error=str(exc))
            return None

    @staticmethod
    def _build_task_prompt(
        prompt: str,
        task: ScheduledTask,
        event: TaskEvent | None = None,
        execution: "TaskExecution | None" = None,
        execution_id: str | None = None,
        broadcast_user_names: list[str] | None = None,
        history_section: str | None = None,
        business_section: str | None = None,
    ) -> str:
        sections = [prompt]
        if "submit_task_review" in (task.tool_names or []):
            subject_hint = ""
            if task.review_subject_attribute and execution is not None:
                expected_subject = (execution.event_attributes or {}).get(task.review_subject_attribute)
                if expected_subject:
                    subject_hint = (
                        f"本任务绑定业务编号为 {expected_subject}："
                        "subject_id 和 event_id 都必须原样填写该编号，不得使用其他 ID。"
                    )
            sections.append(
                "需要人工确认或处置的分析结论，统一调用 submit_task_review 提交待办；"
                "使用稳定业务编号 subject_id 和明确 category，按工具结构填写结论、检查项、数据影响与证据。"
                + subject_hint
                + "证据 evidence 的 path 必须是本次执行保存在项目数据目录内的真实文件路径。"
                "工具成功保存才表示已创建待办；普通回复、任务执行成功不会生成待办。无需人工处理的任务不提交。"
            )
        sections.append(
            """## 后台定时任务执行约束
- 本次是后台无人值守的定时任务执行；任务名称、任务描述、执行指令、调度和筛选条件均视为用户已提前配置并确认。
- 最终回复的第一行必须是一句话业务结论（不超过80字）：直接给出业务判定与关键数据（如污染物、浓度、偏差、判定原因）；禁止用“任务已完成”“报告已出具”“报告ID”等流程性表述充当结论；补充说明从第二行开始。若任务提示词明确要求最终回复为严格 JSON，则本条不适用。
- 不要以“请确认”“等待用户确认”“确认后继续”等形式中途结束；需要计划、自检或复核时，在本次执行内自行完成后继续下一步。
- 如果任务流程要求调用子 Agent 审核、复核或生成交接产物，必须在本次执行内直接调用并等待工具返回，不要先向用户展示方案等待确认。
- 如果工具结果明确存在 manual_review、report_ready=false 或无法自动判断的业务项，按工具结果说明未完成自动出具正式报告的原因并正常交付当前可用产物，不要等待在线确认。"""
        )
        if task.result_requirements:
            import json
            sections.append("## 结果字段要求\n提交工具前必须满足以下配置。sections.xxx 表示详情区块中 key=xxx 的字段；"
                            "allowed_values 为空表示自由文本。校验失败请按错误修正并重新提交。\n"
                            + json.dumps([rule.model_dump(mode="json") for rule in task.result_requirements], ensure_ascii=False))
        if history_section:
            sections.append(history_section)
        if business_section:
            sections.append(business_section)
        if event is not None:
            guidance = (event.payload or {}).get(TRUSTED_GUIDANCE_KEY)
            if isinstance(guidance, str) and guidance.strip():
                sections.append(f"{TRUSTED_GUIDANCE_TITLE}\n{guidance.strip()}")
            sections.append(_render_event_context(event))
        if execution_id:
            sections.append(
                "## 本次执行标识\n"
                f"execution_id: {execution_id}\n"
                "本次执行生成的报告包 ID 必须包含此 execution_id；同一事件的重试必须生成独立报告，"
                "不得覆盖其他执行已经生成的报告文件。"
            )
        if task.broadcast_enabled:
            names = ", ".join(broadcast_user_names or [])
            sections.append(
                """## 输出与投递约束
- 完成任务后调用 `broadcast_social_users` 发送结果。
- 目标微信用户名称：%s
- `target_user_names` 使用上述名称；生成的附件必须使用上游工具返回的最终成品资源路径（例如 create_report_package 的 resources 中的 DOCX/PDF），禁止把 `report.qmd`/`file_path` 源文件当作正式报告附件，也禁止自行拼接路径。
- 广播内容涉及具体站点或污染物时，同步填写工具的 `station_name` 和 `pollutant` 参数（站点用全名），供 App 端按站点/污染物筛选广播。
- 广播工具执行完成后，正常简要说明执行结果，不需要返回 JSON。""" % names
            )
        return "\n\n".join(sections)

    def _persist_task_result(
        self,
        *,
        task: ScheduledTask,
        execution: TaskExecution,
        event: TaskEvent | None,
        agent_result: dict | None,
        case: dict | None,
    ) -> None:
        if not task_result_db_enabled():
            return
        result = extract_task_result(
            execution=execution,
            event=event,
            agent_result=agent_result,
            case=case,
        )
        self.task_result_storage.upsert(result)

    def _generate_execution_id(self, task_id: str) -> str:
        """生成执行ID"""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        short_uuid = str(uuid4())[:8]
        return f"exec_{task_id}_{timestamp}_{short_uuid}"

    def _generate_session_id(self, task_id: str) -> str:
        """
        生成会话ID（用于 ReAct Agent 上下文管理）

        Args:
            task_id: 任务ID

        Returns:
            格式: scheduled_task_{task_id}_{timestamp}_{uuid}
        """
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        short_uuid = str(uuid4())[:8]
        return f"scheduled_task_{task_id}_{timestamp}_{short_uuid}"
