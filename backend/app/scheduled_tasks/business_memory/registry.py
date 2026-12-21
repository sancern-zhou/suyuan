"""项目注册的业务案例来源。

任务配置只写来源标识；标识必须对应已注册的来源，来源须声明服务该任务。
禁止在任务配置里写任意查询或文件路径。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .contracts import KNOWN_EXPERIENCE_TYPES, BusinessCaseSource

if TYPE_CHECKING:
    from ..models.task import ScheduledTask

_sources: dict[str, BusinessCaseSource] = {}
_project_loaded = False

SOURCE_EXTENSION = "business_case_sources"


def ensure_project_sources_registered() -> None:
    """加载当前项目随代码发布的来源扩展 ``projects/<project>/backend/business_case_sources``。

    扩展包提供 ``register()``，按项目清单注册来源。worker 与独立运行的管理命令都经
    这里解析来源，不必各自注册；项目没有提供扩展即表示没有来源。导入错误向上传递。
    """
    global _project_loaded
    if _project_loaded:
        return
    _project_loaded = True
    from config.settings import settings

    project = str(getattr(settings, "project_id", "") or "").strip()
    if not project:
        return
    from app.project_config.extensions import load_extension

    extension = load_extension(project, SOURCE_EXTENSION)
    register = getattr(extension, "register", None)
    if callable(register):
        register()


def register_business_case_source(source: BusinessCaseSource) -> BusinessCaseSource:
    if not isinstance(source, BusinessCaseSource):
        raise TypeError("business case source must subclass BusinessCaseSource")
    key = str(source.key or "").strip()
    if not key:
        raise ValueError("business case source key is required")
    if not set(source.experience_types) <= set(KNOWN_EXPERIENCE_TYPES):
        raise ValueError(f"business case source {key} declares unknown experience types")
    existing = _sources.get(key)
    if existing is not None and type(existing) is not type(source):
        raise ValueError(f"business case source already registered: {key}")
    _sources[key] = source
    return source


def get_business_case_source(key: str | None) -> BusinessCaseSource | None:
    return _sources.get(str(key or "").strip())


def registered_business_case_sources() -> dict[str, BusinessCaseSource]:
    return dict(_sources)


def resolve_task_source(task: "ScheduledTask") -> BusinessCaseSource | None:
    """任务绑定的来源：标识已注册，且来源声明服务本任务，缺一即为空。"""
    ensure_project_sources_registered()
    source = get_business_case_source(getattr(getattr(task, "business_memory", None), "source", None))
    if source is None or not source.serves(str(task.task_id)):
        return None
    return source
