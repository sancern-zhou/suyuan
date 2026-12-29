"""事件标准化和证据分组共用的平台告警编号。"""


def alarm_record_id(record: object) -> str | None:
    if not isinstance(record, dict):
        return None
    for key in ("id", "alarmId", "callId"):
        value = record.get(key)
        if value is None:
            continue
        text = str(value)
        if text.strip():
            return text
    return None
