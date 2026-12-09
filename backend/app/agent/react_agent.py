"""
ReAct Agent - 主类

真正的 Agent 架构：LLM 自主决策，动态工具调用，无固定工作流。

核心特点：
1. 真正的 ReAct 循环：Thought → Action → Observation
2. LLM 自主决策：每一步由 LLM 决定做什么
3. 动态工具选择：根据需要调用工具，不执行固定流程
4. 三层记忆系统：Working + Session + LongTerm
5. 上下文管理：自动压缩、外部化、RAG增强
"""

from typing import TYPE_CHECKING, Dict, Any, AsyncGenerator, Optional, Tuple, List
from datetime import datetime, timedelta
import uuid
import structlog
import asyncio
import hashlib
import json

from .memory.hybrid_manager import HybridMemoryManager
from .core.loop import ReActLoop
from .core.planner import ReActPlanner
from .core.executor import ToolExecutor
from .runtime.mode_capabilities import WEB_ASSISTANT_HIDDEN_TOOLS, supports_native_multimodal
from .runtime.session_advisory_lock import serialize_agent_session
from .resources.runtime import (
    event_turn_sequence,
    persist_tool_result_resources,
    resource_error_event,
)
from .resources.resource_service import SessionResourceService, StoredResource
from .resources.resource_map import project_agent_resource_map, resource_access_path
from app.utils.path_config import get_data_registry
from .selection_context import (
    resource_refs_to_current_turn_context,
    resource_refs_to_runtime_attachments,
)

if TYPE_CHECKING:
    from .memory.unified_memory_manager import UnifiedMemoryManager

logger = structlog.get_logger()

# 保留个人长期记忆与档案的模式：召回个人记忆、注入 USER.md 档案与个人偏好名称。
# 助手已重新定位为面向环境监测分析和运维管理的智能体，不保留人格与个人事管理，
# 因此不在其列。
PERSONAL_MEMORY_MODES = {"enforcement_exam"}
# 会话按用户隔离存储的模式：个人记忆模式之外，加上使用外部传入
# assistant_memory_store 的助手模式（只借用其用户隔离的会话存储）。
USER_ISOLATED_SESSION_MODES = PERSONAL_MEMORY_MODES | {"assistant"}
# 注入个人记忆召回（MEMORY.md 全文 + facts 索引）的模式。助手已恢复显式自维护
# 个人记忆：每轮注入该用户工作区的两层记忆，由会话 Agent 用 edit_file（MEMORY.md）
# 与 remember_fact/replace_memory/remove_memory（facts）自行维护；不接入后台
# 自动整合（unified_user_id 恒为 None，整合调度对本模式不可达）。
MEMORY_RECALL_MODES = PERSONAL_MEMORY_MODES | {"assistant"}
HUMAN_FEEDBACK_DETAILS_MARKER = "本次反馈明细（请据此总结经验）："
MEMORY_CONSOLIDATION_BATCH_SIZE = 10
MEMORY_CONSOLIDATION_TRIGGER_COUNT = 50
MEMORY_TOOL_NAMES = {"remember_fact", "replace_memory", "remove_memory"}


def _memory_message_hash(message: Dict[str, Any]) -> str:
    payload = json.dumps(message, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _consolidation_facts_notes(mode: str, user_id: Optional[str]) -> str:
    """Fact-layer pointer for one consolidation batch; empty when it cannot be read."""

    from .memory.curated_facts import facts_lookup_notes

    try:
        return facts_lookup_notes(mode, user_id)
    except (ValueError, OSError) as exc:
        # 现状读不到不应让整合停摆：没有清单时整合器仍可按 MEMORY.md 判重后写入。
        logger.warning("consolidation_facts_overview_unavailable", mode=mode, error=str(exc))
        return ""


def _is_human_feedback_resume(user_query: str) -> bool:
    """Identify the generic UI handoff that should trigger immediate Agent consolidation."""

    return str(user_query or "").lstrip().startswith("【人工反馈续跑】")


def _human_feedback_learning_mode(user_query: str, fallback: str) -> str:
    """Return the producer mode selected for Agent-driven feedback learning."""

    text = str(user_query or "")
    if not _is_human_feedback_resume(text):
        return fallback
    marker_index = text.find(HUMAN_FEEDBACK_DETAILS_MARKER)
    if marker_index < 0:
        return fallback
    payload_text = text[marker_index + len(HUMAN_FEEDBACK_DETAILS_MARKER):].lstrip()
    try:
        payload, _end = json.JSONDecoder().raw_decode(payload_text)
    except (TypeError, ValueError, json.JSONDecodeError):
        return fallback
    learning_mode = payload.get("learning_mode") if isinstance(payload, dict) else None
    if not isinstance(learning_mode, str) or not learning_mode.strip():
        return fallback
    learning_mode = learning_mode.strip()
    if learning_mode in USER_ISOLATED_SESSION_MODES or learning_mode == "memory_consolidator":
        return fallback
    try:
        from app.agent.prompts.tool_registry import get_tools_by_mode

        get_tools_by_mode(learning_mode)
    except (ImportError, ValueError):
        return fallback
    return learning_mode


def _contains_explicit_memory_signal(messages: List[Dict[str, Any]]) -> bool:
    """Detect successful or attempted direct memory operations in recent turns."""
    for message in reversed(messages[-20:]):
        if not isinstance(message, dict):
            continue
        names = set()
        for key in ("name", "tool_name"):
            value = message.get(key)
            if isinstance(value, str):
                names.add(value)
        tool_calls = message.get("tool_calls") or message.get("content")
        if isinstance(tool_calls, list):
            for item in tool_calls:
                if not isinstance(item, dict):
                    continue
                function = item.get("function")
                if isinstance(function, dict):
                    names.add(function.get("name"))
                names.add(item.get("name"))
                names.add(item.get("tool_name"))
        if names & MEMORY_TOOL_NAMES:
            return True
    return False


class ReActAgent:
    """
    ReAct Agent - 大气环境数据查询与分析智能体

    真正的 Agent 实现（完全LLM自主决策）：
    - ✅ LLM 理解用户意图，自主决策每一步行动
    - ✅ 按需调用工具，不执行不需要的步骤
    - ✅ 动态适应简单和复杂查询
    - ✅ 多专家系统路由由LLM的NLP意图解析决定
    - ✅ 工具参数选择（如forward_simulation）由LLM根据查询自动决定
    - ❌ 无关键词匹配决策
    - ❌ 无固定工作流
    - ❌ 无硬编码规则
    """

    REPORT_FINAL_REVIEW_PROMPT = (
        "请再进行一次复核：如果上一轮是报告生成任务，请确认报告内容与数据、用户要求一致；"
        "如果上一轮是报告审核任务，请确认审核结论与报告内容、数据证据一致。特别检查边界情况，"
        "例如排名并列、Top N截取规则、时间范围、统计口径、新旧标准、同比环比方向、"
        "缺失值处理、单位和表文一致性等。新标准需要使用报告视图的 "
        "pM2_5_Decimal、pM2_5_Decimal_Compare、o3_8h / O3_8h、AQI达标率字段。"
        "涉及空气质量较好/较差或 PM2.5/PM10/O3 较低/较高城市排名、排名并列、Top N截取规则时，"
        "必须使用 `analyze_city_pollutant_rankings` 进行排名分析，不要用模型自行排序，也不要用 "
        "`execute_python` 临时复刻排名规则。"
        "如发现问题，请指出需要修正的地方；"
        "如无明显问题，请简要说明复核通过。"
        "这是自动复核轮，回复中不要输出 `<!-- report_final_complete -->` 标记，不要再次触发自动复核。"
    )

    REPORT_FINAL_COMPLETE_MARKER = "<!-- report_final_complete -->"

    @staticmethod
    def _resolve_report_final_review_prompt() -> str:
        """Return the report auto-review prompt for the active project.

        项目可声明自己的复核要点（声环境等非大气项目不得继承大气排名与
        PM2.5 新标准字段）；未声明时沿用共享默认。
        """
        from app.agent.prompts.project_prompt import (
            load_project_report_final_review_prompt,
        )

        try:
            override = load_project_report_final_review_prompt()
        except Exception as exc:
            logger.warning("report_final_review_prompt_load_failed", error=str(exc))
            override = None
        return override or ReActAgent.REPORT_FINAL_REVIEW_PROMPT

    @staticmethod
    async def _resolve_host_plugins(
        manual_mode: Optional[str],
        assistant_user_preferences: Optional[dict],
        entry_id: Optional[str] = None,
    ) -> Optional[Any]:
        """插件宿主模式：按「项目默认 + 用户覆盖」解析本轮生效的插件工具集。

        项目未声明 ``backend.plugins``、或该模式不是插件宿主时返回 None（零行为
        变化）。清单读取与注册表核验是同步文件/内存操作，放线程执行，不占事件循环。
        """
        if not manual_mode:
            return None
        from app.agent.plugins.runtime import resolve_host_plugins

        overrides = (assistant_user_preferences or {}).get("plugin_enabled")
        resolution = await asyncio.to_thread(
            resolve_host_plugins,
            manual_mode,
            overrides if isinstance(overrides, dict) else None,
            entry_id=entry_id,
        )
        if resolution is None:
            return None
        logger.info(
            "host_plugins_resolved",
            mode=manual_mode,
            entry=entry_id,
            enabled=[plugin.id for plugin in resolution.enabled.plugins],
            auto_enabled=list(resolution.auto_enabled),
            over_budget=list(resolution.over_budget),
        )
        return resolution.enabled

    @staticmethod
    def _select_auto_profile(
        manual_mode: Optional[str],
    ) -> Optional[str]:
        """Select the Auto capability profile for an Agent mode.

        Enforcement-exam conversations are deliberately routed through the
        configured Flash chain (rather than the default Auto primary model),
        while native image/attachment handling remains independent.
        """
        if manual_mode == "enforcement_exam":
            return "flash"
        return None

    @staticmethod
    def _build_attachment_reference_context(
        attachments: List[Dict[str, Any]],
    ) -> str:
        if not attachments:
            return ""
        lines = ["", "", "**本轮会话资源**："]
        for index, attachment in enumerate(attachments, 1):
            label = "图片" if attachment.get("type") == "image" else "文件"
            name = attachment.get("name") or "attachment"
            resource_id = attachment.get("resource_id") or attachment.get("ref_id")
            lines.append(f"{index}. {label}: {name}")
            if resource_id:
                lines.append(f"   会话资源: {resource_id}")
        return "\n".join(lines)

    @staticmethod
    def _apply_session_store_entry_for_persistence(session, entry: Dict[str, Any]) -> None:
        """Apply non-transcript runtime state to a persisted Session.

        SessionMemory is an LLM runtime context and may be compacted or restored
        from only part of the DB transcript. It can seed an empty transcript for
        non-API callers, but it must not overwrite an existing persisted history.
        """
        from dataclasses import asdict, is_dataclass

        display_history_persisted = bool(entry.get("display_history_persisted"))
        memory_manager = entry.get("memory") if isinstance(entry, dict) else None
        if memory_manager and hasattr(memory_manager, "session") and not display_history_persisted:
            runtime_turns = getattr(memory_manager.session, "conversation_history", [])
            runtime_history = [
                asdict(turn) if is_dataclass(turn) else turn
                for turn in runtime_turns
            ]
            if runtime_history and not session.conversation_history:
                session.conversation_history = runtime_history
                logger.debug(
                    "conversation_history_seeded_from_runtime_memory",
                    session_id=session.session_id,
                    message_count=len(runtime_history),
                )
            elif runtime_history:
                logger.info(
                    "runtime_history_not_persisted_over_existing_db_history",
                    session_id=session.session_id,
                    runtime_count=len(runtime_history),
                    persisted_count=len(session.conversation_history),
                )

        if entry.get("has_error"):
            session.error = {
                "type": entry.get("error_type", "unknown"),
                "message": entry.get("error_message", "Unknown error"),
                "timestamp": datetime.now().isoformat()
            }

    def export_runtime_session(
        self,
        session_id: str,
        *,
        query: str,
        mode: str,
    ):
        """Export a direct-call runtime as a complete persistable Session."""
        entry = self._session_store.get(session_id)
        if entry is None:
            return None

        from app.agent.session.models import Session

        session = Session(
            session_id=session_id,
            query=query,
            metadata={"mode": mode},
        )
        self._apply_session_store_entry_for_persistence(session, entry)
        return session

    @staticmethod
    def _set_mode_memory_tool_context(
        manual_mode: str,
        memory_tool_mode: str,
        user_identifier: str = "global",
    ) -> None:
        """Set memory tool context without clobbering a consolidator target mode."""
        from app.tools.social.remember_fact.tool import (
            RememberFactTool,
            _memory_context as _remember_fact_context,
        )
        from app.tools.social.replace_memory.tool import (
            ReplaceMemoryTool,
            _memory_context as _replace_memory_context,
        )
        from app.tools.social.remove_memory.tool import (
            RemoveMemoryTool,
            _memory_context as _remove_memory_context,
        )
        from app.tools.utility.agent_case_library_tool import AgentCaseLibraryTool

        # Only task-local contexts may identify a consolidator's target.
        current_modes = {
            context.get()[0]
            for context in (
                _remember_fact_context,
                _replace_memory_context,
                _remove_memory_context,
            )
        }
        has_existing_target_mode = any(
            mode and mode != "memory_consolidator"
            for mode in current_modes
        )
        if manual_mode == "memory_consolidator":
            if has_existing_target_mode:
                logger.debug(
                    "memory_consolidator_preserved_target_memory_context",
                    memory_tool_mode=memory_tool_mode,
                    existing_modes=sorted(mode for mode in current_modes if mode),
                )
                return
            # 找不到任何目标模式时不落笔 memory_consolidator：调用方
            # （_background_memory_consolidation）本应先行设置目标模式，
            # 缺失说明时序异常，保持上下文原样并告警，工具侧另有拒绝兜底。
            logger.warning(
                "memory_consolidator_missing_target_memory_context",
                memory_tool_mode=memory_tool_mode,
            )
            return

        RememberFactTool.set_memory_context(memory_tool_mode, user_identifier)
        ReplaceMemoryTool.set_memory_context(memory_tool_mode, user_identifier)
        RemoveMemoryTool.set_memory_context(memory_tool_mode, user_identifier)
        AgentCaseLibraryTool.set_case_context(memory_tool_mode)
        logger.debug(
            "mode_memory_tool_context_set",
            mode=manual_mode,
            memory_tool_mode=memory_tool_mode,
            user_identifier=user_identifier,
        )

    def __init__(
        self,
        max_iterations: Optional[int] = None,  # None = 无步数上限（对齐 ZCode），靠上下文压缩续跑
        max_working_memory: int = 20,
        working_context_limit: int = 50000,
        large_data_threshold: int = 1000,
        tool_registry: Optional[Dict] = None,
        session_ttl_hours: int = 12,
        enable_memory: bool = True,  # ✅ 新增：默认启用记忆
        memory_manager: Optional["UnifiedMemoryManager"] = None  # ✅ 新增
    ):
        """
        初始化 ReAct Agent

        Args:
            max_iterations: 最大迭代次数（None 表示不设步数上限，靠上下文压缩续跑）
            max_working_memory: 工作记忆最大迭代数（默认20，详细记录）
            working_context_limit: 工作记忆拼接的上下文字符上限
            large_data_threshold: 大数据阈值（字符数）
            tool_registry: 工具注册表（可选）
            session_ttl_hours: 会话空闲时间，超时将自动清理（小时）
            enable_memory: 是否启用长期记忆（默认True）
            memory_manager: 统一记忆管理器（可选，如果不提供则自动创建）
        """
        self.max_iterations = max_iterations
        self.max_working_memory = max_working_memory
        self.working_context_limit = working_context_limit
        self.large_data_threshold = large_data_threshold
        self._session_ttl = timedelta(hours=session_ttl_hours) if session_ttl_hours > 0 else None
        self._session_store: Dict[str, Dict[str, Any]] = {}
        # ✅ 改用细粒度锁（按 session_id 分组），不同 session 可以并发
        self._session_locks: Dict[str, asyncio.Lock] = {}
        self._global_lock = asyncio.Lock()  # 用于保护 _session_locks 字典本身
        self._memory_consolidation_locks: Dict[str, asyncio.Lock] = {}
        self._memory_consolidation_tasks: Dict[str, asyncio.Task] = {}
        self._memory_consolidation_pending: Dict[str, Dict[tuple[str, str], bool]] = {}
        self._memory_consolidation_state_lock = asyncio.Lock()

        # ✅ 新增：记忆管理器
        self.enable_memory = enable_memory
        self.memory_manager = memory_manager

        if enable_memory and not memory_manager:
            from .memory.unified_memory_manager import UnifiedMemoryManager
            self.memory_manager = UnifiedMemoryManager()
            logger.info("unified_memory_manager_created")

        # 初始化工具执行器
        self.executor = ToolExecutor(tool_registry=tool_registry)

        # 初始化 LLM 规划器
        self.planner = ReActPlanner(tool_registry=tool_registry)

        # 将planner注入到executor中（用于call_sub_agent）
        self.executor.llm_planner = self.planner

        # 注册工作流工具（延迟注册需要依赖注入的工具）
        self._register_workflow_tools()

        logger.info(
            "react_agent_initialized",
            max_iterations=max_iterations,
            max_working_memory=max_working_memory,
            working_context_limit=working_context_limit,
            tool_count=len(self.executor.tool_registry),
            enable_memory=enable_memory
        )

    def _register_workflow_tools(self):
        """
        注册工作流工具到工具注册表

        工作流工具已通过 workflow_tool 模块自动注册，
        此方法保留用于未来需要依赖注入的工作流工具。
        """
        # 工作流工具现在通过 app.tools.workflow 模块自动注册
        # 复杂的工作流（standard_analysis_workflow、quick_tracing_workflow）已删除
        # 现在使用任务清单驱动的流程（Agent 读取 md 模板 + Task 工具）
        pass

    @serialize_agent_session
    async def analyze(
        self,
        user_query: str,
        session_id: Optional[str] = None,
        enhance_with_history: bool = True,
        max_iterations: Optional[int] = None,
        reset_session: bool = False,
        knowledge_base_ids: Optional[list] = None,
        enable_reasoning: bool = False,
        is_interruption: bool = False,
        initial_messages: Optional[List[Dict[str, Any]]] = None,
        manual_mode: Optional[str] = None,
        attachments: Optional[List[Dict[str, Any]]] = None,
        selected_skill_context: Optional[str] = None,
        fixed_policy_context: Optional[str] = None,
        selected_resource_refs: Optional[List[StoredResource]] = None,
        user_identifier: Optional[str] = None,  # ✅ 新增：用户标识（可选）
        assistant_memory_store: Optional[Any] = None,  # ✅ 新增：社交模式外部传入的memory_store（用户隔离）
        assistant_user_preferences: Optional[dict] = None,  # 社交模式用户偏好（仅保留个人记忆的模式使用）
        assistant_user_context: Optional[str] = None,  # 社交模式用户上下文（USER.md 内容，仅保留个人记忆的模式使用）
        board_context: Optional[Dict[str, Any]] = None,  # 画板模式 draw.io 上下文
        map_context: Optional[Dict[str, Any]] = None,  # 问数模式地图交互上下文
        skip_auto_followup: bool = False,  # 自动复核轮显式跳过再次触发
        cancel_event: Optional[Any] = None,
        session_storage_mode: Optional[str] = None,
        extra_tool_names: Optional[List[str]] = None,
        runtime_metadata: Optional[Dict[str, Any]] = None,
        plugin_publish_grant: Optional[Dict[str, Any]] = None,
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        分析用户查询（主入口）

        Args:
            user_query: 用户自然语言查询
            session_id: 会话ID（可选，用于会话恢复）
            enhance_with_history: 是否使用长期记忆增强
            max_iterations: 本次执行的最大迭代数
            reset_session: 是否强制重置会话
            knowledge_base_ids: 知识库ID列表（暂未启用，预留参数）
            enable_reasoning: 是否启用思考模式（默认False，启用后会显示LLM的推理过程，适用于MiniMax等支持思考模式的模型）
            is_interruption: 是否为用户中断后的对话（用户暂停后继续对话时为True）
            initial_messages: 历史消息列表（用于会话恢复，继续之前的对话）
            manual_mode: 双模式架构（assistant | expert，None则使用默认expert模式）
            attachments: 附件列表 [{file_id, name, type, url}]
            user_identifier: 用户标识（用于跨会话记忆，可选）
            assistant_memory_store: 社交模式外部传入的memory_store（已含用户隔离），避免社交模式走UnifiedMemoryManager的共享路径
            assistant_user_preferences: 社交模式用户偏好配置（仅保留个人记忆的模式使用，如执法备考的助教名称）
            assistant_user_context: 社交模式用户上下文内容（USER.md，仅保留个人记忆的模式使用，包含用户档案信息）
            extra_tool_names: 本次运行临时追加暴露的工具名，不修改模式默认工具白名单
            plugin_publish_grant: 用户确认某次对外发布调用后的一次性授权（仅插件宿主模式使用，见 app/agent/plugins/runtime.py）

        Yields:
            流式事件：
            - type: "start" | "thought" | "action" | "observation" | "complete" | "error"
            - data: 事件数据
        """
        # ✅ 新增：构建user_id（根据用户反馈）
        memory_store = None
        memory_context = ""
        unified_user_id = None
        memory_tool_mode = manual_mode or "expert"
        memory_snapshot_created = False
        active_run_id = None

        if self.enable_memory and manual_mode in USER_ISOLATED_SESSION_MODES and assistant_memory_store is None:
            raise ValueError("Assistant memory requires a user-scoped memory store")

        # 用户隔离会话：使用外部传入的 assistant_memory_store，不走 UnifiedMemoryManager。
        if self.enable_memory and manual_mode in USER_ISOLATED_SESSION_MODES and assistant_memory_store is not None:
            memory_store = assistant_memory_store
            try:
                memory_store.create_snapshot()
                memory_snapshot_created = True
            except Exception as e:
                logger.warning("failed_to_create_memory_snapshot", error=str(e))

            # 个人记忆召回：档案模式（exam）与显式自维护的助手模式。
            if manual_mode in MEMORY_RECALL_MODES:
                try:
                    from .memory.active_memory_retriever import build_memory_context

                    # 记忆注入要读 MEMORY.md 并扫描/加锁整个 facts 目录，放到线程里
                    # 执行；to_thread 会带上当前 context，快照语义不变。
                    memory_context = await asyncio.to_thread(
                        build_memory_context,
                        memory_store=assistant_memory_store,
                        query=user_query,
                        recent_messages=initial_messages or [],
                    )
                except ModuleNotFoundError as e:
                    logger.warning("active_memory_retriever_missing_fallback", error=str(e))
                    memory_context = assistant_memory_store.get_memory_context()
            unified_user_id = None  # 用户隔离会话不走通用记忆整合

        elif self.enable_memory and manual_mode and manual_mode not in USER_ISOLATED_SESSION_MODES:
            # 非社交模式不按用户隔离；统一使用模式级共享记忆。
            unified_user_id = "global"
            memory_mode = manual_mode or "expert"
            memory_tool_mode = memory_mode

            # ✅ 加载记忆上下文（用于系统提示词注入，不修改user_query）
            memory_context = None
            if unified_user_id:
                memory_store = await self.memory_manager.get_user_memory(
                    user_id=unified_user_id,
                    mode=memory_mode
                )
                memory_store.create_snapshot()
                memory_snapshot_created = True
                from .memory.active_memory_retriever import build_memory_context
                memory_context = await asyncio.to_thread(
                    build_memory_context, memory_store, user_query
                )

        # ✅ 统一：记录记忆注入日志
        if memory_context:
            memory_file_path = str(memory_store.memory_file.resolve()) if memory_store else ""
            logger.info(
                "memory_context_prepared",
                user_id=unified_user_id or "social_external",
                mode=manual_mode,
                context_length=len(memory_context),
                memory_file_path=memory_file_path,
                memory_preview=memory_context[:200] if memory_context else ""
            )

        runtime_attachments = []
        current_turn_resource_context = ""

        if selected_resource_refs:
            current_turn_resource_context = resource_refs_to_current_turn_context(
                selected_resource_refs
            )

        if selected_resource_refs and supports_native_multimodal(manual_mode):
            runtime_attachments.extend(
                resource_refs_to_runtime_attachments(selected_resource_refs)
            )

        # 当前调用使用附件实体；提示词只保留稳定会话资源身份，不复制路径或临时 URL。
        if attachments and len(attachments) > 0:
            runtime_attachments.extend(dict(att) for att in attachments)
            user_query += self._build_attachment_reference_context(attachments)

            logger.info(
                "attachment_resources_added_to_query",
                count=len(attachments),
                attachment_types=[a.get("type") for a in attachments],
                resource_ids=[
                    a.get("resource_id") or a.get("ref_id")
                    for a in attachments
                ],
            )

        if supports_native_multimodal(manual_mode):
            logger.info(
                "current_turn_multimodal_attachments_prepared",
                session_id=session_id,
                mode=manual_mode,
                selected_resource_count=len(selected_resource_refs or []),
                image_count=sum(
                    1
                    for attachment in runtime_attachments
                    if isinstance(attachment, dict) and attachment.get("type") == "image"
                ),
            )

        actual_session_id, memory_manager, created_new = await self._get_or_create_session(
            session_id,
            reset_session,
            manual_mode=manual_mode,
            storage_mode=session_storage_mode or manual_mode,
        )
        # 对外发布的一次性授权只经 analyze 参数传入，不留在 Agent 侧会话元数据里：
        # 否则本轮结束保存会把用过的授权带回元数据（见 app/agent/plugins/runtime.py）。
        agent_session_metadata = getattr(getattr(memory_manager, "session", None), "metadata", None)
        if isinstance(agent_session_metadata, dict):
            from app.agent.plugins.runtime import PUBLISH_GRANT_METADATA_KEY

            agent_session_metadata.pop(PUBLISH_GRANT_METADATA_KEY, None)
        resource_service = SessionResourceService.database()
        run_planner = ReActPlanner(
            tool_registry=self.planner.tool_registry,
            llm_client=self.planner.llm_service,
            max_context_turns=self.planner.max_context_turns,
        )
        run_executor = self.executor.clone_for_run(
            memory_manager,
            llm_planner=run_planner,
        )
        run_executor.runtime_metadata = dict(runtime_metadata or {})
        # Child turns inherit tool-context metadata. Consume this request-only flag here,
        # so a delegation cannot inherit the privilege even if its target mode changes.
        web_requested = run_executor.runtime_metadata.pop("web_assistant_interactive", None)
        web_assistant_interactive = (
            web_requested is True
            and manual_mode == "assistant"
            and not run_executor.runtime_metadata.get("scheduled_task")
            and not run_executor.runtime_metadata.get("background")
            and not run_executor.runtime_metadata.get("agent_depth")
        )
        run_executor.web_assistant_interactive = web_assistant_interactive
        # 入口预设只在 Web 助手生效；其它入口与模式看不到这层配置。
        assistant_entry = (
            run_executor.runtime_metadata.get("assistant_entry") if web_assistant_interactive else None
        )
        if manual_mode in {"assistant", "office"}:
            from app.agent.prompts.tool_registry import get_tools_by_mode

            allowed = set(get_tools_by_mode(manual_mode)) | {"submit_result"}
            if manual_mode == "assistant":
                # Child executors receive their own policy-filtered registry;
                # the coordinator itself cannot execute those tools.
                run_executor.delegation_tool_registry = dict(run_executor.tool_registry)
            run_executor.tool_registry = {
                name: tool for name, tool in run_executor.tool_registry.items()
                if name in allowed
            }
            extra_tool_names = [name for name in (extra_tool_names or []) if name in allowed]
        run_executor.runtime_mode = manual_mode or "expert"
        run_executor.session_storage_mode = session_storage_mode or manual_mode
        run_executor.user_identifier = user_identifier
        run_executor.assistant_memory_store = memory_store if manual_mode == "assistant" else None
        run_executor.plugin_publish_grant = None
        if web_assistant_interactive:
            if isinstance(plugin_publish_grant, dict):
                run_executor.plugin_publish_grant = plugin_publish_grant
            plugin_tools = await self._resolve_host_plugins(
                manual_mode, assistant_user_preferences, entry_id=assistant_entry
            )
            if plugin_tools is not None:
                from app.agent.plugins.runtime import inject_plugin_tools

                inject_plugin_tools(run_executor, plugin_tools)
            for name in WEB_ASSISTANT_HIDDEN_TOOLS:
                run_executor.tool_registry.pop(name, None)
        latest_resource_version: int | None = None
        resource_failures: list[dict[str, Any]] = []
        published_resource_ids: list[str] = []
        published_resource_group_ids: set[str] = set()
        consolidation_message_start = (
            len(memory_manager.session.get_messages_for_llm()) if memory_manager else 0
        )

        # ✅ 创建记忆快照
        # 社交模式：使用外部传入的 assistant_memory_store
        # 其他模式：通过 UnifiedMemoryManager 获取
        if self.enable_memory and memory_store and not memory_snapshot_created:
            try:
                memory_store.create_snapshot()  # 创建独立副本
                memory_snapshot_created = True
            except Exception as e:
                logger.warning("failed_to_create_memory_snapshot", error=str(e))

        # None 显式表达"无上限"；仅未传（None）时回退实例默认（通常也是 None=无限）
        iteration_limit = (
            max_iterations if max_iterations is not None else self.max_iterations
        )

        logger.info(
            "analysis_started",
            session_id=actual_session_id,
            query=user_query[:100],
            iteration_limit=iteration_limit,
            reused_session=not created_new,
            mode="react",
            manual_mode=manual_mode or "expert",
            knowledge_base_ids=knowledge_base_ids  # 记录知识库ID
        )

        try:
            auto_profile = self._select_auto_profile(manual_mode)
            run_executor.llm_model_chain = self.planner.llm_service.resolve_model_chain(
                auto_profile=auto_profile,
            )
            # 使用标准 ReAct 循环（LLM 自主决策调用工具）
            # 工具池包括：
            # - 原子工具（基础能力）
            # - 工作流工具（高级能力）
            # - 任务清单驱动流程（Agent 读取 md 模板 + Task 工具）
            react_loop = ReActLoop(
                memory_manager=memory_manager,
                llm_planner=run_planner,
                tool_executor=run_executor,
                max_iterations=iteration_limit,
                stream_enabled=True,
                is_interruption=is_interruption,
                enable_reasoning=enable_reasoning,
                knowledge_base_ids=knowledge_base_ids,  # ✅ 传递知识库ID列表
                cancel_event=cancel_event,
                attachments=runtime_attachments if supports_native_multimodal(manual_mode) else None,
                auto_profile=auto_profile,
                extra_tool_names=list(dict.fromkeys(extra_tool_names or [])),
            )

            react_loop.context_builder.web_assistant_interactive = web_assistant_interactive
            if web_assistant_interactive and assistant_entry:
                from config.settings import settings
                from app.agent.plugins.loader import assistant_entry_view

                entry_view = assistant_entry_view(settings.project_id, assistant_entry)
                if entry_view:
                    react_loop.context_builder.assistant_entry_prompt = entry_view.prompt
                    react_loop.context_builder.first_turn_evidence = entry_view.first_turn_evidence
            run_executor.configure_resource_tracking(
                service=resource_service,
                context_builder=react_loop.context_builder,
                query=user_query,
            )

            try:
                resource_page = await resource_service.list_resources(actual_session_id, limit=500)
                if resource_page.resources:
                    react_loop.context_builder.session_resource_context = project_agent_resource_map(
                        resource_page.resources,
                        query=user_query,
                    )
                    # 历史以资源 ID 落库；喂 LLM 前需把 ID 投影回路径标记。
                    # 会话恢复时（新进程、无运行期映射）用目录回填。
                    from app.agent.resources.resource_service import inline_chart_path

                    chart_map = getattr(
                        getattr(memory_manager, "session", None),
                        "chart_path_by_resource_id",
                        None,
                    )
                    if isinstance(chart_map, dict):
                        for stored in resource_page.resources:
                            chart_path = inline_chart_path(stored)
                            if chart_path:
                                chart_map[stored.resource_id] = chart_path
                    # Bridge durable catalog files (uploads etc.) into the sandbox
                    # staging allowlist so execute_python can open them without
                    # relying on code-string path scanning.
                    authorized_paths = []
                    registry_root = str(get_data_registry())
                    for stored in resource_page.resources:
                        access_path = resource_access_path(stored)
                        if access_path and access_path.startswith(registry_root):
                            authorized_paths.append(access_path)
                    if authorized_paths:
                        run_executor.set_authorized_input_paths(authorized_paths)
                        logger.info(
                            "session_input_paths_authorized",
                            session_id=actual_session_id,
                            count=len(authorized_paths),
                        )
            except Exception as exc:
                logger.error("session_resource_context_load_failed", session_id=actual_session_id, error=str(exc))

            if current_turn_resource_context:
                react_loop.context_builder.current_turn_resource_context = (
                    current_turn_resource_context
                )

            if selected_skill_context:
                react_loop.context_builder.selected_skill_context = selected_skill_context
                logger.info(
                    "selected_skill_context_set",
                    session_id=actual_session_id,
                    context_length=len(selected_skill_context),
                )
            if fixed_policy_context:
                react_loop.context_builder.fixed_policy_context = fixed_policy_context
                logger.info(
                    "fixed_policy_context_set",
                    session_id=actual_session_id,
                    context_length=len(fixed_policy_context),
                )

            # ✅ 设置记忆上下文到上下文构建器（用于系统提示词注入）
            if memory_context:
                react_loop.context_builder.memory_context = memory_context
                logger.debug(
                    "memory_context_set_to_context_builder",
                    context_length=len(memory_context)
                )

            if manual_mode == "board":
                effective_board_context = dict(board_context or {})
                effective_board_context["current_request_images"] = [
                    {
                        "name": attachment.get("name") or attachment.get("filename") or "image",
                        "mime_type": attachment.get("mime_type") or attachment.get("content_type") or "image",
                        "source": "current_turn_upload",
                    }
                    for attachment in runtime_attachments
                    if isinstance(attachment, dict) and attachment.get("type") == "image"
                ]
                react_loop.context_builder.board_context = effective_board_context
                logger.info(
                    "board_context_set_to_context_builder",
                    has_current_xml=bool(effective_board_context.get("current_xml") or effective_board_context.get("currentXml")),
                    current_xml_length=len(effective_board_context.get("current_xml") or effective_board_context.get("currentXml") or ""),
                    selected_count=len(effective_board_context.get("selected_cells") or effective_board_context.get("selectedCells") or []),
                    current_request_image_count=len(effective_board_context["current_request_images"]),
                )

            # 客户端来源标记（web/app）：随 runtime_metadata 透传，包括子Agent，
            # 上下文构建器据此渲染 <client_channel>，供模式提示词做端侧差异分支。
            react_loop.context_builder.client_channel = str(
                (runtime_metadata or {}).get("client_channel") or ""
            ).strip().lower() or None
            react_loop.context_builder.session_storage_mode = session_storage_mode or manual_mode
            react_loop.context_builder.authenticated_account = (
                (runtime_metadata or {}).get("authenticated_account")
                if manual_mode == "assistant" else None
            )
            page_context = (runtime_metadata or {}).get("page_context")
            react_loop.context_builder.page_context = (
                dict(page_context)
                if manual_mode == "assistant" and isinstance(page_context, dict)
                else None
            )
            # 工作项事实不限模式：场景给哪个智能体开了对话浮窗，就随哪个模式的请求进来。
            work_item = (runtime_metadata or {}).get("work_item")
            react_loop.context_builder.work_item = dict(work_item) if isinstance(work_item, dict) else None

            if manual_mode in {"query", "graph"} and map_context:
                react_loop.context_builder.map_context = map_context
                map_events = map_context.get("events") or []
                current_program = map_context.get("current_program") or {}
                logger.info(
                    "map_context_set_to_context_builder",
                    mode=manual_mode,
                    session_id=map_context.get("session_id"),
                    program_id=current_program.get("program_id") if isinstance(current_program, dict) else None,
                    event_count=len(map_events) if isinstance(map_events, list) else 0,
                )

            # ✅ 设置记忆文件路径到上下文构建器（所有模式）
            if memory_store:
                react_loop.context_builder.memory_file_path = str(memory_store.memory_file.resolve())
                logger.debug(
                    "memory_file_path_set_to_context_builder",
                    memory_file_path=react_loop.context_builder.memory_file_path,
                    mode=manual_mode
                )

            # ✅ 用户隔离会话的记忆工具上下文（确保 remember_fact 等工具写入正确的
            # 用户隔离路径）：档案模式（exam）与显式自维护的助手模式。
            if manual_mode in USER_ISOLATED_SESSION_MODES:
                # USER.md 档案与个人偏好名称仅注入保留个人记忆的模式；助手不注入档案。
                if manual_mode in PERSONAL_MEMORY_MODES:
                    react_loop.context_builder.user_preferences = assistant_user_preferences
                    react_loop.context_builder.user_context = assistant_user_context  # ✅ 传递用户上下文（USER.md）

                # ✅ 设置记忆工具的用户上下文（确保写入正确的用户隔离路径）
                from app.tools.social.remember_fact.tool import RememberFactTool
                from app.tools.social.replace_memory.tool import ReplaceMemoryTool
                from app.tools.social.remove_memory.tool import RemoveMemoryTool
                social_user_id = user_identifier  # social_user_id 即 user_identifier
                if social_user_id:
                    RememberFactTool.set_memory_context("assistant", social_user_id)
                    ReplaceMemoryTool.set_memory_context("assistant", social_user_id)
                    RemoveMemoryTool.set_memory_context("assistant", social_user_id)
                else:
                    RememberFactTool.clear_memory_context()
                    ReplaceMemoryTool.clear_memory_context()
                    RemoveMemoryTool.clear_memory_context()
                    logger.warning(
                        "social_memory_context_missing_user_id",
                        message="social mode requires user_identifier for isolated memory writes"
                    )

                logger.debug(
                    "social_memory_context_set",
                    memory_file_path=react_loop.context_builder.memory_file_path,
                    has_user_preferences=assistant_user_preferences is not None,
                    has_user_context=assistant_user_context is not None,  # ✅ 新增日志
                    social_user_id=social_user_id
                )
            elif manual_mode and manual_mode != "assistant":
                # 非社交模式也可能直接暴露 remember_fact/replace_memory/remove_memory。
                # 设置模式上下文，避免工具降级写入默认 social 记忆目录。
                try:
                    self._set_mode_memory_tool_context(
                        manual_mode=manual_mode,
                        memory_tool_mode=memory_tool_mode,
                        user_identifier="global",
                    )
                except Exception as e:
                    logger.warning("failed_to_set_mode_memory_tool_context", mode=manual_mode, memory_tool_mode=memory_tool_mode, error=str(e))

            async for event in react_loop.run(
                user_query=user_query,  # ✅ 原始用户查询（不包含记忆增强）
                enhance_with_history=enhance_with_history,
                initial_messages=initial_messages,
                manual_mode=manual_mode
            ):
                event_data = event.get("data") if isinstance(event.get("data"), dict) else {}
                active_run_id = event_data.get("run_id") or event.get("run_id") or active_run_id
                pending_resource_event = None
                pending_resource_error = None

                if event.get("type") == "tool_result":
                    from app.agent.runtime.ownership import run_ownership_registry

                    effective_run_id = str(active_run_id or "")
                    if await run_ownership_registry.can_write(
                        actual_session_id, active_run_id
                    ):
                        try:
                            publication = await persist_tool_result_resources(
                                resource_service,
                                actual_session_id,
                                effective_run_id,
                                event,
                                turn_sequence=event_turn_sequence(event_data),
                            )
                            if publication is not None:
                                latest_resource_version = max(
                                    latest_resource_version or 0,
                                    publication.catalog_version,
                                )
                                if publication.changed_resource_ids:
                                    published_resource_ids.extend(
                                        publication.changed_resource_ids
                                    )
                                    published_resource_group_ids.update(publication.changed_group_ids)
                                    pending_resource_event = publication.changed_event(
                                        actual_session_id, effective_run_id
                                    )
                        except Exception as exc:
                            pending_resource_error = resource_error_event(
                                actual_session_id, effective_run_id, exc
                            )
                            resource_failures.append(pending_resource_error["data"])
                            logger.error(
                                "tool_result_resource_publication_failed",
                                session_id=actual_session_id,
                                run_id=effective_run_id,
                                error=str(exc),
                            )
                    else:
                        pending_resource_error = {
                            "type": "resource_error",
                            "data": {
                                "session_id": actual_session_id,
                                "run_id": effective_run_id,
                                "error": "stale_run_write_skipped",
                            },
                        }
                        resource_failures.append(pending_resource_error["data"])

                if event.get("type") in {"complete", "incomplete", "interrupted", "fatal_error"}:
                    terminal_data = event.setdefault("data", {})
                    if active_run_id:
                        terminal_data.setdefault("run_id", str(active_run_id))
                    terminal_data["resource_ids"] = list(dict.fromkeys(published_resource_ids))
                    terminal_data["resource_group_ids"] = sorted(published_resource_group_ids)
                    if latest_resource_version is not None:
                        terminal_data["resource_version"] = latest_resource_version
                    if resource_failures:
                        terminal_data["resource_durable"] = False
                        terminal_data["resource_error"] = resource_failures[-1][
                            "error"
                        ]
                    elif published_resource_ids:
                        terminal_data["resource_durable"] = True

                if manual_mode == "report":
                    final_review_prompt = self._resolve_report_final_review_prompt()
                else:
                    final_review_prompt = self.REPORT_FINAL_REVIEW_PROMPT

                if self._should_run_report_auto_followup(
                    manual_mode,
                    event,
                    user_query,
                    skip_auto_followup=skip_auto_followup,
                    final_review_prompt=final_review_prompt,
                ):
                    logger.info(
                        "report_auto_followup_pending",
                        session_id=actual_session_id,
                        prompt_preview=final_review_prompt[:80],
                    )
                    event_data = event.setdefault("data", {})
                    event_data["auto_followup_pending"] = True
                    event_data["auto_followup_prompt"] = final_review_prompt
                    event_data["auto_followup_hook_name"] = "report_final_review"
                    yield event
                    return

                yield event
                if pending_resource_event is not None:
                    yield pending_resource_event
                elif pending_resource_error is not None:
                    yield pending_resource_error

        except Exception as e:
            logger.error(
                "analysis_fatal_error",
                session_id=actual_session_id,
                error=str(e),
                exc_info=True
            )

            fatal_event = {
                "type": "fatal_error",
                "data": {
                    "error": str(e),
                    "session_id": actual_session_id,
                    "timestamp": datetime.now().isoformat()
                }
            }
            if latest_resource_version is not None:
                fatal_event["data"]["resource_version"] = latest_resource_version
            if resource_failures:
                fatal_event["data"].update({
                    "resource_durable": False,
                    "resource_error": resource_failures[-1]["error"],
                })
            elif published_resource_ids:
                fatal_event["data"]["resource_durable"] = True
            yield fatal_event
        finally:
            # ✅ 统一保存会话到数据库（每次分析完成后）
            if actual_session_id:
                try:
                    from app.agent.runtime.ownership import run_ownership_registry
                    from app.agent.session.session_resolver import (
                        load_session_for_mode,
                        save_session_metadata_for_mode,
                    )

                    can_save_metadata = await run_ownership_registry.can_write(
                        actual_session_id,
                        active_run_id,
                    )
                    if not can_save_metadata:
                        logger.info(
                            "stale_run_metadata_save_skipped",
                            session_id=actual_session_id,
                            run_id=active_run_id,
                        )
                    else:
                        # ✅ 从数据库加载 session
                        session = await load_session_for_mode(
                            actual_session_id,
                            mode=session_storage_mode or manual_mode,
                            include_messages=False,
                        )

                        if session:
                            if actual_session_id in self._session_store:
                                entry = self._session_store[actual_session_id]
                                self._apply_session_store_entry_for_persistence(session, entry)

                            # Route handlers own transcript persistence. Agent
                            # finalization only refreshes metadata collected by
                            # runtime tools.
                            await save_session_metadata_for_mode(
                                session,
                                mode=session_storage_mode or manual_mode,
                            )
                            logger.info(
                                "session_saved_after_analysis",
                                session_id=actual_session_id,
                                message_count=len(session.conversation_history),
                                metadata_keys=list(session.metadata.keys()) if session.metadata else []
                            )
                except Exception as e:
                    logger.warning(
                        "failed_to_save_session_after_analysis",
                        session_id=actual_session_id,
                        error=str(e)
                    )

            # ✅ 后台记忆整合（新增，与上下文压缩完全分离）
            # ⚠️ 用户隔离会话（exam/assistant）不在此触发：exam 原由渠道侧驱动、
            #    已随 agent_bridge.py 移除；助手按决策不做自动整合，其记忆由会话
            #    Agent 用 edit_file 与 remember_fact 等工具显式自维护。
            if unified_user_id and manual_mode and manual_mode not in PERSONAL_MEMORY_MODES:
                try:
                    learning_mode = _human_feedback_learning_mode(user_query, manual_mode)
                    current_messages = memory_manager.session.get_messages_for_llm() if memory_manager else []
                    explicit_memory_signal = _contains_explicit_memory_signal(
                        current_messages[consolidation_message_start:]
                    )
                    self._schedule_memory_consolidation(
                        actual_session_id,
                        unified_user_id,
                        learning_mode,
                        force=(
                            _is_human_feedback_resume(user_query)
                            or explicit_memory_signal
                        ),
                    )
                except Exception as e:
                    logger.warning(
                        "failed_to_schedule_memory_consolidation",
                        error=str(e)
                    )

            # ✅ 清理记忆快照
            # 社交模式：使用外部传入的 assistant_memory_store
            # 其他模式：通过 UnifiedMemoryManager 获取
            if memory_store:
                try:
                    memory_store.cleanup_snapshot()
                except Exception as e:
                    logger.warning("failed_to_cleanup_snapshot", error=str(e))

            # ✅ 清理记忆工具上下文，避免后续模式复用类变量
            if manual_mode:
                try:
                    from app.tools.social.remember_fact.tool import RememberFactTool
                    from app.tools.social.replace_memory.tool import ReplaceMemoryTool
                    from app.tools.social.remove_memory.tool import RemoveMemoryTool
                    from app.tools.utility.agent_case_library_tool import AgentCaseLibraryTool
                    RememberFactTool.clear_memory_context()
                    ReplaceMemoryTool.clear_memory_context()
                    RemoveMemoryTool.clear_memory_context()
                    AgentCaseLibraryTool.clear_case_context()
                except Exception as e:
                    logger.warning("failed_to_clear_memory_tool_context", mode=manual_mode, error=str(e))

            await self._mark_session_used(actual_session_id)

    def _should_run_report_auto_followup(
        self,
        manual_mode: Optional[str],
        event: Dict[str, Any],
        user_query: str = "",
        skip_auto_followup: bool = False,
        final_review_prompt: Optional[str] = None,
    ) -> bool:
        """Trigger the report-mode auto follow-up only when the final marker is present."""
        review_prompt = final_review_prompt or self.REPORT_FINAL_REVIEW_PROMPT
        if manual_mode != "report" or event.get("type") != "complete":
            return False
        if skip_auto_followup:
            logger.info("report_auto_followup_skipped_by_request_flag")
            return False
        if str(user_query or "").strip() == review_prompt:
            logger.info("report_auto_followup_skipped_auto_review_round")
            return False

        data = event.get("data") or {}
        answer = str(data.get("answer") or data.get("response") or "").strip()
        if review_prompt in answer:
            logger.info("report_auto_followup_skipped_self_reference")
            return False

        should_trigger = self.REPORT_FINAL_COMPLETE_MARKER in answer
        logger.info(
            "report_auto_followup_marker_checked",
            marker=self.REPORT_FINAL_COMPLETE_MARKER,
            found=should_trigger,
        )
        return should_trigger

    def register_tool(self, name: str, func):
        """
        注册新工具

        Args:
            name: 工具名称
            func: 工具函数（async callable）
        """
        self.executor.register_tool(name, func)

        logger.info(
            "tool_registered_to_agent",
            tool_name=name,
            total_tools=len(self.executor.tool_registry)
        )

    def get_available_tools(self) -> list:
        """
        获取可用工具列表

        Returns:
            工具名称列表
        """
        return self.executor.list_available_tools()

    def refresh_tools(self):
        """
        刷新工具注册表（重新加载所有工具）

        使用场景：
        - 动态添加/删除工具后需要刷新 Agent 实例
        - 工具注册表更新后需要重新加载
        """
        self.executor.refresh_tools()
        logger.info(
            "agent_tools_refreshed",
            agent_id=id(self),
            tool_count=len(self.executor.tool_registry)
        )

    def get_tool_info(self, tool_name: str) -> Optional[Dict[str, Any]]:
        """
        获取工具详细信息

        Args:
            tool_name: 工具名称

        Returns:
            工具信息字典，如果不存在返回 None
        """
        return self.executor.get_tool_info(tool_name)

    # ========================================================================
    # 记忆整合方法（统一记忆系统 - Agent模式）
    # ========================================================================

    def _ensure_memory_consolidation_state(self) -> None:
        if not hasattr(self, "_memory_consolidation_locks"):
            self._memory_consolidation_locks = {}
        if not hasattr(self, "_memory_consolidation_tasks"):
            self._memory_consolidation_tasks = {}
        if not hasattr(self, "_memory_consolidation_pending"):
            self._memory_consolidation_pending = {}
        if not hasattr(self, "_memory_consolidation_state_lock"):
            self._memory_consolidation_state_lock = asyncio.Lock()

    def _schedule_memory_consolidation(
        self,
        session_id: str,
        unified_user_id: str,
        mode: str,
        *,
        force: bool = False,
    ) -> None:
        """Coalesce background requests while preserving per-mode ordering."""
        self._ensure_memory_consolidation_state()
        pending = self._memory_consolidation_pending.setdefault(mode, {})
        key = (session_id, unified_user_id)
        pending[key] = pending.get(key, False) or force
        task = self._memory_consolidation_tasks.get(mode)
        if task is None or task.done():
            self._memory_consolidation_tasks[mode] = asyncio.create_task(
                self._drain_memory_consolidation_queue(mode)
            )

    async def _drain_memory_consolidation_queue(self, mode: str) -> None:
        self._ensure_memory_consolidation_state()
        while True:
            async with self._memory_consolidation_state_lock:
                pending = self._memory_consolidation_pending.get(mode, {})
                if not pending:
                    self._memory_consolidation_tasks.pop(mode, None)
                    return
                (session_id, unified_user_id), force = pending.popitem()
            await self._background_memory_consolidation(
                session_id, unified_user_id, mode, force=force
            )

    def _memory_consolidation_lock_for(self, mode: str) -> asyncio.Lock:
        self._ensure_memory_consolidation_state()
        return self._memory_consolidation_locks.setdefault(mode, asyncio.Lock())

    async def _background_memory_consolidation(
        self,
        session_id: str,
        unified_user_id: str,
        mode: str,
        *,
        force: bool = False,
    ) -> None:
        """
        后台记忆整合任务（不阻塞主对话）

        核心特性：
        - 异步执行，不阻塞主对话
        - 常规按消息数量触发，人工反馈续跑可请求即时整合
        - 使用Agent模式调用工具更新记忆
        - 快照隔离：后台更新不影响当前对话

        Args:
            session_id: 会话ID
            unified_user_id: 统一用户ID（格式：{mode}:{user_identifier}:{shared|unique}）
            mode: 模式标识
        """
        # 预先导入工具类，确保 finally 块中可以访问
        from app.tools.social.remember_fact.tool import RememberFactTool
        from app.tools.social.replace_memory.tool import ReplaceMemoryTool
        from app.tools.social.remove_memory.tool import RemoveMemoryTool
        from app.tools.utility.agent_case_library_tool import AgentCaseLibraryTool

        try:
            # 1. 获取会话历史
            if session_id not in self._session_store:
                return

            session_data = self._session_store[session_id]
            memory_manager = session_data.get("memory")
            if not memory_manager:
                return

            messages = memory_manager.session.get_messages_for_llm()
            if not messages:
                return

            # 2. 常规按消息数量整合；人工反馈续跑需要立即交给整合 Agent，
            #    由 LLM 决定哪些反馈值得沉淀，不在这里硬编码记忆或案例内容。
            async with self._memory_consolidation_lock_for(mode):
                cursor = await self.memory_manager.get_consolidation_cursor(mode, session_id)
                offset = cursor["offset"]
                if offset > len(messages) or (
                    offset > 0 and _memory_message_hash(messages[offset - 1]) != cursor["boundary_hash"]
                ):
                    logger.info("memory_consolidation_history_changed", session_id=session_id, mode=mode)
                    offset = 0
                pending_count = len(messages) - offset
                if not force and pending_count < MEMORY_CONSOLIDATION_TRIGGER_COUNT:
                    return
                if force and pending_count == 0:
                    offset = max(0, len(messages) - MEMORY_CONSOLIDATION_BATCH_SIZE)

                logger.info(
                    "memory_consolidation_triggered",
                    session_id=session_id,
                    messages_to_consolidate=len(messages) - offset,
                )
                user_id = unified_user_id.split(':')[1] if ':' in unified_user_id else None

                for start in range(offset, len(messages), MEMORY_CONSOLIDATION_BATCH_SIZE):
                    RememberFactTool.set_memory_context(mode, user_id)
                    ReplaceMemoryTool.set_memory_context(mode, user_id)
                    RemoveMemoryTool.set_memory_context(mode, user_id)
                    AgentCaseLibraryTool.set_case_context(mode)
                    end = min(start + MEMORY_CONSOLIDATION_BATCH_SIZE, len(messages))
                    batch = messages[start:end]
                    memory_store = await self.memory_manager.get_user_memory(
                        user_id=unified_user_id, mode=mode
                    )
                    existing_memory = (
                        memory_store.read_long_term() if memory_store.memory_file.exists() else ""
                    )
                    prompt = self._build_consolidation_prompt(
                        batch, mode, existing_memory,
                        source_session_id=session_id, start_index=start,
                        facts_notes=_consolidation_facts_notes(mode, user_id),
                    )
                    from .memory_consolidator_factory import create_memory_consolidator_agent
                    consolidator_agent = create_memory_consolidator_agent()
                    completed = False
                    async for event in consolidator_agent.analyze(
                        user_query=prompt,
                        session_id=f"{session_id}_consolidation_{start}_{end}",
                        manual_mode="memory_consolidator",
                    ):
                        if event.get("type") == "complete":
                            completed = True
                            break
                        if event.get("type") in {"error", "fatal_error"}:
                            logger.warning(
                                "background_memory_consolidation_failed",
                                session_id=session_id, mode=mode, batch_start=start,
                                error=event.get("data", {}).get("error"),
                            )
                            break
                    if not completed:
                        break
                    await self.memory_manager.set_consolidation_cursor(
                        mode, session_id, end, _memory_message_hash(messages[end - 1])
                    )
                    logger.info(
                        "background_memory_consolidation_batch_completed",
                        session_id=session_id, mode=mode, batch_start=start, batch_end=end,
                    )

        except Exception as e:
            logger.exception(
                "background_memory_consolidation_error",
                session_id=session_id,
                mode=mode,
                error=str(e)
            )
        finally:
            try:
                RememberFactTool.clear_memory_context()
                ReplaceMemoryTool.clear_memory_context()
                RemoveMemoryTool.clear_memory_context()
                AgentCaseLibraryTool.clear_case_context()
                logger.debug("memory_context_cleared")
            except Exception as e:
                logger.warning("failed_to_clear_memory_context", error=str(e))

    def _build_consolidation_prompt(
        self,
        messages: List[Dict[str, Any]],
        mode: str,
        existing_memory: str = "",
        *,
        source_session_id: str = "",
        start_index: int = 0,
        facts_notes: str = "",
    ) -> str:
        """
        构建记忆整合提示词

        两层记忆契约：常驻 MEMORY.md 由会话 Agent 维护，此处仅作只读判重背景；
        整合器只写事实层（每条事实一个文件，带来源、适用条件与可选失效日期）。

        Args:
            messages: 消息列表
            mode: 模式标识
            existing_memory: 既有常驻记忆（MEMORY.md）内容，仅用于判重
            source_session_id: 来源会话 ID
            start_index: 本批消息在会话中的起始序号
            facts_notes: 事实层现状（真实目录与已有事实清单），由调用方解析

        Returns:
            整合提示词
        """
        conversation_text = "\n".join(
            f"[{start_index + index + 1}] {msg.get('role', 'unknown')}: {msg.get('content', '')}"
            for index, msg in enumerate(messages)
        )

        prompt_parts = [
            "请分析以下对话内容，把值得长期保留的稳定事实写入事实层记忆。",
            "",
            "## 模式",
            mode,
            ""
        ]

        # 既有常驻记忆（只读背景，用于判重；整合器没有修改它的工具）
        if existing_memory and existing_memory.strip():
            prompt_parts.extend([
                "## 既有常驻记忆（MEMORY.md，只读背景）",
                "以下是会话 Agent 维护的常驻记忆，仅用于判断候选是否与其重复：已被它覆盖的内容不要重复入库。",
                "",
                "```",
                existing_memory,
                "```",
                ""
            ])

        # 事实层现状：只给层名会让整合器按 `facts`、`memory` 猜路径去读而失败。
        if facts_notes.strip():
            prompt_parts.extend(["## 事实层现状（只读）", facts_notes.strip(), ""])

        # 添加对话内容和任务
        prompt_parts.extend([
            "## 对话内容",
            f"来源会话：{source_session_id}" if source_session_id else "",
            conversation_text,
            "",
            "**任务**：",
            "1. 核对上方既有常驻记忆，了解已被覆盖的内容",
            "2. 分析对话内容，识别稳定、可长期复用的新信息（时间敏感信息必须携带 valid_until）",
            "3. 使用工具维护事实层：",
            "   - remember_fact: 添加新事实（必须带 source_ref 与 applies_when）",
            "   - replace_memory: 更新已过时或被修正的事实",
            "   - remove_memory: 删除错误事实",
            "4. 对包含 human_feedback 的对话，先用 agent_case_library 的 search 检索当前模式案例库，再决定是否 record：",
            "   - 案例以用户真实反馈为准：user_feedback 引用用户对各条目的判定与原话理由（无理由如实注明），不得用流程描述替代；",
            "   - lesson 必须是判定型经验（下次遇到什么证据应如何判定，写明规则/字段/设备依据）；",
            "   - 报告生成等流程性内容不入案例库；scenario 固定传 ops_work_order_audit；",
            "   - 会话 Agent 已记录过的本轮判定不再重记；纯程序性确认（无新判定信息）不记录",
            "5. 给出简洁总结（不超过50字）",
            "",
            "**注意事项**：",
            (
                "- 避免重复入库：先核对既有常驻记忆，再核对上方事实层现状（有则用 replace_memory）；"
                "清单未覆盖时在事实层现状给出的目录内 grep 关键词，不要按层名猜路径"
                if facts_notes.strip()
                else "- 避免重复入库：先核对既有常驻记忆，已有相似事实的用 replace_memory 更新"
            ),
            "- 一次性的任务细节、临时数据、纯操作过程不要入库",
            "- 优先保留高价值信息（用户偏好 > 领域知识 > 模式方法论 > 环境信息）",
            ""
        ])

        return "\n".join(prompt_parts)

    # ========================================================================
    # 简单查询方法
    # ========================================================================

    async def simple_query(
        self,
        user_query: str,
        max_iterations: Optional[int] = None,
        session_id: Optional[str] = None,
        enhance_with_history: bool = True
    ) -> str:
        """
        简单查询（非流式）

        Args:
            user_query: 用户查询
            max_iterations: 最大迭代次数（可选）
            session_id: 会话ID（可选）
            enhance_with_history: 是否使用长期记忆增强

        Returns:
            最终答案字符串
        """
        response_text = ""

        async for event in self.analyze(
            user_query,
            session_id=session_id,
            enhance_with_history=enhance_with_history,
            max_iterations=max_iterations
        ):
            if event["type"] == "complete":
                response_text = event["data"].get("answer", "")
                break
            elif event["type"] == "incomplete":
                response_text = event["data"].get("answer", "")
                break
            elif event["type"] == "fatal_error":
                response_text = f"分析失败：{event['data'].get('error')}"
                break

        return response_text

    async def _mark_session_used(self, session_id: str):
        """刷新会话的最后访问时间（使用细粒度锁）"""
        # 获取该 session 的锁（如果不存在则说明 session 未创建，无需处理）
        session_lock = self._session_locks.get(session_id)
        if not session_lock:
            return

        async with session_lock:
            if session_id in self._session_store:
                self._session_store[session_id]["last_used"] = datetime.utcnow()

    async def _get_or_create_session(
        self,
        session_id: Optional[str],
        reset_session: bool = False,
        manual_mode: Optional[str] = None,
        storage_mode: Optional[str] = None,
    ) -> Tuple[str, HybridMemoryManager, bool]:
        """
        获取或创建会话记忆管理器

        ✅ 修复：从 SessionManager 恢复历史会话状态，确保历史对话上下文不丢失
        ✅ 性能优化：使用细粒度锁（按 session_id），不同 session 可以并发

        返回:
            (session_id, memory_manager, created_new)
        """
        # 确定实际的 session_id
        actual_session_id = session_id or self._generate_session_id()

        # 获取或创建该 session_id 对应的锁
        async with self._global_lock:
            if actual_session_id not in self._session_locks:
                self._session_locks[actual_session_id] = asyncio.Lock()
            session_lock = self._session_locks[actual_session_id]

        # 使用该 session 的锁（允许不同 session 并发）
        async with session_lock:
            # 清理过期会话
            self._cleanup_expired_sessions()

            # 有 session_id 的请求必须从持久化层恢复最新上下文。4 worker
            # 部署下，worker 本地 _session_store 可能落后于其他 worker 已写入
            # 的数据库历史，不能作为会话真源。
            if session_id and not reset_session:
                try:
                    from app.agent.session.session_resolver import load_session_for_llm_mode

                    logger.info(
                        "react_session_restore_load_start",
                        session_id=session_id,
                        mode=storage_mode or manual_mode,
                        include_messages="llm_light",
                    )
                    saved_session = await load_session_for_llm_mode(
                        session_id,
                        mode=storage_mode or manual_mode,
                    )

                    if saved_session:
                        logger.info(
                            "react_session_restored_from_manager",
                            session_id=session_id,
                            history_length=len(saved_session.conversation_history),
                            resource_store="unified",
                        )

                        # 创建新的 memory_manager（但会从 saved_session 恢复历史）
                        memory_manager = HybridMemoryManager(
                            session_id=session_id,
                            max_working_iterations=self.max_working_memory,
                            large_data_threshold=self.large_data_threshold,
                            working_context_limit=self.working_context_limit,
                            batch_compress_threshold=11,  # 第11次触发首次压缩
                            compress_batch_size=10  # 每次压缩10条
                        )

                        # ✅ 立即加载历史消息到 memory_manager.session
                        if saved_session.conversation_history:
                            memory_manager.session.load_history_messages(saved_session.conversation_history)
                            from app.tools.utility.file_read_state import restore_read_state_from_history

                            restored_read_states = restore_read_state_from_history(
                                saved_session.conversation_history,
                                session_id=session_id,
                            )
                            if isinstance(saved_session.metadata, dict):
                                source_until_sequence = saved_session.metadata.get("llm_source_until_sequence")
                                if isinstance(source_until_sequence, int):
                                    memory_manager.session.llm_source_until_sequence = source_until_sequence
                            logger.info(
                                "react_session_history_loaded",
                                session_id=session_id,
                                message_count=len(saved_session.conversation_history),
                                restored_read_states=restored_read_states,
                                llm_source_until_sequence=getattr(
                                    memory_manager.session,
                                    "llm_source_until_sequence",
                                    None,
                                ),
                            )

                        # 保存到内存缓存。即使历史消息为空，也要缓存已存在的
                        # session，避免空历史的已存在会话被当作新会话。
                        self._session_store[session_id] = {
                            "memory": memory_manager,
                            "created": datetime.utcnow(),
                            "last_used": datetime.utcnow(),
                        }

                        return session_id, memory_manager, False  # False 表示不是新建，是恢复的

                except Exception as e:
                    logger.warning(
                        "react_session_restore_failed",
                        session_id=session_id,
                        error=str(e),
                        hint="将创建新会话"
                    )

            # 创建全新会话
            actual_session_id = session_id or self._generate_session_id()

            if actual_session_id in self._session_store:
                old_entry = self._session_store.pop(actual_session_id)
                try:
                    old_entry["memory"].cleanup()
                except Exception as cleanup_error:
                    logger.warning(
                        "react_session_cleanup_failed",
                        session_id=actual_session_id,
                        error=str(cleanup_error)
                    )

            memory_manager = HybridMemoryManager(
                session_id=actual_session_id,
                max_working_iterations=self.max_working_memory,
                large_data_threshold=self.large_data_threshold,
                working_context_limit=self.working_context_limit,
                batch_compress_threshold=11,  # 第11次触发首次压缩
                compress_batch_size=10  # 每次压缩10条
            )

            self._session_store[actual_session_id] = {
                "memory": memory_manager,
                "last_used": datetime.utcnow()
            }

            logger.info("react_session_created", session_id=actual_session_id)
            return actual_session_id, memory_manager, True

    def _cleanup_expired_sessions(self):
        """清理过期会话（需要在细粒度锁内调用）"""
        if not self._session_store or not self._session_ttl:
            return

        expire_before = datetime.utcnow() - self._session_ttl
        # Some terminal/error paths may leave a metadata-only entry behind.
        # Treat entries without a timestamp as stale instead of allowing a
        # cache cleanup to abort the next request with KeyError.
        expired_ids = [
            sid for sid, meta in self._session_store.items()
            if not isinstance(meta, dict)
            or not isinstance(meta.get("last_used"), datetime)
            or meta["last_used"] < expire_before
        ]

        for sid in expired_ids:
            entry = self._session_store.pop(sid, None)
            if not entry:
                continue
            try:
                entry["memory"].cleanup()
            except Exception as cleanup_error:
                logger.warning(
                    "react_session_cleanup_failed",
                    session_id=sid,
                    error=str(cleanup_error)
                )
            logger.info("react_session_expired", session_id=sid)

            # 清理对应的锁（直接删除，无需额外锁保护）
            self._session_locks.pop(sid, None)

    def _generate_session_id(self) -> str:
        """生成唯一的会话ID"""
        return f"react_{uuid.uuid4().hex[:12]}"

    def __repr__(self) -> str:
        return (
            f"<ReActAgent "
            f"max_iter={self.max_iterations} "
            f"tools={len(self.executor.tool_registry)}>"
        )


# =========================
# 便捷工厂函数
# =========================

def create_react_agent(
    with_test_tools: bool = False,
    **kwargs
) -> ReActAgent:
    """
    创建 ReAct Agent 实例

    Args:
        with_test_tools: 是否包含测试工具
        **kwargs: 传递给 ReActAgent 的其他参数

    Returns:
        配置好的 ReActAgent 实例
    """
    explicit_tool_registry = kwargs.pop("tool_registry", None)
    if explicit_tool_registry is not None:
        agent = ReActAgent(tool_registry=explicit_tool_registry, **kwargs)
        logger.info(
            "react_agent_created_with_explicit_tools",
            tool_count=len(explicit_tool_registry),
        )
    elif with_test_tools:
        from .core.executor import create_test_executor

        # 创建包含测试工具的执行器
        executor = create_test_executor()
        tool_registry = executor.tool_registry

        agent = ReActAgent(tool_registry=tool_registry, **kwargs)

        logger.info(
            "react_agent_created_with_test_tools",
            tool_count=len(agent.get_available_tools())
        )
    else:
        # ✅ 加载全局工具注册表
        from app.agent.tool_adapter import get_react_agent_tool_registry
        tool_registry = get_react_agent_tool_registry()

        agent = ReActAgent(tool_registry=tool_registry, **kwargs)

        logger.info(
            "react_agent_created",
            tool_count=len(tool_registry)
        )

    return agent


# =========================
# 使用示例
# =========================

"""
# 基础使用

from app.agent.react_agent import create_react_agent

# 创建 Agent（包含测试工具）
agent = create_react_agent(with_test_tools=True)

# 流式分析
async for event in agent.analyze("分析广州天河站2025-08-09的O3污染"):
    print(f"[{event['type']}]", event['data'])

# 简单查询（非流式）
answer = await agent.simple_query("查询广州今天的天气")
print(answer)


# 注册自定义工具

async def custom_tool(param1: str, param2: int):
    # 工具实现
    return {"success": True, "data": "结果"}

agent.register_tool("custom_tool", custom_tool)


# 查看可用工具
print("可用工具:", agent.get_available_tools())
print("工具详情:", agent.get_tool_info("get_weather_data"))
"""
