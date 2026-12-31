"""站点统计分析接口的字段归一化与缺失值处理。

平台 StationDataStatisticQueryService 的统计值可能是数值、数字字符串、
“—”、NaN 或 99999（无排名哨兵）。这些都不能被折算成 0 或有效排名；
这里只做确定性转换，不推断平台未给出的原因。
"""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any


MISSING_TEXT = frozenset({"", "-", "—", "–", "--", "——", "－", "None", "none", "null", "NULL"})
RANK_SENTINEL = 99999


def parse_number(value: Any) -> tuple[int | float | None, str]:
    """返回 (数值或 None, 状态)。状态为 valid / missing / invalid。"""
    if value is None:
        return None, "missing"
    if isinstance(value, bool):
        return None, "invalid"
    if isinstance(value, (int, float)):
        try:
            number = float(value)
        except OverflowError:
            return None, "invalid"
        if not math.isfinite(number):
            return None, "invalid"
        if number == -99:
            return None, "missing"
        return _clean_number(number), "valid"
    if not isinstance(value, str):
        return None, "invalid"
    text = value.strip()
    if text in MISSING_TEXT:
        return None, "missing"
    try:
        number = float(text)
    except ValueError:
        return None, "invalid"
    if not math.isfinite(number):
        return None, "invalid"
    if number == -99:
        return None, "missing"
    return _clean_number(number), "valid"


def parse_rank(value: Any) -> int | None:
    """平台 rank<=0 或 99999 表示无排名，保留 None；其余只接受整数。"""
    number, status = parse_number(value)
    if status != "valid" or number is None:
        return None
    if isinstance(number, float):
        if not number.is_integer():
            return None
        number = int(number)
    if number <= 0 or number == RANK_SENTINEL:
        return None
    return number


def clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if text in MISSING_TEXT:
        return None
    return text


def _clean_number(number: float) -> int | float:
    if number.is_integer():
        return int(number)
    return number


def snake_key(key: str) -> str:
    """平台 DTO 键名转 snake_case，兼容 pM2_5/o3_8H/cO 等大小写变体。"""
    text = str(key)
    prefix_map = (
        ("pM2_5", "pm2_5"),
        ("PM2_5", "pm2_5"),
        ("pM25", "pm25"),
        ("PM25", "pm25"),
        ("pM10", "pm10"),
        ("PM10", "pm10"),
        ("pM2.5", "pm2_5"),
        ("nO2", "no2"),
        ("NO2", "no2"),
        ("sO2", "so2"),
        ("SO2", "so2"),
        ("o3_8H", "o3_8h"),
        ("O3_8H", "o3_8h"),
        ("cO", "co"),
        ("CO", "co"),
    )
    for old, new in prefix_map:
        if text.startswith(old):
            text = new + text[len(old):]
            break
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    text = re.sub(r"_+", "_", text)
    return text.strip("_").lower()


def normalize_time_text(value: Any) -> str | None:
    text = clean_text(value)
    if text is None:
        return None
    normalized = text.replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            stamp = datetime.strptime(normalized, fmt)
            if fmt == "%Y-%m-%d":
                return stamp.strftime("%Y-%m-%d")
            return stamp.strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return normalized


def empty_field_stats() -> dict[str, int]:
    return {"valid": 0, "missing": 0, "invalid": 0}


def add_field_status(stats: dict[str, dict[str, int]], field: str, status: str) -> None:
    bucket = stats.setdefault(field, empty_field_stats())
    if status not in bucket:
        status = "invalid"
    bucket[status] += 1
