"""
定时任务数据模型
"""
from datetime import datetime
from enum import Enum
from typing import List, Optional, Dict, Any, Literal
from .review_requirements import ResultFieldRequirement, validate_result_requirements
from pydantic import BaseModel, Field, field_validator, model_validator


class ScheduleType(str, Enum):
    """调度类型"""
    # 预设类型
    DAILY_8AM = "daily_8am"      # 每天早上8点
    EVERY_2H = "every_2h"        # 每2小时
    EVERY_30MIN = "every_30min"  # 每30分钟
    MONTHLY_1ST_7AM = "monthly_1st_7am"  # 每月1日早上7点
    WEEKLY_MONDAY_8AM = "weekly_monday_8am"  # 每周一早上8点

    # 灵活类型
    ONCE = "once"                # 一次性任务（需指定run_at）
    CRON = "cron"                # 显式五段表达式与时区
    INTERVAL = "interval"        # 自定义间隔（需指定interval_minutes）
    DAILY_CUSTOM = "daily_custom"  # 每天自定义时间（需指定hour和minute）
    DAILY_HOURS_CUSTOM = "daily_hours_custom"  # 每天多个指定小时（需指定hours和minute）
    WEEKLY_CUSTOM = "weekly_custom"  # 每周自定义时间（需指定day_of_week、hour和minute）
    MONTHLY_CUSTOM = "monthly_custom"  # 每月自定义日期（需指定day_of_month、hour和minute）
    QUARTERLY_CUSTOM = "quarterly_custom"  # 每季度首月自定义日期（需指定day_of_month、hour和minute）


class TriggerType(str, Enum):
    """任务触发方式。"""

    SCHEDULE = "schedule"
    EVENT = "event"


class WorkspaceEntry(BaseModel):
    """Optional left-sidebar business entry for a scheduled task."""

    enabled: bool = False
    title: str = ""


class HistoryLearningConfig(BaseModel):
    """任务级历史执行记忆配置。

    案例库与长期记忆均绑定单个任务，不跨任务共享：
    - 案例 = 单次执行的回顾性总结（不含面向下次执行的建议）
    - 长期记忆 = 跨次积累的前瞻性知识（模式规律/经验教训/输出偏好/当前关注）
    """

    enabled: bool = Field(default=True, description="是否启用历史执行记忆")
    max_recent_cases: int = Field(
        default=3, ge=0, le=20, description="执行前注入的最近案例数量"
    )
    memory_char_budget: int = Field(
        default=4000, ge=200, description="长期记忆注入的字符上限"
    )
    consolidation_timeout_seconds: int = Field(
        default=120, ge=1, description="执行后巩固调用的超时时间（秒）"
    )
    active_retrieval_enabled: bool = Field(
        default=False,
        description="是否允许 Agent 执行中主动检索任务专属历史案例",
    )
    active_retrieval_max_results: int = Field(
        default=5,
        ge=1,
        le=20,
        description="主动检索单次返回案例数量上限",
    )
    case_filter_by_city: bool = Field(default=False, description="案例注入按城市筛选")
    case_filter_by_station: bool = Field(default=False, description="案例注入按站点筛选")
    case_filter_by_pollutant: bool = Field(default=False, description="案例注入按污染物筛选")


class BusinessMemoryMode(str, Enum):
    """业务记忆模式：off 停止生成和注入；shadow 仅生成候选；active 只读已批准版本。"""

    OFF = "off"
    SHADOW = "shadow"
    ACTIVE = "active"


class BusinessMemoryConfig(BaseModel):
    """任务级业务记忆配置，独立于 history_learning 的执行摘要链路。

    经验只从本任务的合格业务案例或周期统计归纳，严格按任务隔离：同一项目、站点、Skill、
    模型或执行模式都不能作为共享理由。source 必须是项目注册的来源标识，
    且该来源须声明服务本任务；不接受任意查询或文件路径。
    """

    mode: BusinessMemoryMode = Field(
        default=BusinessMemoryMode.OFF, description="off/shadow/active"
    )
    source: Optional[str] = Field(
        default=None, description="项目注册的业务记忆来源标识；mode 非 off 时必填"
    )
    memory_char_budget: int = Field(
        default=4000, ge=200, description="业务经验注入的字符上限（按完整条目装入）"
    )
    max_cases: int = Field(
        default=100, ge=3, le=500, description="归纳时取用的最近合格独立事件数"
    )
    min_cases: int = Field(
        default=3, ge=1, le=100, description="调用模型归纳所需的最少独立事件数"
    )
    min_support: int = Field(
        default=3, ge=1, le=100, description="每条候选经验的最少直接支持事件数"
    )
    consolidation_timeout_seconds: int = Field(
        default=300, ge=1, description="单次归纳调用及其提交前复核的超时（秒）"
    )

    @field_validator("source")
    @classmethod
    def validate_source(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        source = value.strip()
        if not source:
            return None
        if any(part in source for part in ("/", "\\", "..", ":")) or any(ch.isspace() for ch in source):
            raise ValueError("business_memory.source must be a registered source key")
        return source

    @model_validator(mode="after")
    def validate_mode(self):
        if self.mode != BusinessMemoryMode.OFF and not self.source:
            raise ValueError("business_memory.source is required unless mode is off")
        if self.min_support > self.max_cases:
            raise ValueError("business_memory.min_support cannot exceed max_cases")
        return self


class ScheduledTask(BaseModel):
    """定时任务"""
    task_id: str = Field(..., description="任务ID")
    name: str = Field(..., description="任务名称")
    description: str = Field(..., description="任务描述")
    execution_mode: str = Field(
        default="expert",
        description="执行模式（assistant/office/expert/ops/query/custom/workflow）"
    )
    model_tier: Literal["auto", "flash", "pro"] = Field(default="flash", description="模型档位")
    llm_provider: Optional[str] = Field(
        default=None,
        description="按任务指定的模型通道（如 scnet）；留空沿用全局主配置",
    )
    llm_model: Optional[str] = Field(
        default=None,
        description="按任务指定的模型名；留空取通道默认模型",
    )
    tool_names: Optional[List[str]] = Field(
        default=None,
        description="custom 模式固定使用的工具名称列表",
    )
    workflow_name: Optional[str] = Field(
        default=None,
        description="workflow 模式直接执行的工作流名称",
    )
    workflow_args: Dict[str, Any] = Field(
        default_factory=dict,
        description="workflow 模式的固定输入参数",
    )
    skill_id: Optional[str] = Field(
        default=None,
        description="执行时注入的已发布 Skill ID",
    )
    knowledge_base_binding: Optional[str] = Field(
        default=None,
        description="项目知识库绑定键；由运行时解析为 knowledge_base_ids",
    )

    allow_archived_review_reopen: bool = True
    review_subject_attribute: str | None = None
    result_requirements: list[ResultFieldRequirement] = Field(default_factory=list)

    @field_validator("result_requirements")
    @classmethod
    def validate_requirements(cls, value):
        return validate_result_requirements(value)

    # 触发配置
    trigger_type: TriggerType = Field(default=TriggerType.SCHEDULE, description="触发方式")
    schedule_type: Optional[ScheduleType] = Field(default=None, description="调度类型")
    event_type: Optional[str] = Field(default=None, description="事件类型")
    event_filters: Dict[str, Any] = Field(default_factory=dict, description="事件属性过滤条件")
    target_user_ids: List[str] = Field(default_factory=list, description="后台社交用户ID")
    broadcast_enabled: bool = Field(default=False, description="是否广播执行结果")
    report_type: Optional[str] = Field(default=None, description="报告成果类型")
    enabled: bool = Field(default=True, description="是否启用")

    # 灵活调度参数（根据schedule_type使用）
    run_at: Optional[datetime] = Field(default=None, description="一次性任务的执行时间（schedule_type=once时必填）")
    interval_minutes: Optional[int] = Field(default=None, ge=1, description="自定义间隔分钟数（schedule_type=interval时必填）")
    cron: Optional[str] = None
    timezone_name: str = "Asia/Shanghai"
    hour: Optional[int] = Field(default=None, ge=0, le=23, description="每天执行的小时（schedule_type=daily_custom时必填，0-23）")
    minute: Optional[int] = Field(default=None, ge=0, le=59, description="每天执行的分钟（schedule_type=daily_custom/daily_hours_custom时必填，0-59）")
    hours: Optional[List[int]] = Field(
        default=None,
        description="每天执行的多个小时（schedule_type=daily_hours_custom时必填，每个0-23）",
    )
    day_of_week: Optional[int] = Field(
        default=None,
        description="每周执行的星期（schedule_type=weekly_custom时必填，0=周一，6=周日）",
    )
    day_of_month: Optional[int] = Field(
        default=None,
        description="每月执行的日期（schedule_type=monthly_custom/quarterly_custom时必填，1-31）",
    )

    # 一个定时任务就是一次完整的 Agent 执行：Agent 自行规划工具调用，
    # 不存在预配置的多步骤机制（历史 steps 字段已彻底移除）。
    prompt: str = Field(..., min_length=1, description="任务提示词")
    timeout_seconds: int = Field(default=1800, ge=1, description="任务级总超时时间（秒）")

    # 元数据
    created_at: datetime = Field(default_factory=datetime.now, description="创建时间")
    updated_at: datetime = Field(default_factory=datetime.now, description="更新时间")
    last_run_at: Optional[datetime] = Field(default=None, description="上次运行时间")
    next_run_at: Optional[datetime] = Field(default=None, description="下次运行时间")

    # 统计信息
    total_runs: int = Field(default=0, description="总运行次数")
    success_runs: int = Field(default=0, description="成功次数")
    failed_runs: int = Field(default=0, description="失败次数")

    # 创建者信息
    created_by: str = Field(default="user", description="创建者")
    owner_user_id: str = Field(default="system", description="会话归属用户ID")
    owner_username: str = Field(default="scheduled-task", description="会话归属用户名")
    owner_display_name: str = Field(default="定时任务", description="会话归属显示名")
    source_session_id: Optional[str] = None
    source_request_id: Optional[str] = None
    authorization_message: Optional[str] = None
    assistant_recipient: Optional[str] = None
    assistant_matter_id: Optional[str] = None
    assistant_matter_version: Optional[int] = None
    tags: List[str] = Field(default_factory=list, description="标签")
    workspace_entry: Optional[WorkspaceEntry] = Field(
        default=None,
        description="左侧业务入口配置",
    )
    history_learning: HistoryLearningConfig = Field(
        default_factory=HistoryLearningConfig,
        description="历史执行记忆配置（任务专属案例库 + 长期记忆）",
    )
    business_memory: BusinessMemoryConfig = Field(
        default_factory=BusinessMemoryConfig,
        description="业务记忆配置（仅从本任务合格业务案例归纳，默认关闭）",
    )
    long_term_memory: bool = Field(
        default=True,
        description="是否加载并维护执行模式的长期记忆（常驻层 MEMORY.md 与已整理事实索引）",
    )

    @field_validator("tool_names")
    @classmethod
    def normalize_tool_names(cls, value: Optional[List[str]]) -> Optional[List[str]]:
        if value is None:
            return None
        normalized: List[str] = []
        seen = set()
        for raw_name in value:
            name = raw_name.strip()
            if not name or name in seen:
                continue
            seen.add(name)
            normalized.append(name)
        return normalized

    @model_validator(mode="after")
    def validate_trigger(self):
        if self.schedule_type == ScheduleType.CRON:
            from app.social.assistant_schedule import normalize_schedule
            normalize_schedule("cron", cron=self.cron, timezone_name=self.timezone_name)
        self.prompt = (self.prompt or "").strip()
        if not self.prompt:
            raise ValueError("prompt is required")
        if self.execution_mode == "custom" and not self.tool_names:
            raise ValueError("tool_names is required for custom mode")
        if self.execution_mode != "custom" and self.tool_names is not None:
            raise ValueError("tool_names is only valid for custom mode")
        if self.execution_mode == "workflow" and not (self.workflow_name or "").strip():
            raise ValueError("workflow_name is required for workflow mode")
        if self.execution_mode != "workflow" and (self.workflow_name is not None or self.workflow_args):
            raise ValueError("workflow_name/workflow_args are only valid for workflow mode")
        if self.skill_id is not None:
            skill_id = self.skill_id.strip()
            if not skill_id or any(part in skill_id for part in ("/", "\\", "..")):
                raise ValueError("skill_id must be a safe published skill id")
            self.skill_id = skill_id
        if self.knowledge_base_binding is not None:
            binding = self.knowledge_base_binding.strip()
            if not binding or any(part in binding for part in ("/", "\\", "..")):
                raise ValueError("knowledge_base_binding must be a safe binding key")
            self.knowledge_base_binding = binding
        if self.trigger_type == TriggerType.SCHEDULE and self.schedule_type is None:
            raise ValueError("schedule_type is required for schedule tasks")
        if self.trigger_type == TriggerType.EVENT and not (self.event_type or "").strip():
            raise ValueError("event_type is required for event tasks")
        if self.trigger_type == TriggerType.SCHEDULE and self.schedule_type in (
            ScheduleType.MONTHLY_CUSTOM,
            ScheduleType.QUARTERLY_CUSTOM,
        ):
            if self.day_of_month is None or self.hour is None or self.minute is None:
                raise ValueError("day_of_month, hour and minute are required for monthly/quarterly schedule")
            if not 1 <= self.day_of_month <= 31:
                raise ValueError("day_of_month must be between 1 and 31")
            if not 0 <= self.hour <= 23:
                raise ValueError("hour must be between 0 and 23")
            if not 0 <= self.minute <= 59:
                raise ValueError("minute must be between 0 and 59")
        if self.trigger_type == TriggerType.SCHEDULE and self.schedule_type == ScheduleType.WEEKLY_CUSTOM:
            if self.day_of_week is None or self.hour is None or self.minute is None:
                raise ValueError("day_of_week, hour and minute are required for weekly_custom schedule")
            if not 0 <= self.day_of_week <= 6:
                raise ValueError("day_of_week must be between 0 and 6")
            if not 0 <= self.hour <= 23:
                raise ValueError("hour must be between 0 and 23")
            if not 0 <= self.minute <= 59:
                raise ValueError("minute must be between 0 and 59")
        if self.trigger_type == TriggerType.SCHEDULE and self.schedule_type == ScheduleType.DAILY_HOURS_CUSTOM:
            if not self.hours or self.minute is None:
                raise ValueError("hours and minute are required for daily_hours_custom schedule")
            if any(not isinstance(h, int) or not 0 <= h <= 23 for h in self.hours):
                raise ValueError("each hour must be an integer between 0 and 23")
            if not 0 <= self.minute <= 59:
                raise ValueError("minute must be between 0 and 59")
        if self.broadcast_enabled and not self.target_user_ids:
            raise ValueError("target_user_ids is required when broadcast_enabled=true")
        return self

    class Config:
        json_schema_extra = {
            "example": {
                "task_id": "task_001",
                "name": "每日O3污染分析",
                "description": "每天早上8点分析广州昨天的O3污染情况",
                "execution_mode": "expert",
                "schedule_type": "daily_8am",
                "enabled": True,
                "prompt": "查询广州昨天的O3浓度数据并生成污染分析报告",
                "timeout_seconds": 1800,
                "tags": ["O3", "广州", "日报"]
            }
        }
