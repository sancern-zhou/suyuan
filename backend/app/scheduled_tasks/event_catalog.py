"""Registered event types available to task configuration clients."""

from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from app.project_config.models import ProjectManifest


class EventDefinition(BaseModel):
    event_type: str
    label: str
    description: str
    filter_fields: list[str] = Field(default_factory=list)


_EVENT_DEFINITIONS: dict[str, EventDefinition] = {
    "jiangsu.smart_event.alarm": EventDefinition(
        event_type="jiangsu.smart_event.alarm",
        label="江苏智能事件告警线索",
        description="江苏告警线索证据包已准备完成，由智能事件 Agent 分析线索并定义最终事件类型",
        filter_fields=["clue_type", "site_id", "site_name"],
    ),
    "jiangsu.station_fault.detected": EventDefinition(
        event_type="jiangsu.station_fault.detected",
        label="江苏站点故障告警",
        description="江苏平台告警或监测异常已触发，且诊断证据包已准备完成",
        filter_fields=["source_type", "station_code", "alarm_type", "severity"],
    ),
    "jiangsu.fault_work_order.review_requested": EventDefinition(
        event_type="jiangsu.fault_work_order.review_requested",
        label="江苏故障工单审核",
        description="江苏故障工单到达省中心审核节点，且 SOP 审核证据包已准备完成",
        filter_fields=[
            "work_order_code",
            "station_code",
            "current_point",
            "sop_id",
            "fault_event_type",
        ],
    ),
    "jiangsu.data_audit.review_requested": EventDefinition(
        event_type="jiangsu.data_audit.review_requested",
        label="江苏数据审核AI复核",
        description="江苏审核平台站点已完成初审，平台证据包（初审结果/恒值/离群值三页签）已准备完成",
        filter_fields=[
            "station_code",
            "station_name",
            "city_name",
            "district_name",
            "audit_day",
            "station_state",
        ],
    ),
}


def _event_belongs_to_project(event_type: str, project: str) -> bool:
    """按事件命名空间归属过滤：事件类型以项目事件前缀开头即归属该项目。

    事件类型约定 ``<项目事件前缀>.<事件名>``；前缀取 manifest.project 及其去掉部署
    后缀的首段（jiangsu-ops -> jiangsu，兼容分支自持目录中已有的 jiangsu.* 命名）。
    事件目录中的项目专属事件（如 <project>.*）不再向其他项目部署暴露。
    """
    if not project:
        return True
    prefixes = [f"{project}."]
    head = project.split("-")[0]
    if head and head != project:
        prefixes.append(f"{head}.")
    return event_type.startswith(tuple(prefixes))


def get_event_definitions(manifest: "ProjectManifest | None" = None) -> list[EventDefinition]:
    """返回事件目录；传入 manifest 时按部署项目过滤命名空间。"""
    if manifest is None:
        return list(_EVENT_DEFINITIONS.values())
    return [
        definition
        for definition in _EVENT_DEFINITIONS.values()
        if _event_belongs_to_project(definition.event_type, manifest.project)
    ]


def get_event_definition(
    event_type: str, manifest: "ProjectManifest | None" = None
) -> EventDefinition | None:
    definition = _EVENT_DEFINITIONS.get(event_type)
    if definition is None:
        return None
    if manifest is not None and not _event_belongs_to_project(
        event_type, manifest.project
    ):
        return None
    return definition
