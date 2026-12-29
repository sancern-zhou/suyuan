# -*- coding: utf-8 -*-
"""仪器参数告警的受控模板解析与映射/分组（方案 10.3；评审 14.2 首条 PM10 采样流量路径）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.jiangsu_fault_reason_graph.grouping import build_groups
from app.services.jiangsu_fault_reason_graph.mapping import (
    INSTRUMENT_TEMPLATE,
    MappingError,
    PhenomenonMap,
    parse_instrument_parameter_alarm,
)

GRAPH_DIR = Path(__file__).resolve().parents[3] / "projects" / "jiangsu-ops" / "fault_reason_graph"
TAG_NAME = "仪器状态超上下限报警"
FLOW_TAG = "PM10-TH-2000PM-采样流量的值为17.973L/min，超过限定值【17.201】"


def _repo_mapping() -> PhenomenonMap:
    return PhenomenonMap.from_dict(json.loads((GRAPH_DIR / "phenomenon_map.json").read_text(encoding="utf-8")))


def _tag(tag_id: str, rule: str, obj: str, *, start: str = "2026-12-28T10:00:00+08:00",
         end: str | None = None, category: str = "报警", source: str = "子站报警", clue_id: str | None = None) -> dict:
    return {"tag_id": tag_id, "clue_id": clue_id or tag_id, "tag_name": rule, "tag_category": category,
            "tag_source": source, "tag_object": obj, "tag_start_time": start, "tag_end_time": end or start}


def _event(tags: list[dict], *, call_type: str = "Instrument", alarm_id: str = "201") -> dict:
    return {"event_id": "alarm:e1", "site_id": "3001A", "clue_tags": tags,
            "evidence": {"alarms": [{"id": alarm_id, "callType": call_type, "ddRuleType": TAG_NAME}]}}


# ---------- 模板解析 ----------

@pytest.mark.parametrize("text, expected", [
    (FLOW_TAG, ("PM10", "TH", "2000PM", "采样流量", "17.973", "L/min", "超过", "17.201")),
    ("PM10-TE-SHARP5030i-采样流量的值为0.000l/min，低于限定值【16.199】",
     ("PM10", "TE", "SHARP5030i", "采样流量", "0.000", "l/min", "低于", "16.199")),
    ("PM2.5-API-M200-采样流量的值为0.4LPM，低于限定值【0.75】",
     ("PM2.5", "API", "M200", "采样流量", "0.4", "LPM", "低于", "0.75")),
    ("NO2-TE-42i-NO斜率的值为1.302，超过限定值【1.300】",
     ("NO2", "TE", "42i", "NO斜率", "1.302", "", "超过", "1.300")),
    ("SO2-EC-采样流量", None),
    ("PM10-TE-SHARP5030i-光浊度计斜率的值为315.624，与前一组【300.000】比较偏差", None),
    ("", None), (None, None),
])
def test_instrument_template_parses_registered_template_only(text, expected):
    parsed = parse_instrument_parameter_alarm(text)
    if expected is None:
        assert parsed is None
        return
    assert (parsed.factor, parsed.vendor, parsed.model, parsed.parameter, parsed.value,
            parsed.unit, parsed.direction, parsed.limit) == expected
    assert parsed.device_model == f"{expected[1]}-{expected[2]}"


# ---------- 参数维度映射 ----------

def test_param_template_maps_pm10_sampling_flow_and_marks_unknown_dims():
    mapping = _repo_mapping()
    assert mapping.template_for(TAG_NAME, call_type="Instrument") == INSTRUMENT_TEMPLATE
    mapped = mapping.resolve(TAG_NAME, call_type="Instrument", factor="PM10", parameter="采样流量")
    assert mapped.status == "mapped" and mapped.phenomenon == "phenomenon.pm.flow_alarm"
    # 因子已知但参数没登记 / 参数已知但因子没登记：显式未登记，不退化成任何现象
    other_param = mapping.resolve(TAG_NAME, call_type="Instrument", factor="PM10", parameter="光强A")
    assert other_param.status == "out_of_scope" and "该参数未登记现象" in other_param.reason
    other_factor = mapping.resolve(TAG_NAME, call_type="Instrument", factor="PM2.5", parameter="采样流量")
    assert other_factor.status == "out_of_scope" and "该因子的此参数未登记现象" in other_factor.reason
    # 因子未知 → 未定；参数缺失 → 信息不足
    assert mapping.resolve(TAG_NAME, call_type="Instrument", parameter="采样流量").status == "unresolved"
    assert mapping.resolve(TAG_NAME, call_type="Instrument", factor="PM10").status == "info_missing"
    # 模板问题经 template_issue 传回：信息不足 / 条件冲突
    missing = mapping.resolve(TAG_NAME, call_type="Instrument",
                              template_issue=("info_missing", "仪器告警模板不匹配"))
    assert missing.status == "info_missing" and "模板" in missing.reason
    conflict = mapping.resolve(TAG_NAME, call_type="Instrument", factor="PM10", parameter="采样流量",
                               template_issue=("conflict", "单位不在允许范围"))
    assert conflict.status == "conflict" and "单位" in conflict.reason
    # 允许单位（小写）登记在映射表里
    assert set(mapping.units_for(TAG_NAME, call_type="Instrument", parameter="采样流量")) == {
        "l/min", "ml/min", "lpm", "slpm"}


@pytest.mark.parametrize("raw, fragment", [
    ({"rule": "x", "call_type": "Instrument", "param_template": "unknown_v9",
      "params": [{"parameter": "采样流量", "factor": "PM10", "phenomenon": "p"}]}, "param_template 未登记"),
    ({"rule": "x", "call_type": "Instrument", "param_template": INSTRUMENT_TEMPLATE}, "没有登记任何 params"),
    ({"rule": "x", "call_type": "Instrument", "params": [{"parameter": "a", "factor": "PM10", "phenomenon": "p"}]},
     "没有声明 param_template"),
    ({"rule": "x", "call_type": "Instrument", "phenomenon": "p", "param_template": INSTRUMENT_TEMPLATE,
      "params": [{"parameter": "a", "factor": "PM10", "phenomenon": "q"}]}, "不能同时登记"),
    ({"rule": "x", "call_type": "Instrument", "param_template": INSTRUMENT_TEMPLATE,
      "params": [{"parameter": "a", "factor": "尘", "phenomenon": "p"}]}, "规范 factor"),
    ({"rule": "x", "call_type": "Instrument", "param_template": INSTRUMENT_TEMPLATE,
      "params": [{"parameter": "采样流量", "factor": "PM10", "phenomenon": "p"}],
      "param_units": {"采样流量": "L/min"}}, "非空字符串列表"),
])
def test_invalid_param_mapping_entries_are_rejected(raw, fragment):
    with pytest.raises(MappingError, match=fragment):
        PhenomenonMap.from_dict({"rules": [raw]})


# ---------- 分组（只认登记字段与受控模板） ----------

def test_instrument_flow_tag_groups_by_template_parse():
    mapping = _repo_mapping()
    grouping = build_groups(_event([_tag("alarm:1", TAG_NAME, FLOW_TAG, clue_id="201")]), mapping)
    (group,) = grouping.groups
    assert group.phenomena == ("phenomenon.pm.flow_alarm",) and group.factor == "PM10"
    assert group.device_model == "TH-2000PM" and group.scope == "single_factor"
    assert group.refs == ("alarm:1",) and grouping.notes == ()


@pytest.mark.parametrize("obj, status, fragment", [
    (FLOW_TAG.replace("PM10-", "VOCs-"), "unresolved", "需要已知因子"),
    (FLOW_TAG.replace("L/min", "Pa"), "conflict", "不在允许范围"),
    ("PM10-TE-SHARP5030i-采样流量的值为315.624，与前一组【300.000】比较偏差", "info_missing", "模板不匹配"),
    (FLOW_TAG.replace("采样流量", "光强A"), "out_of_scope", "该参数未登记现象"),
])
def test_template_problems_become_explicit_notes_not_guesses(obj, status, fragment):
    mapping = _repo_mapping()
    grouping = build_groups(_event([_tag("alarm:1", TAG_NAME, obj, clue_id="201")]), mapping)
    assert grouping.groups == ()
    (note,) = grouping.notes
    assert note.rule == TAG_NAME and note.status == status and fragment in note.reason
    assert note.count == 1


def test_two_instruments_with_the_same_parameter_stay_apart():
    """多仪器同名：同因子同参数、不同型号的两台仪器各成一组，各带自己的型号与引用。"""
    mapping = _repo_mapping()
    second = FLOW_TAG.replace("TH-2000PM", "TE-SHARP5030i")
    event = _event([
        _tag("alarm:1", TAG_NAME, FLOW_TAG, clue_id="1"),
        _tag("alarm:2", TAG_NAME, second, clue_id="2"),
    ])
    event["evidence"]["alarms"].append({"id": "2", "callType": "Instrument", "ddRuleType": TAG_NAME})
    grouping = build_groups(event, mapping)
    assert [(g.phenomena[0], g.device_model, g.refs) for g in grouping.groups] == [
        ("phenomenon.pm.flow_alarm", "TE-SHARP5030i", ("alarm:2",)),
        ("phenomenon.pm.flow_alarm", "TH-2000PM", ("alarm:1",)),
    ]
    assert all(g.scope is None for g in grouping.groups)   # 不是单一仪器：不认单因子


def test_accompanying_clue_only_counts_when_windows_overlap():
    mapping = _repo_mapping()
    flow = _tag("alarm:1", TAG_NAME, FLOW_TAG, start="2026-12-28T10:00:00+08:00")
    same_time = _tag("alarm:2", "断数报警", "PM10 六项监测物全部断数", start="2026-12-28T10:00:00+08:00",
                     category="报警", source="子站报警")
    other_time = _tag("alarm:2", "断数报警", "PM10 六项监测物全部断数", start="2026-12-28T14:00:00+08:00",
                      category="报警", source="子站报警")
    overlapping = build_groups(_event([flow, same_time]), mapping)
    by_phenomenon = {g.phenomena[0]: g for g in overlapping.groups}
    assert by_phenomenon["phenomenon.pm.flow_alarm"].accompanies == ("phenomenon.data.offline",)
    separate = build_groups(_event([flow, other_time]), mapping)
    assert {g.phenomena[0]: g for g in separate.groups}["phenomenon.pm.flow_alarm"].accompanies == ()


def test_compliance_clues_are_counted_only():
    mapping = _repo_mapping()
    event = _event([
        _tag("alarm:1", TAG_NAME, FLOW_TAG),
        _tag("mt:1", "校准记录", "校准记录", category="合规", source="合规记录"),
    ])
    grouping = build_groups(event, mapping)
    assert grouping.compliance_tags == 1 and len(grouping.groups) == 1


# ---------- 评审 16.1：结构化因子 vs 模板因子、数值方向矛盾的逐线索核对 ----------

def _with_pollutant(event: dict, pollutant, alarm_id: str = "201") -> dict:
    for alarm in event["evidence"]["alarms"]:
        if alarm["id"] == alarm_id:
            alarm["pollutant"] = pollutant
    return event


@pytest.mark.parametrize("key", ["id", "alarmId", "callId"])
@pytest.mark.parametrize("pollutant", ["PM2.5", "PM10"])
def test_alarm_identifier_aliases_preserve_structured_factor(key, pollutant):
    event = _event([_tag("alarm:1", TAG_NAME, FLOW_TAG, clue_id="201")])
    alarm = {key: 201, "callType": "Instrument", "pollutant": pollutant}
    event["evidence"] = {"alarms": [alarm]}
    result = build_groups(event, _repo_mapping())
    if pollutant == "PM2.5":
        assert not result.groups
        (note,) = result.notes
        assert note.status == "conflict" and note.refs == ("alarm:1",)
    else:
        assert not result.notes
        (group,) = result.groups
        assert group.factor == "PM10"


def test_structured_factor_and_template_factor_conflict_in_both_directions():
    """结构化 pollutant 与模板因子不一致（两方向）都记冲突，不命中因子专属路径、不混入未登记缺口。"""
    mapping = _repo_mapping()
    # 模板写 PM10、结构化 pollutant=PM2.5
    event = _with_pollutant(_event([_tag("alarm:1", TAG_NAME, FLOW_TAG, clue_id="201")]), "PM2.5")
    grouping = build_groups(event, mapping)
    assert grouping.groups == ()
    (note,) = grouping.notes
    assert note.status == "conflict" and note.factor == "PM2.5" and note.count == 1
    assert "PM2.5" in note.reason and "PM10" in note.reason and "冲突" in note.reason
    assert note.refs == ("alarm:1",)          # 保留线索编号以便回查原始告警
    # 模板写 PM2.5、结构化 pollutant=PM10
    obj = FLOW_TAG.replace("PM10-", "PM2.5-")
    event = _with_pollutant(_event([_tag("alarm:1", TAG_NAME, obj, clue_id="201")]), "PM10")
    grouping = build_groups(event, mapping)
    assert grouping.groups == ()
    (note,) = grouping.notes
    assert note.status == "conflict" and "冲突" in note.reason
    # 两者一致时照常映射（结构化为准，别名先归一化）
    event = _with_pollutant(_event([_tag("alarm:1", TAG_NAME, FLOW_TAG, clue_id="201")]), "pm10")
    grouping = build_groups(event, mapping)
    assert [g.phenomena[0] for g in grouping.groups] == ["phenomenon.pm.flow_alarm"]
    # 结构化编码未知：单列信息不足，不与冲突混为一类
    event = _with_pollutant(_event([_tag("alarm:1", TAG_NAME, FLOW_TAG, clue_id="201")]), "PM25X")
    grouping = build_groups(event, mapping)
    assert grouping.groups == ()
    (note,) = grouping.notes
    assert note.status == "info_missing" and "未知" in note.reason and "PM25X" in note.reason


@pytest.mark.parametrize("obj, status, fragment", [
    ("PM10-TH-2000PM-采样流量的值为10.000L/min，超过限定值【17.201】", "conflict", "未超过"),
    ("PM10-TH-2000PM-采样流量的值为20.000L/min，低于限定值【17.201】", "conflict", "未低于"),
    ("PM10-TH-2000PM-采样流量的值为17.201L/min，超过限定值【17.201】", "info_missing", "等于限定值"),
])
def test_numeric_value_and_direction_contradictions_are_not_mapped_as_normal(obj, status, fragment):
    """数值与方向明确矛盾记冲突；显示值等于阈值无法核对比较规则与舍入精度，保留待核。"""
    mapping = _repo_mapping()
    grouping = build_groups(_event([_tag("alarm:1", TAG_NAME, obj, clue_id="201")]), mapping)
    assert grouping.groups == ()
    (note,) = grouping.notes
    assert note.status == status and fragment in note.reason


@pytest.mark.parametrize("obj", [
    FLOW_TAG,                                                               # 超过、17.973 > 17.201
    "PM10-TH-2000PM-采样流量的值为15.900l/min，低于限定值【17.201】",        # 低于、15.9 < 17.201
])
def test_normal_high_and_low_exceedance_still_map(obj):
    mapping = _repo_mapping()
    grouping = build_groups(_event([_tag("alarm:1", TAG_NAME, obj, clue_id="201")]), mapping)
    assert [g.phenomena[0] for g in grouping.groups] == ["phenomenon.pm.flow_alarm"]


def test_one_conflicting_clue_does_not_drop_the_other_valid_clues():
    """只限制有问题的那条线索：同事件内其他有效线索照常映射（多仪器混合事件）。"""
    mapping = _repo_mapping()
    second = FLOW_TAG.replace("TH-2000PM", "TE-SHARP5030i")
    event = _event([
        _tag("alarm:1", TAG_NAME, FLOW_TAG, clue_id="1"),
        _tag("alarm:2", TAG_NAME, second, clue_id="2"),
    ])
    event["evidence"]["alarms"].append({"id": "2", "callType": "Instrument", "ddRuleType": TAG_NAME,
                                       "pollutant": "PM2.5"})
    grouping = build_groups(event, mapping)
    assert [(g.phenomena[0], g.device_model, g.refs) for g in grouping.groups] == [
        ("phenomenon.pm.flow_alarm", "TH-2000PM", ("alarm:1",))]
    (note,) = grouping.notes
    assert note.status == "conflict" and note.count == 1


def test_legacy_event_without_structured_pollutant_still_maps_by_template():
    """无结构化字段的历史样例：缺少优先来源时才用登记模板解析出的因子。"""
    mapping = _repo_mapping()
    event = {"event_id": "alarm:legacy", "site_id": "3001A",
             "clue_tags": [_tag("alarm:1", TAG_NAME, FLOW_TAG)],
             "evidence": {"alarms": [{"id": "201", "callType": "Instrument"}]}}
    grouping = build_groups(event, mapping)
    assert [g.phenomena[0] for g in grouping.groups] == ["phenomenon.pm.flow_alarm"]
    assert grouping.groups[0].factor == "PM10" and grouping.notes == ()
