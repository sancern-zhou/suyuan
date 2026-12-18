"""智能事件研判中由系统确定的部分：定级规则表、AI 建议与固定详情区块。

模型只判断事实（事件类型、数据影响、合规解释、有无残余风险、证据不足的原因），
建议等级与 AI 建议按《研判规则》的定级表在这里推导，详情区块的标题与 key 也在这里
固定下来。提交工具、增量简报与前端读的是同一份结构，不再各拼一套。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal

SMART_EVENT_SUBMIT_TOOL = "jiangsu_submit_smart_event_judgment"
CATEGORY = "智能事件"
CHINA_TZ = timezone(timedelta(hours=8))

# 与 jiangsu_smart_event.AI_EVENT_TYPES 同一口径；测试守门两边不漂移。
EventType = Literal[
    "疑似雾炮喷淋",
    "疑似人员进入采样区干扰操作",
    "疑似仪器故障",
    "疑似外界环境影响",
    "疑似站房停电",
    "疑似公共系统异常",
    "疑似站房环境影响",
    "合规运维核查",
    "数据异常待研判",
    "其他待人工复核",
]
DataImpact = Literal["有数据影响", "无数据影响", "待确认"]
ComplianceResult = Literal["完全解释", "部分解释", "不能解释", "无合规记录"]

# 人为干扰两类不得与真实外界环境污染混用（见研判规则「站房环境、外界环境和超限」）。
HUMAN_INTERFERENCE_TYPES = ("疑似雾炮喷淋", "疑似人员进入采样区干扰操作")
PENDING_EVENT_TYPES = ("数据异常待研判", "其他待人工复核")

ANALYSIS_KEYS = (
    ("station_series_analysis", "本站时序"),
    ("regional_comparison_analysis", "区域背景"),
    ("data_impact_assessment", "数据影响判断"),
    ("logic_direction_check", "事件与数据逻辑方向校验"),
)

# 等级 → AI 建议：需处置、需人工确认正常结论、需人工补证。
LEVEL_DECISIONS = {
    "P0": "needs_action",
    "P1": "needs_action",
    "P2": "needs_action",
    "P3": "approve",
    "待确认": "needs_evidence",
}

CONCLUSION_TITLE = "事件结论"
NARRATIVE_TITLE = "事件脉络"
WORK_ORDER_TITLE = "待派发工单"
ANALYSIS_TITLE = "数据分析"
HISTORY_TITLE = "历史对照"
CONTINUITY_TITLE = "连续性判断"

# 事件链节点的默认解读：模型没给更具体的事实时用它，节点上不空着。
NARRATIVE_DEFAULT_NOTES = {
    "event_onset": "本站小时数据首个明显偏离背景水平的时次。",
    "event_recovered": "指标回到事件前水平的时次。",
}


def needs_insufficient_reason(event_type: str, data_impact: str) -> bool:
    """数据影响待确认或事件类型仍待定时，必须说明关键证据不足在哪里。"""
    return data_impact == "待确认" or event_type in PENDING_EVENT_TYPES


def derive_level(event_type: str, data_impact: str, compliance: str, residual_risk: bool | None) -> tuple[str, str]:
    """定级表 → (建议等级, 推导依据)。调用前须已通过枚举与组合校验。"""
    if data_impact == "待确认" or event_type in PENDING_EVENT_TYPES:
        return "待确认", "事件类型或数据影响仍为待定，关键证据不足，不套用低风险等级"
    if data_impact == "有数据影响":
        if compliance == "完全解释":
            return "P2", "有数据影响，但合规记录完全解释"
        if event_type in HUMAN_INTERFERENCE_TYPES:
            return "P0", "疑似人为干扰，有数据影响，且合规记录不能完全解释"
        return "P1", "有数据影响，且合规记录不能完全解释"
    if residual_risk:
        return "P2", "无数据影响，但仍存在未消除的设备、环境或行为风险"
    return "P3", "无数据影响，且全部线索已合理解释、无剩余异常或风险"


def local_time(value: datetime) -> datetime:
    """模型给的本地时间不带时区时按北京时间理解，统一成不带时区的本地时间。"""
    if value.tzinfo is None:
        return value
    return value.astimezone(CHINA_TZ).replace(tzinfo=None)


def _field(key: str, label: str, value) -> dict:
    return {"key": key, "label": label, "value": str(value)}


def conclusion_section(event_type: str, data_impact: str, suggested_level: str, compliance: str,
                       level_basis: str) -> dict:
    fields = [
        _field("event_type", "事件类型", event_type),
        _field("data_impact", "数据影响", data_impact),
        _field("suggested_level", "建议等级", suggested_level),
        _field("compliance_explanation_result", "合规解释", compliance),
        _field("level_basis", "等级依据", level_basis),
    ]
    return {"title": CONCLUSION_TITLE, "fields": fields}


def narrative_section(*, onset: datetime | None, recovered: datetime | None,
                      onset_note: str, recovered_note: str,
                      alarm: str, cause: str, impact: str) -> dict:
    """研判过程挂到事件链节点：带 @时刻 的节点按时刻区分，判定不了的时点不写。"""
    fields = []
    for prefix, label, when, note in (
        ("event_onset", "异常开始", onset, onset_note),
        ("event_recovered", "数据恢复", recovered, recovered_note),
    ):
        if when is not None:
            stamp = local_time(when).isoformat(timespec="seconds")
            fields.append(_field(f"{prefix}@{stamp}", label, note or NARRATIVE_DEFAULT_NOTES[prefix]))
    fields.extend((
        _field("event_alarm", "告警与数据", alarm),
        _field("event_cause", "成因判断", cause),
        _field("event_impact", "数据影响", impact),
    ))
    return {"title": NARRATIVE_TITLE, "fields": fields}


def analysis_section(analysis: dict) -> dict:
    return {"title": ANALYSIS_TITLE, "fields": [
        _field(key, label, analysis[key]) for key, label in ANALYSIS_KEYS
    ]}


def work_order_section(content: str) -> dict:
    return {"title": WORK_ORDER_TITLE, "fields": [_field("work_order_content", "工单内容", content)]}


def history_section(history_comparison: str) -> dict:
    return {"title": HISTORY_TITLE, "fields": [_field("history_comparison", "历史对照", history_comparison)]}


def continuity_section(same_cause: str, continuity_basis: str) -> dict:
    return {"title": CONTINUITY_TITLE, "fields": [
        _field("same_cause", "与上一轮同因", same_cause),
        _field("continuity_basis", "连续性依据", continuity_basis),
    ]}
