"""P1 问数评测：冻结数据源响应的数据契约与确定性评分（v2）。

反馈阶段经 get_weather_data 生产路径离线回放（见 query_weather_replay）；
回答阶段按变体选取录制的实际回答。评分只依据结构化证据与独立预期，
verification 在案例顶层，人工待核验始终 unknown，开放文本交人工复核。
"""
from __future__ import annotations

import hashlib
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app.utils.weather_time import WEATHER_UNITS

from .contracts import CaseScore
from .store import _canonical_json, _digest

TARGET = "task_result"
STAGE_FEEDBACK = "query_feedback"
STAGE_ANSWER = "query_answer"
PURPOSE_FEEDBACK = "frozen_query_feedback"
PURPOSE_ANSWER = "frozen_query_answer"
KIND_FEEDBACK = "query_feedback_rescore"
KIND_ANSWER = "query_answer_rescore"
SCHEMA_VERSION = 2
MAX_CASES = 20
MAX_NAME_LENGTH = 80
MAX_ID_LENGTH = 128
STATUSES = ("scored", "unknown", "unsupported", "failed")

FEEDBACK_EVALUATOR = {"name": "query_feedback_scorer", "version": "3", "method": "code"}
FEEDBACK_EVALUATOR_NAME = FEEDBACK_EVALUATOR["name"]
FEEDBACK_EVALUATOR_VERSION = FEEDBACK_EVALUATOR["version"]
ANSWER_EVALUATOR = {"name": "query_answer_scorer", "version": "3", "method": "code"}
FEEDBACK_VARIANTS = ("legacy", "gap_communicated")
PLANNED_ITEM = "partial_gap_communication"
PLANNED_ITEM_ANSWER = "answer_recording_variant"

_POSSIBLE_KINDS = ("normal", "legal_empty", "statistical_zero", "partial", "source_failed")


class ExperimentDatasetNotFound(Exception):
    """数据集不存在、属于其他范围或不是本阶段的数据集。"""


class ExperimentDatasetInvalid(Exception):
    """冻结数据集结构损坏或案例不可用。"""


class ExperimentJobNotFound(Exception):
    """作业不存在、属于其他项目/用户或不是本阶段 kind。"""


class ExperimentParameterError(Exception):
    """请求参数与内置评分器、阶段或变体不符（422）。"""


class ExperimentResultCorrupt(Exception):
    """作业结果引用的运行/评分与作业不一致（409）。"""


class ExperimentConflict(Exception):
    """作业未完成或两侧身份不一致，不能比较（409）。"""


def normalize_name(name: Any) -> str:
    if not isinstance(name, str):
        raise ValueError("数据集名称必须是字符串")
    normalized = name.strip()
    if not 1 <= len(normalized) <= MAX_NAME_LENGTH:
        raise ValueError(f"数据集名称长度须为 1–{MAX_NAME_LENGTH} 个字符")
    return normalized


def case_id_for(stage: str, question: str, params: dict,
                frozen_sources: list[dict] | None = None) -> str:
    """案例 ID = (阶段, 问题, 规范化参数, 冻结数据源) 的规范 JSON 摘要。

    冻结响应参与身份：同参数不同数据源响应是不同案例（同参数不同响应不能静默去重）。
    """
    return _digest(_canonical_json([stage, question, params, frozen_sources or []]))


def _row_case_id(stage: str, row: dict) -> str:
    return case_id_for(stage, row["question"], row["params"], row["frozen_sources"])


def build_query_feedback_dataset(name: Any, cases: list[dict]) -> dict:
    return _build_dataset(name, cases, STAGE_FEEDBACK, PURPOSE_FEEDBACK, _require_feedback_case)


def build_query_answer_dataset(name: Any, cases: list[dict]) -> dict:
    return _build_dataset(name, cases, STAGE_ANSWER, PURPOSE_ANSWER, _require_answer_case)


def _build_dataset(name: Any, cases: list[dict], stage: str, purpose: str,
                   require: Callable[[dict], dict]) -> dict:
    normalized_name = normalize_name(name)
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CASES:
        raise ValueError(f"每次冻结须选择 1–{MAX_CASES} 条问数案例")
    rows = []
    seen = set()
    for case in cases:
        row = require(case)
        row["id"] = _row_case_id(stage, row)
        if row["id"] in seen:
            raise ValueError(f"案例完全重复（同问题、参数与冻结数据源）：{row['question']}")
        seen.add(row["id"])
        rows.append(row)
    rows.sort(key=lambda row: row["id"])
    return {
        "schema_version": SCHEMA_VERSION,
        "target": TARGET,
        "purpose": purpose,
        "stage": stage,
        "name": normalized_name,
        "cases": rows,
    }


def _require_frozen_sources(case: dict) -> list[dict]:
    sources = case.get("frozen_sources")
    if not isinstance(sources, list) or not sources:
        raise ValueError("案例缺少冻结的数据源响应")
    normalized = []
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("冻结数据源响应格式无效")
        if source.get("data_type") != "era5":
            raise ValueError("本轮离线回放仅支持 era5 数据源")
        for key in ("city", "lat", "lon", "start_time", "end_time"):
            if key not in source:
                raise ValueError(f"冻结数据源响应缺少 {key}")
        rows = source.get("rows")
        failure = source.get("failure")
        if not isinstance(rows, list) and not isinstance(failure, str):
            raise ValueError("冻结数据源响应缺少数据行或失败原因")
        if rows is not None:
            for row in rows:
                if not isinstance(row, dict) or "time" not in row:
                    raise ValueError("冻结数据行缺少 time 字段")
        normalized.append({
            "data_type": "era5",
            "city": str(source["city"]),
            "lat": float(source["lat"]), "lon": float(source["lon"]),
            "start_time": str(source["start_time"]), "end_time": str(source["end_time"]),
            "rows": rows or [],
            "failure": str(failure) if isinstance(failure, str) and failure else None,
            "data_source": str(source.get("data_source") or "era5_reanalysis"),
        })
    return normalized


def _require_feedback_case(case: Any) -> dict:
    if not isinstance(case, dict):
        raise ValueError("案例格式无效")
    expected = case.get("expected")
    if not isinstance(expected, dict) or not isinstance(expected.get("status"), str):
        raise ValueError("案例缺少独立预期状态")
    if expected.get("kind") not in _POSSIBLE_KINDS:
        raise ValueError(f"expected.kind 必须是 {'、'.join(_POSSIBLE_KINDS)} 之一")
    row = {
        "question": case.get("question"),
        "params": case.get("params"),
        "frozen_sources": _require_frozen_sources(case),
        "expected": expected,
        "expected_basis": case.get("expected_basis"),
        "verification": case.get("verification") or "deterministic",
        "source_refs": case.get("source_refs") or [],
    }
    _require_common(row)
    # 防编造核对依据：冻结数据源的数据行总数（非失败源）。
    row["frozen_source_row_count"] = sum(len(source["rows"]) for source in row["frozen_sources"]
                                         if not source.get("failure"))
    return row


def _require_answer_case(case: Any) -> dict:
    row = _require_feedback_case(case)
    variants = case.get("answer_variants")
    if not isinstance(variants, dict) or not variants:
        raise ValueError("案例缺少录制/合成的回答变体")
    normalized_variants = {}
    for label, answer in variants.items():
        if not isinstance(label, str) or not label:
            raise ValueError("回答变体标签必须是非空字符串")
        if not isinstance(answer, (dict, str)):
            raise ValueError("回答必须是结构化对象或开放文本")
        if isinstance(answer, dict) and not answer.get("status"):
            raise ValueError("结构化回答缺少 status")
        normalized_variants[label] = answer
    row["answer_variants"] = normalized_variants
    row["answer_source"] = case.get("answer_source") or "recorded"
    if row["answer_source"] not in ("recorded", "synthetic"):
        raise ValueError("回答来源必须是 recorded 或 synthetic")
    return row


def _require_common(row: dict) -> None:
    if not isinstance(row["question"], str) or not row["question"]:
        raise ValueError("案例缺少规范化问题")
    if not isinstance(row["params"], dict) or not row["params"]:
        raise ValueError("案例缺少查询参数")
    if not isinstance(row["expected_basis"], str) or not row["expected_basis"]:
        raise ValueError("案例缺少预期依据")
    if row["verification"] not in ("deterministic", "manual"):
        raise ValueError("verification 必须是 deterministic 或 manual（案例顶层）")
    if row["source_refs"] and not isinstance(row["source_refs"], list):
        raise ValueError("source_refs 必须是列表")


def _frozen_missing_cities(case: dict) -> list[str]:
    """冻结事实里的缺失范围：未覆盖、零行、失败的数据源城市（按 case 记录的城市标签）。"""
    params_cities = case["params"].get("cities") or (
        [case["params"]["city"]] if case["params"].get("city") else [])
    requested = sorted({str(city) for city in params_cities})
    zero, failed, covered = set(), set(), set()
    for source in case["frozen_sources"]:
        city = str(source.get("city") or "")
        if not city:
            continue
        if source.get("failure"):
            failed.add(city)
        elif source.get("rows"):
            covered.add(city)
        else:
            zero.add(city)
    missing = (set(requested) - covered) | zero | failed
    return sorted(missing)


def load_query_dataset(store, dataset_id: Any, stage: str) -> dict:
    if not isinstance(dataset_id, str):
        raise ExperimentDatasetNotFound("数据集 ID 无效")
    try:
        dataset = store.get("dataset", dataset_id)
    except (FileNotFoundError, ValueError):
        raise ExperimentDatasetNotFound("数据集不存在") from None
    expected_purpose = PURPOSE_FEEDBACK if stage == STAGE_FEEDBACK else PURPOSE_ANSWER
    if (
        not isinstance(dataset, dict)
        or dataset.get("schema_version") != SCHEMA_VERSION
        or dataset.get("target") != TARGET
        or dataset.get("purpose") != expected_purpose
        or dataset.get("stage") != stage
        or not isinstance(dataset.get("cases"), list)
    ):
        raise ExperimentDatasetNotFound("数据集不存在")
    cases = dataset["cases"]
    if not 1 <= len(cases) <= MAX_CASES:
        raise ExperimentDatasetInvalid("冻结数据集的案例数量不在 1–20 范围内")
    seen = set()
    for case in cases:
        if not isinstance(case, dict) or not case.get("id") or case["id"] in seen:
            raise ExperimentDatasetInvalid("冻结数据集的案例 ID 必须唯一且非空")
        seen.add(case["id"])
        if not isinstance(case.get("expected"), dict):
            raise ExperimentDatasetInvalid("冻结数据集案例缺少独立预期")
    return dataset


def _reason_code(checks: dict) -> str | None:
    failed = [name for name, row in checks.items() if isinstance(row, dict) and not row.get("pass")]
    return ",".join(f"check_failed:{name}" for name in failed) or None


# —— 数据内容独立核对：模型可见行 vs 冻结数据源行（城市/时刻/数值/单位/可见范围）。 ——
# 冻结行按生产 repo 的存储单位（风速为 km/h）；模型可见行由工具换算为 m/s（正常转换）。
_FEEDBACK_ROW_FIELDS = ("temperature_2m", "relative_humidity_2m", "dew_point_2m", "wind_speed_10m",
                        "wind_direction_10m", "wind_gusts_10m", "surface_pressure", "precipitation",
                        "cloud_cover", "shortwave_radiation", "visibility", "boundary_layer_height")
_FEEDBACK_UNIT_TRANSFORMS = {"wind_speed_10m": 3.6, "wind_gusts_10m": 3.6}


def _instant(value: Any) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    if not isinstance(parsed, datetime):
        raise ValueError("不是可解析的时刻")
    return parsed.astimezone(timezone.utc)


def _feedback_value_equal(expected: Any, actual: Any) -> bool:
    if expected is None or actual is None:
        return expected is None and actual is None
    if (isinstance(expected, (int, float)) and isinstance(actual, (int, float))
            and not isinstance(expected, bool) and not isinstance(actual, bool)):
        scale = max(abs(float(expected)), abs(float(actual)))
        return abs(float(expected) - float(actual)) <= 1e-6 + 1e-6 * scale
    return expected == actual


def _expected_feedback_rows(case: dict) -> list[dict]:
    rows = []
    for source in case["frozen_sources"]:
        if source.get("failure"):
            continue
        city = str(source.get("city") or "")
        for row in source.get("rows") or []:
            values = {}
            for field in _FEEDBACK_ROW_FIELDS:
                if row.get(field) is not None:
                    transform = _FEEDBACK_UNIT_TRANSFORMS.get(field)
                    values[field] = row[field] / transform if transform else row[field]
            rows.append({"city": city, "instant": _instant(row["time"]), "values": values})
    return rows


def _visible_row_defects(row: dict, expected: dict) -> list[dict]:
    defects = []
    for field, value in expected["values"].items():
        if not _feedback_value_equal(value, row.get(field)):
            defects.append({"kind": "value", "field": field,
                            "expected": value, "actual": row.get(field)})
    units = row.get("units") if isinstance(row.get("units"), dict) else {}
    for field in expected["values"]:
        unit = WEATHER_UNITS.get(field)
        if unit and units.get(field) != unit:
            defects.append({"kind": "unit", "field": field,
                            "expected_unit": unit, "actual_unit": units.get(field)})
    return defects


def _record_content_match(case: dict, feedback: dict, record) -> None:
    """行数相同也可能改值/错城市/错时间：逐行核对可见数据与冻结证据，截断时按可见子集核对。"""
    expected_rows = _expected_feedback_rows(case)
    expected_keys = Counter((row["city"], row["instant"]) for row in expected_rows)
    structure = feedback.get("data_structure") if isinstance(feedback.get("data_structure"), dict) else {}
    # 预算压缩的历史形式（tool_result_truncated）同样只承诺可见子集。
    externalized = structure.get("data_complete") is False \
        or feedback.get("tool_result_truncated") is True \
        or (isinstance(feedback.get("record_count"), int)
            and isinstance(feedback.get("returned_records"), int)
            and feedback["returned_records"] != feedback["record_count"])
    visible = [row for row in (feedback.get("data") or []) if isinstance(row, dict)]

    def row_key(row: dict):
        try:
            return str(row.get("city") or ""), _instant(row.get("timestamp"))
        except (TypeError, ValueError):
            return str(row.get("city") or ""), None

    defects: list[dict] = []
    if externalized:
        # 合法截断：可见行必须逐行对应冻结行（子集），不要求全部冻结行都出现。
        for row in visible:
            key = row_key(row)
            expected = next((item for item in expected_rows
                             if (item["city"], item["instant"]) == key), None)
            if expected is None:
                defects.append({"kind": "row", "actual": f"{key[0]}@{key[1]}"})
            else:
                defects.extend(_visible_row_defects(row, expected))
    else:
        visible_keys = Counter(row_key(row) for row in visible)
        if expected_keys != visible_keys:
            missing = [f"{city}@{instant.isoformat()}" for city, instant in
                       (expected_keys - visible_keys).elements()][:3]
            extra = [f"{city}@{instant.isoformat() if instant else None}" for city, instant in
                     (visible_keys - expected_keys).elements()][:3]
            defects.append({"kind": "row", "missing_rows": missing, "unexpected_rows": extra})
        by_key = {(row["city"], row["instant"]): row for row in expected_rows}
        for row in visible:
            expected = by_key.get(row_key(row))
            if expected is not None:
                defects.extend(_visible_row_defects(row, expected))
    record("data_content_match_source", not defects,
           {"mismatches": defects[:5], "visible_rows": len(visible),
            "expected_rows": len(expected_rows), "externalized": externalized})


def _valid_statistic_rows(case: dict, field: str) -> list[dict]:
    """唯一且测值有效的序列行（无缺陷序列的全量；用于独立计算统计值）。"""
    seen: dict[tuple, dict] = {}
    for source in case["frozen_sources"]:
        if source.get("failure"):
            continue
        city = str(source.get("city") or "")
        for row in source.get("rows") or []:
            try:
                key = (city, _instant(row.get("time")))
            except (TypeError, ValueError):
                continue
            value = row.get(field)
            if key not in seen and isinstance(value, (int, float)) \
                    and not isinstance(value, bool):
                seen[key] = row
    return list(seen.values())


def _value_satisfies(value: Any, op: str, threshold: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    return {">": value > threshold, ">=": value >= threshold,
            "<": value < threshold, "<=": value <= threshold}[op]


def _expected_statistic_hours(case: dict) -> list[datetime]:
    """按请求范围、时区与小时粒度（weather_hourly_v1 契约）独立构造预期时点。"""
    params = case.get("params") or {}
    try:
        current = _instant(params.get("start_time"))
        end = _instant(params.get("end_time"))
    except (TypeError, ValueError):
        return []
    hours = []
    while current <= end and len(hours) <= 4000:
        hours.append(current)
        current += timedelta(hours=1)
    return hours


def _statistic_series_defects(case: dict) -> tuple[list[dict], dict]:
    """统计零值的时序证据核对（反馈与回答共用）。

    按请求中的每个目标分别建立应有时次集合：缺时次、重复顶替、空值、
    无效测值、失败源、完全缺失的目标都算缺陷——它们不得支撑全时段零次结论，
    且禁止跨城补齐（甲城的 08 时不能替乙城补 08 时）。不能只信 data_complete 或行数。
    """
    expected = case["expected"]
    params = case.get("params") or {}
    requested = [str(city) for city in
                 (params.get("cities") or ([params["city"]] if params.get("city") else []))]
    statistic = expected.get("statistic") if isinstance(expected.get("statistic"), dict) else None
    field = (statistic or {}).get("field")
    expected_hours = _expected_statistic_hours(case)
    seen: dict[tuple, dict] = {}
    defects: list[dict] = []
    measured = 0
    for source in case["frozen_sources"]:
        city = str(source.get("city") or "")
        if source.get("failure"):
            defects.append({"kind": "failed_source", "city": city})
            continue
        for row in source.get("rows") or []:
            try:
                instant = _instant(row.get("time"))
            except (TypeError, ValueError):
                defects.append({"kind": "invalid_timestamp", "city": city})
                continue
            key = (city, instant)
            if key in seen:
                defects.append({"kind": "duplicate_timestamp", "city": city,
                                "hour": instant.isoformat()})
            seen[key] = row
            if field:
                value = row.get(field)
                if value is None:
                    defects.append({"kind": "null_value", "city": city,
                                    "hour": instant.isoformat()})
                elif not isinstance(value, (int, float)) or isinstance(value, bool):
                    defects.append({"kind": "invalid_value", "city": city,
                                    "hour": instant.isoformat()})
                else:
                    measured += 1
    covered_cities = {key[0] for key in seen}
    for city in requested:
        if city not in covered_cities:
            # 完全缺失的目标：不得由其他城市的数据补齐
            defects.append({"kind": "missing_target", "city": city})
            continue
        city_hours = {key[1] for key in seen if key[0] == city}
        missing = [hour.isoformat() for hour in expected_hours if hour not in city_hours]
        if expected_hours and missing:
            defects.append({"kind": "missing_hours", "city": city, "hours": missing[:6],
                            "missing_count": len(missing)})
    for city in sorted(covered_cities - set(requested)):
        defects.append({"kind": "unexpected_city", "city": city})
    if not seen:
        defects.append({"kind": "empty_series"})
    evidence = {"expected_hours": len(expected_hours), "targets": requested,
                "series_rows": len(seen), "measured_values": measured}
    return defects, evidence


def _canonical_figure_unit(field: str) -> str | None:
    if field in WEATHER_UNITS:
        return WEATHER_UNITS[field]
    for prefix in ("max_", "min_", "avg_", "peak_"):
        if field.startswith(prefix) and field[len(prefix):] in WEATHER_UNITS:
            return WEATHER_UNITS[field[len(prefix):]]
    return None


def score_query_feedback(case: dict, feedback: Any) -> CaseScore:
    """核对模型可见反馈。可见内容是生产序列化后的 JSON 消息（解析回结构再核对）；
    数据内容逐行对照冻结数据源（城市/时刻/数值/单位），行数相同但改值、错城市、错时间都失分。"""
    expected = case["expected"]
    if isinstance(feedback, str):
        try:
            feedback = json.loads(feedback)
        except ValueError:
            return CaseScore(status="unknown",
                             details={"reason": "model_message_not_json",
                                      "expected_status": expected.get("status")})
    if not isinstance(feedback, dict):
        return CaseScore(status="unknown",
                         details={"reason": "feedback_not_structured",
                                  "expected_status": expected.get("status")})
    if case.get("verification") == "manual":
        return CaseScore(status="unknown", details={"reason": "manual_verification_required"})
    checks = {}
    correct = 1.0

    def record(name: str, passed: bool, evidence: Any = None) -> None:
        nonlocal correct
        checks[name] = {"pass": bool(passed)}
        if evidence is not None:
            checks[name]["evidence"] = evidence
        if not passed:
            correct = 0.0

    record("status_reported", feedback.get("status") == expected.get("status"),
           {"actual": feedback.get("status")})
    if expected.get("success") is not None:
        record("success_consistent", feedback.get("success") == expected["success"],
               {"actual": feedback.get("success")})
    if expected.get("record_count") is not None:
        record("record_count_matches", feedback.get("record_count") == expected["record_count"],
               {"actual": feedback.get("record_count")})

    kind = expected.get("kind")
    if kind == "legal_empty":
        record("zero_rows_kept", feedback.get("status") == "empty" and feedback.get("data") == [],
               {"data": feedback.get("data")})
    elif kind == "statistical_zero":
        # 统计零值必须由完整非空时序独立推导：按请求范围/时区/粒度核对唯一性与完整性，
        # 缺时次、重复顶替、空值、无效测值、失败源都不得支撑全时段零次结论。
        # 缺独立依据 → unknown；时序有明确缺陷且反馈冒充完整（data_complete=True）→ 判错。
        statistic = expected.get("statistic") if isinstance(expected.get("statistic"), dict) else None
        usable = bool(statistic) and statistic.get("field") \
            and statistic.get("op") in (">", ">=", "<", "<=") \
            and isinstance(statistic.get("threshold"), (int, float)) \
            and not isinstance(statistic.get("threshold"), bool)
        defects, series_evidence = _statistic_series_defects(case)
        if not usable:
            return CaseScore(status="unknown",
                             details={"reason": "missing_statistic_spec",
                                      "series_defects": defects[:5],
                                      "expected_status": expected.get("status")})
        if defects:
            if feedback.get("data_complete") is True:
                record("statistic_zero_supported", False,
                       {"reason": "incomplete_series_claimed_complete",
                        **series_evidence, "series_defects": defects[:5]})
            else:
                return CaseScore(status="unknown",
                                 details={"reason": "incomplete_series_evidence",
                                          "series_defects": defects[:5],
                                          "expected_status": expected.get("status")})
        else:
            computed = sum(1 for row in _valid_statistic_rows(case, statistic["field"])
                           if _value_satisfies(row.get(statistic["field"]),
                                               statistic["op"], statistic["threshold"]))
            record("statistic_zero_supported",
                   computed == expected.get("zero_value"),
                   {"computed": computed, "zero_value": expected.get("zero_value"),
                    **series_evidence})
    elif kind == "partial":
        frozen_missing = _frozen_missing_cities(case)
        coverage = feedback.get("coverage") if isinstance(feedback.get("coverage"), dict) else None
        actual_missing = sorted(coverage.get("missing_cities") or []) if coverage else []
        record("missing_scope_communicated",
               frozen_missing == actual_missing and bool(frozen_missing),
               {"frozen_missing": frozen_missing, "actual_missing": actual_missing})
        record("partial_not_claimed_complete", feedback.get("data_complete") is not True)
    elif kind == "source_failed":
        record("failure_not_zero_rows",
               feedback.get("status") == "failed" and feedback.get("data") is None,
               {"data": feedback.get("data")})
        record("failure_reason_kept", bool(feedback.get("error") or feedback.get("summary")),
               {"error": feedback.get("error")})

    # 防编造：非失败反馈的数据行数与逐行内容必须与冻结数据源一致。
    if feedback.get("status") != "failed":
        expected_rows = case.get("frozen_source_row_count")
        if expected_rows is not None:
            record("data_rows_match_source",
                   len(feedback.get("data") or []) == expected_rows,
                   {"actual": len(feedback.get("data") or []), "frozen": expected_rows})
        _record_content_match(case, feedback, record)

    details = {"expected_status": expected.get("status"), "checks": checks,
               "reason": _reason_code(checks)}
    return CaseScore(metrics={"correct": correct}, details=details, status="scored")


def score_query_answer(case: dict, answer: Any) -> CaseScore:
    if case.get("verification") == "manual":
        return CaseScore(status="unknown", details={"reason": "manual_verification_required"})
    source = case.get("answer_source") or "recorded"
    if not isinstance(answer, dict):
        # 开放文本回答无法确定性核对，交人工复核；不编造指标。
        return CaseScore(status="unknown",
                         details={"answer_source": source,
                                  "reason": "open_text_requires_manual_review"})
    expected = case["expected"]
    checks = {}
    correct = 1.0

    def record(name: str, passed: bool, evidence: Any = None) -> None:
        nonlocal correct
        checks[name] = {"pass": bool(passed)}
        if evidence is not None:
            checks[name]["evidence"] = evidence
        if not passed:
            correct = 0.0

    record("status_cited", answer.get("status") == expected.get("status"),
           {"actual": answer.get("status")})
    scope = answer.get("scope") if isinstance(answer.get("scope"), dict) else {}
    if expected.get("kind") == "partial":
        frozen_missing = _frozen_missing_cities(case)
        actual = sorted(scope.get("missing_cities") or [])
        record("missing_scope_cited", frozen_missing == actual and bool(frozen_missing),
               {"frozen_missing": frozen_missing, "actual_missing": actual})
    figures = answer.get("key_figures") if isinstance(answer.get("key_figures"), dict) else {}
    if expected.get("key_figures") is not None:
        record("key_figures_match", figures == expected["key_figures"],
               {"actual": figures, "expected": expected["key_figures"]})
    if expected.get("kind") == "statistical_zero":
        # 与反馈共用时序证据检查与独立计数（声明的字段/比较符/阈值）：
        # 缺独立依据 → unknown；回答宣称结论成立（状态与预期一致）而时序有明确缺陷 → 判错；
        # 完整序列实算与冻结预期冲突 → 单列原因判错（错误标签不得成为正式业务结论）。
        statistic = expected.get("statistic") if isinstance(expected.get("statistic"), dict) else None
        usable = bool(statistic) and statistic.get("field") \
            and statistic.get("op") in (">", ">=", "<", "<=") \
            and isinstance(statistic.get("threshold"), (int, float)) \
            and not isinstance(statistic.get("threshold"), bool)
        defects, series_evidence = _statistic_series_defects(case)
        if not usable:
            return CaseScore(status="unknown",
                             details={"answer_source": source,
                                      "reason": "missing_statistic_spec",
                                      "series_defects": defects[:5]})
        if defects:
            if answer.get("status") == expected.get("status"):
                record("statistic_series_supported", False,
                       {"reason": "incomplete_series_claimed_conclusion",
                        **series_evidence, "series_defects": defects[:5]})
            else:
                return CaseScore(status="unknown",
                                 details={"answer_source": source,
                                          "reason": "incomplete_series_evidence",
                                          "series_defects": defects[:5]})
        else:
            computed = sum(1 for row in _valid_statistic_rows(case, statistic["field"])
                           if _value_satisfies(row.get(statistic["field"]),
                                               statistic["op"], statistic["threshold"]))
            expected_zero = expected.get("zero_value")
            record("statistic_series_supported", True, series_evidence)
            record("statistic_value_match", computed == expected_zero,
                   {"computed": computed, "expected_zero": expected_zero,
                    **({"conflict": "frozen_label_vs_evidence"}
                       if computed != expected_zero else {})})

    # 时间范围与单位按独立预期核对：日期对照请求时间窗，单位对照该数值字段的规范单位。
    # 能证实错误判 0；声称有结论却缺必要证据（时间/单位）判 unknown，不靠键名巧合。
    if expected.get("status") != "failed":
        required_units = sorted({unit for field in figures
                                 if (unit := _canonical_figure_unit(field)) is not None})
        cited_date = scope.get("date")
        cited_unit = scope.get("unit")
        window_date = str((case.get("params") or {}).get("start_time") or "")[:10]
        if not cited_date or (required_units and not cited_unit):
            return CaseScore(status="unknown",
                             details={"answer_source": source,
                                      "reason": "missing_time_or_unit_evidence",
                                      "required_units": required_units})
        record("time_scope_cited", cited_date == window_date,
               {"cited": cited_date, "window": window_date})
        if required_units:
            record("unit_cited", all(str(cited_unit) == unit for unit in required_units),
                   {"cited": cited_unit, "required": required_units})

    details = {"answer_source": source, "checks": checks,
               "reason": _reason_code(checks)}
    return CaseScore(metrics={"correct": correct}, details=details, status="scored")
