"""Shared runtime data structures."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import uuid4


AgentStream = Literal["lifecycle", "assistant", "tool", "result", "final", "error"]


@dataclass
class ToolCall:
    tool_name: str
    tool_input: Dict[str, Any]
    tool_call_id: str = ""

    def to_action(self) -> Dict[str, Any]:
        return {
            "type": "TOOL_CALL",
            "tool": self.tool_name,
            "tool_call_id": self.tool_call_id,
            "args": self.tool_input,
        }


@dataclass
class PlannerResult:
    thought: Optional[str] = None
    action: Optional[Dict[str, Any]] = None
    text: str = ""
    streamed_assistant_text: bool = False
    raw_thinking_blocks: Optional[List[Dict[str, Any]]] = None
    yielded_tool_use_count: int = 0
    tool_calls: List[ToolCall] = field(default_factory=list)
    pop_events: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def action_type(self) -> str:
        if not self.action:
            return "ERROR"
        return self.action.get("type", "ERROR")


@dataclass
class RunState:
    """运行状态

    ⚠️ 重要变更（模式B实施）：
    - 移除 workflow_visuals 字段（visuals现在从tool_result事件获取）
    - 保留 workflow_sources 字段（用于知识溯源）
    """
    session_id: str
    user_query: str
    mode: str
    enhance_with_history: bool = True
    user_message_content: Any = None
    persisted_user_message_content: Any = None
    run_id: str = field(default_factory=lambda: uuid4().hex)
    iteration: int = 0
    task_completed: bool = False
    response_text: str = ""
    response_streamed: bool = False
    assistant_message_written: bool = False
    user_message_written: bool = False
    # 本回合是否已尝试公告技能目录（每回合只尝试一次，避免重复内容）。
    skill_catalog_announced: bool = False
    has_seen_tool_use: bool = False
    workflow_sources: List[Any] = field(default_factory=list)
    # ❌ 移除：workflow_visuals（不再使用，visuals从tool_result获取）
    # workflow_visuals: List[Any] = field(default_factory=list)
    last_observation: Optional[Dict[str, Any]] = None
    last_single_tool_result: Optional[Dict[str, Any]] = None
    pending_attachments: List[Dict[str, Any]] = field(default_factory=list)
    consumed_attachment_keys: set[str] = field(default_factory=set)
    initial_attachments_consumed: bool = False
    # 本运行内经工具提取并已消费的图片数，用于单次运行图片总量预算。
    multimodal_images_consumed: int = 0
    board_context: Optional[Dict[str, Any]] = None
    board_context_updated_in_run: bool = False
    pending_board_candidate_id: Optional[str] = None
    board_quality_repair_count: int = 0
    # Todo reminders count assistant responses, independent of history compaction.
    todo_messages_since_activity: Optional[int] = None
    # deferred tools（tool_search 按需注入 schema）：本模式的存根化候选集
    # （空集=模式未 opt-in，机制完全不介入）与本运行内新调用工具的增量集
    # （调用即升级）。跨轮次持久经会话历史派生（collect_called_deferred_tools），
    # 组装时取并集——历史是发现状态的唯一持久来源。
    deferred_tool_names: frozenset = field(default_factory=frozenset)
    discovered_tools: set[str] = field(default_factory=set)
    last_tool_turn_housekeeping_only: bool = False
    last_loop_block_signature: Optional[str] = None
    last_missing_tool_signature: Optional[str] = None
    # 上一轮工具调用签名集合（纯重复轮判定基准；steering 后清空）
    last_round_tool_signatures: Optional[frozenset] = None
    # 本次停摆是否已注入过“熔断前最后一次调整”提醒：注入后仍无进展则直接熔断
    no_progress_reminder_sent: bool = False
    fixed_workflow_progress: Dict[str, Any] = field(default_factory=dict)
    # 最近一次 LLM 调用的上下文占用快照（planner context_usage 事件数据）
    last_context_usage: Optional[Dict[str, Any]] = None
    # 本轮上下文构建阶段的 token 估算（total + 工具 schema 估算），供网关不回传
    # input_tokens 时（如 scnet anthropic_messages 协议）合成占位快照兜底
    context_estimate_tokens: Optional[int] = None
    # 上下文构成分段估算：{"system_prompt": n, "messages": n, "tools": n}，
    # 随 context_usage 事件下发供前端 hover 面板展示占比
    context_breakdown: Optional[Dict[str, int]] = None
    # 本会话累计 token 用量（planner usage_delta 事件累计；Usage, not budget——
    # 只记账遥测，不参与预算判定）
    tokens_spent: int = 0
    last_turn_usage: Optional[Dict[str, Any]] = None
    # 时间预算模式（自由 agent 节点）：本轮工具调用数（空转检测输入）
    last_turn_tool_calls: int = 0
    # 时间预算终止原因（extended_timeout / stalled_no_progress）；
    # 供 finalizer 与 complete 事件透出，coordinator 据此区分预算耗尽与真失败
    budget_termination: Optional[str] = None
    # 无进展熔断的进度序号：每轮产生成功工具结果/有效输出即 +1，
    # 外层循环比对前后值判定"本轮是否有进展"（连续无进展达阈值熔断）
    progress_seq: int = 0
    # 上游截断工具参数后的自愈重试次数：每次都会把失败往返写进上下文换取
    # 不同负载，但必须封顶，否则会退化成无限重试。任一轮工具成功即清零——
    # 上限约束的是"连续被掐断"，不是整个运行累计（长报告任务里截断与成功
    # 交替出现，累计计数会把后续偶发抖动升级成致命错误）。
    truncated_tool_call_recoveries: int = 0
    # 上一次截断失败的指纹（工具名 + 已收字符数）。同指纹说明模型又生成了
    # 同等长度的参数、且在同一位置被掐断：允许退避后重试有限次，超过才算空转。
    last_truncated_signature: Optional[str] = None
    # 同指纹连续出现次数（指纹变化即清零），配合退避重试防止无限空转。
    truncated_signature_repeats: int = 0
    # 上下文预算超限后的强制压缩次数（本地硬预算拦截与 provider 溢出共用）；
    # 封顶防止"压缩仍不够→每轮重跑"的无界循环。
    context_budget_compactions: int = 0

    def timestamp(self) -> str:
        return datetime.now().isoformat()


@dataclass
class RuntimeEvent:
    stream: AgentStream
    type: str
    data: Dict[str, Any]
    run_id: str
    session_id: str

    def to_legacy(self) -> Dict[str, Any]:
        return {
            "stream": self.stream,
            "type": self.type,
            "data": self.data,
            "run_id": self.run_id,
            "session_id": self.session_id,
        }
