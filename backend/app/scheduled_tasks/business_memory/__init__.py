"""定时任务业务记忆：只从本任务的合格业务案例归纳经验，严格按任务隔离。

共享层提供契约、来源注册、存储、整合、读取与管理入口；具体来源由项目分支注册
（如江苏智能事件）。通用智能体 MemoryScope、记忆工具与后台整合器保持原样。
"""

from ..models.task import BusinessMemoryConfig, BusinessMemoryMode
from .consolidation import ConsolidationResult, consolidate_task
from .contracts import (
    REFERENCE_CHANGED,
    REFERENCE_MISSING,
    REFERENCE_VALID,
    SOURCE_INCOMPLETE,
    SOURCE_OK,
    BusinessCase,
    BusinessCaseSource,
    DuplicateCase,
    IneligibleCase,
    SourceSnapshot,
    SourceUnavailable,
    build_case,
)
from .eligibility import (
    EXPERIENCE_CHECK_HINT,
    EXPERIENCE_HANDLING_EFFECT,
    EXPERIENCE_ROOT_CAUSE,
    KNOWN_EXPERIENCE_TYPES,
)
from .induction import InductionRejected, InductionOutcome, InputOverBudget
from .reading import BusinessMemoryRead, read_business_memory
from .registry import register_business_case_source, resolve_task_source
from .storage import BusinessMemoryStorage, LeaseLost
from .worker import BusinessMemoryWorker

__all__ = [
    "BusinessMemoryConfig",
    "BusinessMemoryMode",
    "BusinessMemoryWorker",
    "BusinessMemoryStorage",
    "BusinessMemoryRead",
    "BusinessCase",
    "BusinessCaseSource",
    "SourceSnapshot",
    "ConsolidationResult",
    "InductionOutcome",
    "InductionRejected",
    "InputOverBudget",
    "LeaseLost",
    "DuplicateCase",
    "IneligibleCase",
    "SourceUnavailable",
    "EXPERIENCE_CHECK_HINT",
    "EXPERIENCE_ROOT_CAUSE",
    "EXPERIENCE_HANDLING_EFFECT",
    "KNOWN_EXPERIENCE_TYPES",
    "REFERENCE_VALID",
    "REFERENCE_CHANGED",
    "REFERENCE_MISSING",
    "SOURCE_OK",
    "SOURCE_INCOMPLETE",
    "build_case",
    "consolidate_task",
    "read_business_memory",
    "register_business_case_source",
    "resolve_task_source",
]
