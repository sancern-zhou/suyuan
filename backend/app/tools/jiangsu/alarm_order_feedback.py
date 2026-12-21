"""Format platform alarm work-order detail into smart-event feedback.

The platform detail API ``operation/AlarmOrder/GetWorkingOrderInfo`` (as
consumed by the platform front-end ``AlarmStepList.vue``) returns filled
feedback in ``workFlowInfo.stepList[*].orderDetailDto`` and uploaded files in
``stepList[*].commonFile``.  Smart-event feedback records show a plain text
summary plus attachment file names only; this module turns those platform
fields into readable Chinese text without leaking file paths.
"""

from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

MAX_FEEDBACK_CHARS = 8000
MAX_ATTACHMENTS = 20
_PROCESS_ORDER_TYPES = {
    "PersonIntrusionProcess": "PersonIntrusion",
    "FogCannonProcess": "FogCannon",
    "InstrumentFaultProcess": "InstrumentFault",
}
_VIDEO_REVIEW_FORM = "PersonIntrusionVideoReview"
_INTERFERENCE_FORMS = frozenset({
    "PersonIntrusionInterferenceReview", "FogCannonInterferenceReview",
})
_ARCHIVE_FORMS = frozenset({"PersonIntrusionArchive", "FogCannonArchive"})
_ATTACHMENT_KEYS = ("commonFile", "commonFile1", "commonFile2")


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _yes_no(value: Any) -> str:
    if isinstance(value, bool):
        return "是" if value else "否"
    text = _text(value).casefold()
    if text == "true":
        return "是"
    if text == "false":
        return "否"
    return _text(value)


def _has_value(value: Any) -> bool:
    return value is not None and (not isinstance(value, str) or value.strip() != "")


def _field(label: str, value: Any) -> str:
    return f"{label}：{_yes_no(value)}"


def _alarm_judgment_lines(judgments: Any, order_type: str) -> list[str]:
    if not isinstance(judgments, list):
        return []
    lines: list[str] = []
    for index, item in enumerate(judgments, start=1):
        if not isinstance(item, dict):
            continue
        if order_type == "PersonIntrusion":
            labels = (("isStranger", "是否为陌生人"), ("entryPersonType", "进站人员类型"))
        elif order_type == "FogCannon":
            labels = (
                ("isAlarmInfoCorrect", "报警信息是否正确"),
                ("isSprayedSamplingArea", "是否喷到采样区域/是否触碰采样设备"),
            )
        else:
            labels = (("isJudgmentNormal", "报警研判是否正常"), ("isAffectData", "是否影响数据"))
        parts = [
            _field(label, item[key])
            for key, label in labels
            if _has_value(item.get(key))
        ]
        if parts:
            sequence = _text(item.get("sequence")) or str(index)
            lines.append(f"{sequence}. {'；'.join(parts)}")
    if not lines:
        return []
    return ["报警研判：", *lines]


def _delete_data_text(rows: Any) -> str:
    if not isinstance(rows, list):
        return ""
    planned: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        factor = _text(row.get("factor"))
        date = _text(row.get("date"))
        start = _text(row.get("startTime"))
        end = _text(row.get("endTime"))
        window = f"{start}~{end}时" if start or end else ""
        part = " ".join(item for item in (factor, date, window) if item)
        if part:
            planned.append(part)
    return "；".join(planned)


def _process_step_lines(dto: dict[str, Any], order_type: str) -> list[str]:
    lines = _alarm_judgment_lines(dto.get("alarmJudgments"), order_type)
    if _has_value(dto.get("isUnplannedEntry")):
        lines.append(_field("是否计划外进站", dto.get("isUnplannedEntry")))
    if order_type == "PersonIntrusion" and _text(dto.get("entryVoucherOrderCode")):
        lines.append(f"进站凭证（工单号）：{_text(dto.get('entryVoucherOrderCode'))}")
    if order_type == "InstrumentFault":
        if _text(dto.get("alarmHandlingMethod")):
            lines.append(f"处理方式：{_text(dto.get('alarmHandlingMethod'))}")
        if _text(dto.get("submitRemark")):
            lines.append(f"处理说明：{_text(dto.get('submitRemark'))}")
        if _has_value(dto.get("isRecommendDeleteData")):
            lines.append(_field("是否建议数据剔除", dto.get("isRecommendDeleteData")))
        planned = _delete_data_text(dto.get("suggestedDeleteData"))
        if planned:
            lines.append(f"建议剔除数据：{planned}")
    elif _text(dto.get("submitRemark")):
        lines.append(f"备注：{_text(dto.get('submitRemark'))}")
    return lines


def _step_dto(step: dict[str, Any]) -> dict[str, Any] | None:
    if _text(step.get("formCode")) == "CreateOrder":
        return None
    dto = step.get("orderDetailDto") if isinstance(step.get("orderDetailDto"), dict) else {}
    submitted = dto.get("isSubmit")
    history = dto.get("isHistory")
    if submitted is False and history is not True:
        return None
    return dto


def _step_lines(step: dict[str, Any], order_type: str) -> list[str]:
    form_code = _text(step.get("formCode"))
    dto = _step_dto(step)
    if dto is None:
        return []

    process_type = _PROCESS_ORDER_TYPES.get(form_code)
    if process_type is not None:
        lines = _process_step_lines(dto, process_type or order_type)
    elif form_code == _VIDEO_REVIEW_FORM:
        lines = []
        if _has_value(dto.get("processStatus")):
            lines.append(_field("是否合格", dto.get("processStatus")))
        if _has_value(dto.get("needInterferenceReview")):
            lines.append(_field("是否需要人为干扰组协审", dto.get("needInterferenceReview")))
        if _text(dto.get("submitRemark")):
            lines.append(f"审核意见：{_text(dto.get('submitRemark'))}")
    elif form_code in _INTERFERENCE_FORMS:
        lines = []
        if _has_value(dto.get("processRemark1")):
            lines.append(_field("是否涉及人为干扰", dto.get("processRemark1")))
        if _text(dto.get("submitRemark")):
            lines.append(f"审核意见：{_text(dto.get('submitRemark'))}")
    elif form_code in _ARCHIVE_FORMS:
        lines = []
        if _has_value(dto.get("processRemark1")):
            lines.append(f"人为干扰风险：{_yes_no(dto.get('processRemark1'))}")
        if _has_value(dto.get("processRemark2")):
            lines.append(f"工单质量：{_yes_no(dto.get('processRemark2'))}")
    else:
        lines = []
        if _has_value(dto.get("processStatus")):
            lines.append(_field("是否通过", dto.get("processStatus")))
        if _text(dto.get("submitRemark")):
            lines.append(f"审核说明：{_text(dto.get('submitRemark'))}")

    if not lines:
        return []
    name = _text(step.get("taskName")) or form_code or "处理节点"
    who = _text(dto.get("processUserName") or dto.get("processUser"))
    when = _text(dto.get("processTimeStr"))
    meta = "，".join(part for part in (who, when) if part)
    header = f"{name}（{meta}）" if meta else name
    return [header, *lines]


def _file_name(item: Any) -> str:
    if isinstance(item, str):
        raw = item.strip().split("?", 1)[0].split("#", 1)[0]
        name = PureWindowsPath(raw.replace("/", "\\")).name
        return name if name and name not in {".", ".."} else ""
    if not isinstance(item, dict):
        return ""
    for key in ("fileName", "FILENAME", "filename", "name", "originalName"):
        name = _text(item.get(key))
        if name:
            raw = name.split("?", 1)[0].split("#", 1)[0]
            clean = PureWindowsPath(raw.replace("/", "\\")).name
            return clean if clean and clean not in {".", ".."} else ""
    return ""


def _attachments_for_step(step: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for key in _ATTACHMENT_KEYS:
        files = step.get(key)
        if not isinstance(files, list):
            continue
        for item in files:
            name = _file_name(item)
            if name:
                names.append(name)
    return names


def field_result(detail: dict[str, Any]) -> str:
    """只取现场处理节点，排除流转、审核、人员、附件和派单信息。"""
    steps = (detail.get("workFlowInfo") or {}).get("stepList") or []
    for step in reversed(steps):
        if not isinstance(step, dict):
            continue
        kind = _PROCESS_ORDER_TYPES.get(step.get("formCode"))
        dto = _step_dto(step)
        if not kind or not dto:
            continue
        lines = _alarm_judgment_lines(dto.get("alarmJudgments"), kind)
        for key, label in (("isUnplannedEntry", "是否计划外进站"),
                           ("alarmHandlingMethod", "处理方式"), ("submitRemark", "处理说明")):
            if isinstance(dto.get(key), (str, bool, int)) and _has_value(dto[key]):
                lines.append(_field(label, dto[key]))
        return "；".join(lines)
    return ""


def summarize_alarm_order_feedback(detail: dict[str, Any]) -> dict[str, Any]:
    """Return readable feedback text and attachment file names for one alarm order."""
    if not isinstance(detail, dict):
        return {"feedback": "", "attachments": []}
    wo = detail.get("wo") if isinstance(detail.get("wo"), dict) else {}
    order_type = _text(wo.get("orderType"))
    workflow = detail.get("workFlowInfo") if isinstance(detail.get("workFlowInfo"), dict) else {}
    steps = workflow.get("stepList") if isinstance(workflow.get("stepList"), list) else []

    sections: list[str] = []
    attachments: list[str] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        lines = _step_lines(step, order_type)
        if lines:
            sections.append("\n".join(lines))
        if _step_dto(step) is None:
            continue
        for name in _attachments_for_step(step):
            if name not in attachments:
                attachments.append(name)

    feedback = "\n\n".join(sections).strip()
    if len(feedback) > MAX_FEEDBACK_CHARS:
        feedback = feedback[: MAX_FEEDBACK_CHARS - 1] + "…"
    return {"feedback": feedback, "attachments": attachments[:MAX_ATTACHMENTS]}
