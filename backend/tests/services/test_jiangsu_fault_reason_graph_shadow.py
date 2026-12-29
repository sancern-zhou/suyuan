"""诊断图谱阶段 B：平台枚举映射、线索分组、影子预检索与记录。

合成样例只用于验证机制，不代表已发布知识。
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.services.jiangsu_fault_reason_graph import build_groups, graph_to_dict
from app.services.jiangsu_fault_reason_graph.mapping import (
    CANONICAL_FACTORS,
    INSTRUMENT_TEMPLATE,
    MappingError,
    PhenomenonMap,
    normalize_factor,
)
from app.services.jiangsu_fault_reason_graph import shadow as sh
from tests.services.fault_reason_asset import (
    MAPPING,
    PUB,
    REF,
    SYN,
    asset_graph,
    edge,
    node,
    publish_v2,
    write_asset,
)


def _tag(rule: str, tag_id: str, *, start: str, end: str | None = None, clue_id: str | None = None,
         source: str = "子站报警", category: str = "报警", obj: str = "", **extra) -> dict:
    return {"tag_id": tag_id, "tag_source": source, "tag_category": category, "tag_name": rule,
            "tag_object": obj, "tag_start_time": start, "tag_end_time": end or start,
            "clue_id": clue_id or tag_id, **extra}


def _event(tags: list[dict], alarms: list[dict] | None = None) -> dict:
    return {"event_id": "alarm:e1", "site_id": "0001A", "clue_tags": tags,
            "evidence": {"alarms": alarms or []}}


T0 = "2026-12-27T10:00:00"


# ---------- 映射 ----------

@pytest.mark.parametrize("raw, expected", [
    ("PM10", "PM10"), ("pm2_5", "PM2.5"), ("PM25", "PM2.5"), (" NO2 ", "NO2"), ("NOx", "NOX"),
    ("颗粒物", None), ("SO2监测设备", None), ("", None), (None, None),
])
def test_normalize_factor_accepts_only_the_closed_set(raw, expected):
    assert normalize_factor(raw) == expected


def test_resolve_is_rule_by_factor_with_explicit_unknowns():
    mapping = PhenomenonMap.from_dict(MAPPING)
    assert mapping.resolve("监测数据实时报警", call_type="RealTimeAlarm", factor="PM2.5").to_dict() == {
        "status": "mapped", "phenomenon": "phenomenon.pm.high", "reason": ""}
    # 因子未知：现象未定，不能退回成任何现象
    unresolved = mapping.resolve("监测数据实时报警", call_type="RealTimeAlarm")
    assert unresolved.status == "unresolved" and unresolved.phenomenon is None and unresolved.reason == "需要已知因子"
    # 因子已知但不是颗粒物：没有为它登记现象
    assert mapping.resolve("监测数据实时报警", call_type="RealTimeAlarm", factor="SO2").status == "out_of_scope"
    assert mapping.resolve("断数报警", call_type="BreakNumber").status == "mapped"
    assert mapping.resolve("偏差报警").status == "excluded"
    assert mapping.resolve("仪器状态超上下限报警", call_type="Instrument").status == "unmapped"


def test_call_type_entry_wins_over_generic_entry():
    mapping = PhenomenonMap.from_dict({"rules": [
        {"rule": "x", "phenomenon": "phenomenon.generic"},
        {"rule": "x", "call_type": "Special", "phenomenon": "phenomenon.special"},
    ]})
    assert mapping.resolve("x", call_type="Special").phenomenon == "phenomenon.special"
    assert mapping.resolve("x", call_type="Other").phenomenon == "phenomenon.generic"
    assert mapping.resolve("x").phenomenon == "phenomenon.generic"
    # 只有一个条目且声明了调用类型：调用类型未知时仍按该条目处理（规则名已唯一确定它）
    typed = PhenomenonMap.from_dict({"rules": [{"rule": "y", "call_type": "T", "phenomenon": "phenomenon.y"}]})
    assert typed.resolve("y").phenomenon == "phenomenon.y"
    # 多个细分条目而调用类型未知：无法判定，不猜
    ambiguous = PhenomenonMap.from_dict({"rules": [
        {"rule": "z", "call_type": "A", "phenomenon": "phenomenon.a"},
        {"rule": "z", "call_type": "B", "phenomenon": "phenomenon.b"},
    ]})
    resolution = ambiguous.resolve("z")
    assert resolution.status == "unmapped" and "调用类型未知" in resolution.reason


@pytest.mark.parametrize("rules, fragment", [
    ([{"rule": "x", "phenomenon": "p"}, {"rule": "x", "phenomenon": "q"}], "规则重复"),
    ([{"rule": "", "phenomenon": "p"}], "不能为空"),
    ([{"rule": "x", "phenomenon": "  "}], "显式写 null"),
    ([{"rule": "x", "factors": ["尘"]}], "未知因子代码"),
    ([{"rule": "x", "factors": ["PM10"]}], "却没有现象"),
])
def test_invalid_mapping_tables_are_rejected(rules, fragment):
    with pytest.raises(MappingError, match=fragment):
        PhenomenonMap.from_dict({"rules": rules})


def test_mapping_digest_tracks_content_and_ignores_rule_order():
    forward = PhenomenonMap.from_dict(MAPPING)
    backward = PhenomenonMap.from_dict({**MAPPING, "rules": list(reversed(MAPPING["rules"]))})
    assert forward.digest == backward.digest
    changed = PhenomenonMap.from_dict({**MAPPING, "rules": [*MAPPING["rules"], {"rule": "y", "phenomenon": "p"}]})
    assert changed.digest != forward.digest


def test_repo_mapping_is_a_draft_that_parses_and_targets_the_synthetic_asset():
    path = Path(__file__).resolve().parents[3] / "projects" / "jiangsu-ops" / "fault_reason_graph" / sh.MAPPING_FILE
    mapping = PhenomenonMap.from_dict(json.loads(path.read_text(encoding="utf-8")))
    assert mapping.status == "draft"
    assert mapping.resolve("监测数据实时报警", factor="PM10").phenomenon == "phenomenon.pm.high"
    assert mapping.resolve("质控不合格", call_type="QcFailure", factor="O3").status == "excluded"
    assert mapping.unmapped_rules({"仪器状态超上下限报警": 1500, "断数报警": 60, "新规则": 3}) == [("新规则", 3)]
    # 仪器参数规则按受控模板（参数 × 因子）映射：首批只登记 PM10 的采样流量越限（评审 14.2）
    assert mapping.template_for("仪器状态超上下限报警", call_type="Instrument") == INSTRUMENT_TEMPLATE
    assert mapping.resolve("仪器状态超上下限报警", call_type="Instrument", factor="PM10",
                           parameter="采样流量").phenomenon == "phenomenon.pm.flow_alarm"


def test_check_against_names_phenomena_missing_from_the_asset(tmp_path):
    from app.services.jiangsu_fault_reason_graph import build_index

    mapping = PhenomenonMap.from_dict({**MAPPING, "rules": [*MAPPING["rules"], {"rule": "z", "phenomenon": "phenomenon.ghost"}]})
    index = build_index(asset_graph())
    assert mapping.check_against(index) == ["映射的现象 phenomenon.ghost 不在知识资产 t-1 中"]


# ---------- 分组 ----------

def test_grouping_uses_registered_fields_and_marks_unknowns():
    mapping = PhenomenonMap.from_dict(MAPPING)
    event = _event([
        _tag("监测数据实时报警", "alarm:1:alarm", start=T0, end="2026-12-27T12:00:00"),
        _tag("负值或无效值", "alarm:neg:alarm", start=T0, obj="NO2", clue_id="neg"),
        _tag("进站记录", "compliance:门禁:进站记录:张三", start=T0, source="合规记录", category="合规"),
    ], alarms=[{"id": "neg", "callType": "InvalidValue", "pollutant": "NO2"}])
    grouping = build_groups(event, mapping)
    # 实时报警没有结构化因子 → 现象未定；负值规则未登记。两组都不进检索。
    assert grouping.groups == ()
    assert [(n.rule, n.status, n.factor, n.count) for n in grouping.notes] == [
        ("监测数据实时报警", "unresolved", None, 1), ("负值或无效值", "unmapped", "NO2", 1)]
    assert (grouping.clue_tags, grouping.compliance_tags) == (2, 1)
    # 合规线索的引用号里有人名，不能出现在任何输出里
    assert "张三" not in json.dumps(grouping.to_dict(), ensure_ascii=False)


def test_grouping_maps_when_the_platform_supplies_a_structured_factor():
    mapping = PhenomenonMap.from_dict(MAPPING)
    event = _event(
        [_tag("监测数据实时报警", f"alarm:{i}:alarm", start=T0, end="2026-12-27T11:00:00", clue_id=str(i)) for i in (1, 2)],
        alarms=[{"id": "1", "callType": "RealTimeAlarm", "pollutant": "PM2.5"},
                {"id": "2", "callType": "RealTimeAlarm", "pollutant": "PM2_5"}])
    (group,) = build_groups(event, mapping).groups
    assert group.phenomena == ("phenomenon.pm.high",) and group.factor == "PM2.5"
    assert group.refs == ("alarm:1:alarm", "alarm:2:alarm")
    assert group.scope == "single_factor" and group.device_model is None


def test_different_factors_of_one_rule_stay_in_separate_groups():
    mapping = PhenomenonMap.from_dict(MAPPING)
    event = _event(
        [_tag("监测数据实时报警", "alarm:1:alarm", start=T0, clue_id="1"),
         _tag("监测数据实时报警", "alarm:2:alarm", start=T0, clue_id="2")],
        alarms=[{"id": "1", "callType": "RealTimeAlarm", "pollutant": "PM10"},
                {"id": "2", "callType": "RealTimeAlarm", "pollutant": "PM2.5"}])
    grouping = build_groups(event, mapping)
    assert sorted(group.factor for group in grouping.groups) == ["PM10", "PM2.5"]
    # 两个因子并存：不能认定单因子
    assert all(group.scope is None for group in grouping.groups)
    assert all(group.accompanies == () for group in grouping.groups)  # 同一现象不算伴随现象


def test_tag_object_first_token_is_a_factor_only_inside_the_closed_set():
    mapping = PhenomenonMap.from_dict(MAPPING)
    event = _event([
        _tag("负值或无效值", "alarm:a:alarm", start=T0, obj="CO", clue_id="a"),
        _tag("负值或无效值", "alarm:b:alarm", start=T0, obj="O3 量程核查", clue_id="b"),
        _tag("负值或无效值", "alarm:c:alarm", start=T0, obj="某站房设备", clue_id="c"),
    ])
    notes = {(n.factor, n.count) for n in build_groups(event, mapping).notes}
    assert notes == {("CO", 1), ("O3", 1), (None, 1)}


def test_accompanying_phenomenon_requires_time_overlap():
    mapping = PhenomenonMap.from_dict(MAPPING)
    later = (datetime.fromisoformat(T0) + timedelta(hours=5)).isoformat()

    def event(end):
        return _event([
            _tag("监测数据实时报警", "alarm:1:alarm", start=T0, end=end, clue_id="1"),
            _tag("断数报警", "alarm:2:alarm", start=later, end=later, clue_id="2"),
        ], alarms=[{"id": "1", "callType": "RealTimeAlarm", "pollutant": "PM10"},
                   {"id": "2", "callType": "BreakNumber"}])

    overlapping = build_groups(event(later), mapping).groups
    assert [group.accompanies for group in overlapping] == [
        ("phenomenon.pm.high",), ("phenomenon.data.offline",)]  # 组按现象 ID 排序：offline 在前
    apart = build_groups(event(T0), mapping).groups
    assert all(group.accompanies == () for group in apart)
    # 缺时间信息时不认定伴随
    unknown = _event([_tag("监测数据实时报警", "alarm:1:alarm", start="", clue_id="1"),
                      _tag("断数报警", "alarm:2:alarm", start="", clue_id="2")],
                     alarms=[{"id": "1", "callType": "RealTimeAlarm", "pollutant": "PM10"}])
    assert all(group.accompanies == () for group in build_groups(unknown, mapping).groups)


def test_grouping_is_independent_of_tag_order_and_text_hints_never_match():
    mapping = PhenomenonMap.from_dict(MAPPING)
    tags = [
        _tag("监测数据实时报警", "alarm:1:alarm", start=T0, clue_id="1"),
        _tag("断数报警", "alarm:2:alarm", start=T0, clue_id="2"),
    ]
    alarms = [{"id": "1", "callType": "RealTimeAlarm"}, {"id": "2", "callType": "BreakNumber"}]
    plain = build_groups(_event(tags, alarms), mapping)
    assert build_groups(_event(list(reversed(tags)), list(reversed(alarms))), mapping).to_dict() == plain.to_dict()
    # 正文提示只进未定线索的备注：实时报警仍然不进检索组
    hinted = build_groups(_event(tags, alarms), mapping, factor_hint=lambda tag: ["PM10"] if tag["clue_id"] == "1" else [])
    assert [group.phenomena for group in hinted.groups] == [("phenomenon.data.offline",)]
    note = next(n for n in hinted.notes if n.rule == "监测数据实时报警")
    assert note.status == "unresolved" and note.hint_patterns == {"PM10": 1}


# ---------- 资产加载 ----------

def test_load_asset_refuses_unreleased_by_default_and_stamps_when_allowed(tmp_path):
    write_asset(tmp_path)
    with pytest.raises(sh.ShadowAssetError, match="未发布"):
        sh.load_asset("kg.json", allow_unreleased=False, project_root=tmp_path)
    loaded = sh.load_asset("kg.json", allow_unreleased=True, project_root=tmp_path)
    assert loaded.released is False and loaded.release_notes
    assert loaded.index.version == "t-1" and loaded.mapping.digest == PhenomenonMap.from_dict(MAPPING).digest


def test_load_asset_accepts_a_released_asset_and_reports_mapping_gaps(tmp_path):
    write_asset(tmp_path, released=True,
                 mapping={**MAPPING, "rules": [*MAPPING["rules"], {"rule": "z", "phenomenon": "phenomenon.ghost"}]})
    loaded = sh.load_asset("kg.json", allow_unreleased=False, project_root=tmp_path)
    assert loaded.released is True and loaded.release_notes == ()
    assert list(loaded.mapping_issues) == ["映射的现象 phenomenon.ghost 不在知识资产 t-1 中"]


@pytest.mark.parametrize("ref", ["../x.json", "C:/x.json", "/etc/x.json", "kg.txt", "..\\kg.json"])
def test_asset_reference_cannot_escape_the_project_graph_directory(tmp_path, ref):
    write_asset(tmp_path)
    with pytest.raises(sh.ShadowAssetError):
        sh.load_asset(ref, allow_unreleased=False, project_root=tmp_path)
    assert sh.ShadowSettings(enabled=True, asset=ref, allow_unreleased=False).errors()


def test_load_asset_reports_missing_or_corrupt_files(tmp_path):
    with pytest.raises(sh.ShadowAssetError, match="不存在"):
        sh.load_asset("kg.json", allow_unreleased=False, project_root=tmp_path)
    folder = write_asset(tmp_path)
    (folder / "kg.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(sh.ShadowAssetError, match="无法解析"):
        sh.load_asset("kg.json", allow_unreleased=False, project_root=tmp_path)


def test_asset_cache_reuses_the_index_until_the_file_changes(tmp_path):
    write_asset(tmp_path)
    first = sh.load_asset("kg.json", allow_unreleased=True, project_root=tmp_path)
    again = sh.load_asset("kg.json", allow_unreleased=True, project_root=tmp_path)
    assert first is again
    renamed = ("仪器或传输异常（改名）",)
    nodes = tuple(
        replace(node, name=renamed[0]) if node.id == "cause.instrument" else node for node in asset_graph().nodes)
    changed = graph_to_dict(replace(asset_graph(), nodes=nodes))
    path = tmp_path / "projects" / "jiangsu-ops" / "fault_reason_graph" / "kg.json"
    path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
    stamp = path.stat().st_mtime_ns + 1_000_000
    import os
    os.utime(path, ns=(stamp, stamp))
    reloaded = sh.load_asset("kg.json", allow_unreleased=True, project_root=tmp_path)
    assert reloaded is not first and reloaded.index.name_of("cause.instrument") == renamed[0]


def test_settings_validation():
    with pytest.raises(ValueError, match="must be boolean"):
        sh.validate_settings({"fault_reason_graph_shadow_enabled": "yes"})
    with pytest.raises(ValueError, match="file name"):
        sh.validate_settings({"fault_reason_graph_asset": 3})
    with pytest.raises(ValueError, match="相对文件名"):
        sh.validate_settings({"fault_reason_graph_asset": "../kg.json"})
    with pytest.raises(ValueError, match="需要先配置"):
        sh.validate_settings({"fault_reason_graph_shadow_allow_unreleased": True})
    sh.validate_settings({"fault_reason_graph_shadow_enabled": True, "fault_reason_graph_asset": "kg.json",
                          "fault_reason_graph_shadow_allow_unreleased": True})
    # 发布隔离（评审 10.1 P0）：允许未发布资产只用于隔离影子，不得与任何正式交付开关同时开启
    for combo in ({"fault_reason_graph_direct_inject_enabled": True},
                  {"fault_reason_graph_detail_file_enabled": True},
                  {"fault_reason_graph_query_tool_enabled": True}):
        with pytest.raises(ValueError, match="只允许隔离影子"):
            sh.validate_settings({"fault_reason_graph_shadow_enabled": True, "fault_reason_graph_asset": "kg.json",
                                  "fault_reason_graph_shadow_allow_unreleased": True, **combo})
    # 未发布影子 + 正式交付同时开启，即使未开主开关也拒绝
    with pytest.raises(ValueError):
        sh.validate_settings({"fault_reason_graph_asset": "kg.json",
                              "fault_reason_graph_shadow_allow_unreleased": True,
                              "fault_reason_graph_direct_inject_enabled": True})


# ---------- 影子预检索 ----------

def _card(**kw) -> dict:
    return {"task_id": "task:1", "dispatch_token": "tok-1", "dispatched_at": "2026-12-28T00:30:00+08:00",
            "automatic_attempts": 1, **kw}


def test_shadow_guidance_records_what_would_be_sent_without_sending_it(tmp_path):
    write_asset(tmp_path, released=True)
    asset = sh.load_asset("kg.json", allow_unreleased=False, project_root=tmp_path)
    event = _event([_tag("监测数据实时报警", "alarm:1:alarm", start=T0, clue_id="1")],
                   alarms=[{"id": "1", "callType": "RealTimeAlarm", "pollutant": "PM10"}])
    record = sh.shadow_guidance(event, {"sources": {}}, card=_card(), asset=asset)
    assert record["mode"] == "shadow" and record["error"] is None
    assert record["retrieval"]["status"] == "success" and record["retrieval"]["path_count"] == 2
    assert sorted(path["cause_id"] for path in record["retrieval"]["paths"]) == ["cause.env_change", "cause.instrument"]
    assert record["retrieval"]["paths"][0]["group_refs"] == ["alarm:1:alarm"]
    assert record["retrieval"]["hit_edge_ids"] == sorted(record["retrieval"]["hit_edge_ids"])
    assert record["asset"]["released"] is True and record["asset"]["content_digest"] == asset.index.content_digest
    assert record["budget"]["class"] == "single" and record["budget"]["summary_chars"] == len(record["summary"])
    assert record["budget"]["over_budget"] is False and record["budget"]["truncated"] is False
    assert set(record["timing"]) == {"grouping_ms", "retrieval_ms", "total_ms"} and record["timing"]["total_ms"] >= 0
    block = sh.to_snapshot_block(record)
    assert "recorded_at" not in block and "site_id" not in json.dumps(block, ensure_ascii=False)


def test_shadow_guidance_budget_class_follows_the_number_of_phenomena(tmp_path):
    write_asset(tmp_path)
    asset = sh.load_asset("kg.json", allow_unreleased=True, project_root=tmp_path)
    two = _event([
        _tag("监测数据实时报警", "alarm:1:alarm", start=T0, clue_id="1"),
        _tag("断数报警", "alarm:2:alarm", start=T0, clue_id="2"),
    ], alarms=[{"id": "1", "callType": "RealTimeAlarm", "pollutant": "PM10"}, {"id": "2", "callType": "BreakNumber"}])
    record = sh.shadow_guidance(two, None, card=_card(), asset=asset)
    assert record["budget"]["class"] == "compound" and record["budget"]["limit"] == sh.BUDGET["compound"]
    # 断数已登记但没有已发布路径：只报缺口，不编造候选
    assert record["retrieval"]["status"] == "partial" and record["retrieval"]["path_count"] == 2
    assert record["retrieval"]["gaps"] == ["无已发布的适用路径"]
    # 评审 10.1 P0 部分命中：partial 也必须有区块与明细——有可用路径就保留鉴别方法，缺口随块标明
    assert record["block"] and record["block"]["text"].startswith("诊断指引｜待核假设")
    assert "待定解释：无已发布的适用路径" in record["block"]["text"]
    assert sorted(record["block"]["included_causes"]) == ["cause.env_change", "cause.instrument"]
    assert sorted(item["cause_id"] for item in record["detail"]["paths"]) == ["cause.env_change", "cause.instrument"]
    assert record["detail"]["gaps"] == ["无已发布的适用路径"]


def test_unmapped_event_is_an_explicit_empty_not_an_error(tmp_path):
    write_asset(tmp_path)
    asset = sh.load_asset("kg.json", allow_unreleased=True, project_root=tmp_path)
    event = _event([_tag("仪器状态超上下限报警", "alarm:9:alarm", start=T0, clue_id="9")],
                   alarms=[{"id": "9", "callType": "Instrument"}])
    record = sh.shadow_guidance(event, None, card=_card(), asset=asset)
    assert record["retrieval"]["status"] == "empty" and record["retrieval"]["paths"] == []
    assert record["grouping"]["notes"] == [
        {"rule": "仪器状态超上下限报警", "status": "unmapped", "count": 1, "factor": None,
         "reason": "规则未登记", "hint_patterns": {}, "refs": ["alarm:9:alarm"]}]
    assert "不表示已排除任何故障" in record["summary"]


@pytest.mark.asyncio
async def test_run_shadow_does_nothing_when_the_switch_is_off(tmp_path, monkeypatch):
    event = _event([_tag("断数报警", "alarm:2:alarm", start=T0, clue_id="2")])

    def boom(*args, **kwargs):
        raise AssertionError("开关关闭时不应执行影子")

    monkeypatch.setattr(sh, "run_shadow_sync", boom)
    assert await sh.run_shadow({}, event, _card(), None, root=tmp_path) is None
    assert await sh.run_shadow({"fault_reason_graph_shadow_enabled": False}, event, _card(), None, root=tmp_path) is None
    assert await sh.run_shadow({"fault_reason_graph_shadow_enabled": "true"}, event, _card(), None, root=tmp_path) is None
    assert not (tmp_path / sh.SHADOW_DIRNAME).exists()


@pytest.mark.asyncio
async def test_run_shadow_records_failures_instead_of_raising(tmp_path, monkeypatch):
    event = _event([_tag("断数报警", "alarm:2:alarm", start=T0, clue_id="2")])
    card = _card()

    # 开启但未配置资产：一条 failed 记录，原因写全，派发方据此知道配错了
    settings = {"fault_reason_graph_shadow_enabled": True}
    record = await sh.run_shadow(settings, event, card, None, root=tmp_path, project_root=tmp_path)
    assert record["retrieval"]["status"] == "failed" and "未配置" in record["error"]["message"]
    assert len(sh.read_records(tmp_path)) == 1

    write_asset(tmp_path)
    settings = {"fault_reason_graph_shadow_enabled": True, "fault_reason_graph_asset": "kg.json",
                "fault_reason_graph_shadow_allow_unreleased": True}
    # 同一事件的新一轮派发：令牌不同，记录各写各的文件
    record = await sh.run_shadow(settings, event, _card(dispatch_token="tok-2"), None,
                                 root=tmp_path, project_root=tmp_path)
    assert record["retrieval"]["status"] == "empty" and record["asset"]["released"] is False
    files = list((tmp_path / sh.SHADOW_DIRNAME).glob("*/*.json"))
    assert len(files) == 2
    stored = sh.read_records(tmp_path, since="2026-12-28T00:00:00")
    assert [item["dispatch_token"] for item in stored] == ["tok-1", "tok-2"]
    assert [item["retrieval"]["status"] for item in stored] == ["failed", "empty"]

    # 写盘失败也不能把异常抛给派发方
    monkeypatch.setattr(sh, "write_record", lambda root, record: (_ for _ in ()).throw(OSError("disk full")))
    record = await sh.run_shadow(settings, event, _card(dispatch_token="tok-3"), None,
                                 root=tmp_path, project_root=tmp_path)
    assert record["write_error"].startswith("OSError") and record["retrieval"]["status"] == "empty"


def test_read_records_honours_the_time_window(tmp_path):
    for index, stamp in enumerate(("2026-12-27T23:50:00+08:00", "2026-12-28T00:10:00+08:00", "2026-12-28T01:00:00+08:00")):
        sh.write_record(tmp_path, {"event_id": f"e{index}", "dispatch_token": f"t{index}",
                                   "dispatched_at": stamp, "recorded_at": stamp})
    assert [r["event_id"] for r in sh.read_records(tmp_path)] == ["e0", "e1", "e2"]
    assert [r["event_id"] for r in sh.read_records(
        tmp_path, since="2026-12-28T00:00:00+08:00", until="2026-12-28T00:30:00+08:00")] == ["e1"]


def test_summarize_reports_counts_only():
    base = {"dispatched_at": "2026-12-28T00:00:00+08:00", "continuity_mode": None, "error": None,
            "asset": {"version": "v", "released": False}, "budget": {"class": "single", "summary_chars": 120,
                                                                        "over_budget": False, "block_over_800": False,
                                                                        "truncated": False},
            "timing": {"total_ms": 2.0, "grouping_ms": 0.5, "retrieval_ms": 1.0}}
    records = [
        {**base, "grouping": {"group_count": 1, "groups": [{"phenomena": ["phenomenon.pm.high"], "factor": None}],
                              "notes": [{"rule": "监测数据实时报警", "status": "unresolved", "count": 2, "factor": None,
                                         "hint_patterns": {"PM10": 1, "PM10+SO2": 1}}]},
         "retrieval": {"status": "success", "path_count": 1, "paths": [
             {"phenomenon_id": "phenomenon.pm.high", "subject": {"factor": None}, "cause_id": "cause.instrument"}],
             "gaps": ["采样异常 需要已知因子"], "omitted": []}},
        {**base, "budget": None, "timing": None, "grouping": None, "error": {"message": "知识资产不存在"},
         "retrieval": {"status": "failed", "path_count": 0, "paths": [], "gaps": [], "omitted": []}},
    ]
    report = sh.summarize(records)
    assert report["records"] == 2 and report["status"] == {"success": 1, "failed": 1}
    assert report["coverage"] == {"with_mapped_group": 1, "with_mapped_group_ratio": 0.5,
                                  "with_path": 1, "with_path_ratio": 0.5}
    assert report["notes"]["tags_by_status"] == {"unresolved": 2}
    assert report["notes"]["unresolved_hint_availability"] == {"with_hint": 2}
    assert report["notes"]["unresolved_hint_patterns"] == [
        {"factors": "PM10", "tags": 1}, {"factors": "PM10+SO2", "tags": 1}]
    assert report["hits"] == [{"phenomenon": "phenomenon.pm.high", "factor": "未知",
                               "cause": "cause.instrument", "dispatches": 1}]
    assert report["length"]["p50"] == 120 and report["timing_ms"]["total_ms"] == {"p50": 2.0, "p95": 2.0, "max": 2.0}
    assert report["errors"] == {"知识资产不存在": 1}
    assert sh.summarize([])["records"] == 0


# ---------- 重放与报告脚本（不连库） ----------

SCRIPTS = Path(__file__).resolve().parents[3] / "projects" / "jiangsu-ops" / "fault_reason_graph" / "shadow"


def test_report_script_summarises_any_records_directory(tmp_path):
    import subprocess
    import sys

    sh.write_record(tmp_path, {"event_id": "e1", "dispatch_token": "t1", "dispatched_at": "2026-12-28T00:00:00+08:00",
                               "recorded_at": "2026-12-28T00:00:00+08:00", "error": {"message": "x"},
                               "retrieval": {"status": "failed", "path_count": 0, "paths": [], "gaps": [], "omitted": []}})
    completed = subprocess.run([sys.executable, str(SCRIPTS / "shadow_report.py"), "--dir", str(tmp_path),
                                "--since", "2026-12-27T00:00:00"], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert completed.returncode == 0, completed.stderr[-600:]
    report = json.loads(completed.stdout)
    assert report["records"] == 1 and report["status"] == {"failed": 1} and report["errors"] == {"x": 1}
    empty = subprocess.run([sys.executable, str(SCRIPTS / "shadow_report.py"), "--dir", str(tmp_path / "nowhere")],
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert empty.returncode == 0 and json.loads(empty.stdout)["records"] == 0


def test_replay_script_refuses_a_non_empty_output_directory_before_touching_the_database(tmp_path):
    import subprocess
    import sys

    (tmp_path / "taken.json").write_text("{}", encoding="utf-8")
    completed = subprocess.run(
        [sys.executable, str(SCRIPTS / "shadow_replay.py"), "--since", "2026-11-01", "--until", "2026-12-28",
         "--out", str(tmp_path), "--env-file", str(tmp_path / "missing.env")],
        capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert completed.returncode == 2 and "须为空" in completed.stderr


# ---------- 评审 10.1 整改：冻结与重试、渲染失败、空/失败不出区块 ----------

def _pm10_event() -> dict:
    return _event([_tag("监测数据实时报警", "alarm:1:alarm", start=T0, clue_id="1")],
                  alarms=[{"id": "1", "callType": "RealTimeAlarm", "pollutant": "PM10"}])


def test_empty_and_failed_records_have_no_block_or_detail(tmp_path):
    write_asset(tmp_path)
    asset = sh.load_asset("kg.json", allow_unreleased=True, project_root=tmp_path)
    empty = sh.shadow_guidance(_event([_tag("断数报警", "alarm:2:alarm", start=T0, clue_id="2")]), None,
                               card=_card(), asset=asset)
    assert empty["retrieval"]["status"] == "empty" and "block" not in empty and "detail" not in empty
    failed = sh.failed_record(_event([]), card=_card(), settings=sh.ShadowSettings(False, "", False), problems=["x"])
    assert "block" not in failed and "detail" not in failed


def test_render_failure_is_recorded_without_block_and_does_not_break_the_record(tmp_path, monkeypatch):
    from app.services.jiangsu_fault_reason_graph import render as render_module

    write_asset(tmp_path, released=True)
    asset = sh.load_asset("kg.json", allow_unreleased=False, project_root=tmp_path)
    monkeypatch.setattr(render_module, "render_block",
                        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("render boom")))
    record = sh.shadow_guidance(_pm10_event(), None, card=_card(), asset=asset)
    assert record["error"] is None and record["retrieval"]["status"] == "success"
    assert record["block"] is None and record["render_error"].startswith("RuntimeError")
    assert "detail" not in record


def _settings() -> dict:
    return {"fault_reason_graph_shadow_enabled": True, "fault_reason_graph_asset": "kg.json"}


def _first_round(tmp_path) -> dict:
    """首试：真实加载已发布的临时资产并算出记录（含区块与明细）。"""
    write_asset(tmp_path, released=True)
    first = sh.run_shadow_sync(sh.ShadowSettings.from_config(_settings()), _pm10_event(),
                               _card(dispatch_token="tok-1"), None, tmp_path, None, tmp_path)
    assert first["error"] is None and first["retrieval"]["status"] == "success" and first.get("record_ref")
    return first


def _freeze_for(first: dict, *, task_id: str = "task:1") -> dict:
    """卡上的冻结登记（与派发链写入 ``card['guidance_freeze']`` 的形状一致）。"""
    return {"task_id": task_id, "record_ref": first["record_ref"],
            "asset": {"ref": "kg.json", "version": first["asset"]["version"],
                      "content_digest": first["asset"]["content_digest"], "released": True}}


def _forbid_retrieval(monkeypatch) -> list:
    """已有冻结的卡不得重新检索：一旦调用即记录（评审 12.1 要求断言检索调用次数为零）。"""
    calls = []

    def counting(*args, **kwargs):
        calls.append(args)
        raise AssertionError("已有冻结的卡不得重新检索")

    monkeypatch.setattr(sh, "shadow_guidance", counting)
    return calls


def test_same_card_retry_reuses_the_frozen_record_and_stops_when_the_asset_changes(tmp_path):
    """评审 10.1 P1 冻结与重试：同轮重试复用获准的 V1；资产变版则停止引用并记录，禁止静默换版。"""
    first = _first_round(tmp_path)
    settings = sh.ShadowSettings.from_config(_settings())
    freeze = _freeze_for(first)
    retry = sh.run_shadow_sync(settings, _pm10_event(),
                               _card(dispatch_token="tok-2", automatic_attempts=2, guidance_freeze=freeze),
                               None, tmp_path, None, tmp_path)
    assert retry.get("frozen_reuse") is True
    assert retry["block"] == first["block"] and retry["detail"] == first["detail"]
    assert retry["dispatch_token"] == "tok-1"          # 记录内容保持首试冻结版本
    assert len(list((tmp_path / sh.SHADOW_DIRNAME).glob("*/*.json"))) == 1   # 复用不写新文件

    # 资产换版（内容摘要变化）：同卡重试停止引用，不静默换到新版本
    publish_v2(tmp_path)
    stopped = sh.run_shadow_sync(settings, _pm10_event(),
                                 _card(dispatch_token="tok-3", automatic_attempts=3, guidance_freeze=freeze),
                                 None, tmp_path, None, tmp_path)
    assert stopped["retrieval"]["status"] == "failed" and stopped["error"] is not None
    assert "停止引用" in stopped["error"]["message"] and "block" not in stopped


# ---------- 评审 12.1 整改：已冻结的记录不可用时停止引用 ----------

def _damage_freeze(damage: str, freeze: dict, frozen_path) -> None:
    if damage == "blank_ref":
        freeze["record_ref"] = ""
    elif damage == "missing_file":
        frozen_path.unlink()
    elif damage == "unreadable":
        frozen_path.unlink()        # 换成目录：读取报 OSError（Windows PermissionError / Linux IsADirectoryError）
        frozen_path.mkdir()
    elif damage == "corrupt":
        frozen_path.write_text("{not json", encoding="utf-8")
    elif damage == "other_event":
        data = json.loads(frozen_path.read_text(encoding="utf-8"))
        data["event_id"] = "alarm:other"
        frozen_path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    elif damage == "other_task":
        freeze["task_id"] = "task:OTHER"
    elif damage == "digest_mismatch":
        freeze["asset"]["content_digest"] = "0" * 64


@pytest.mark.parametrize("damage, fragment", [
    ("blank_ref", "引用缺失"), ("missing_file", "不可读"), ("unreadable", "不可读"),
    ("corrupt", "损坏"), ("other_event", "事件不符"), ("other_task", "任务不符"),
    ("digest_mismatch", "摘要不符"),
])
def test_unusable_frozen_record_stops_reference_instead_of_retrieving_again(tmp_path, monkeypatch, damage, fragment):
    """评审 12.1 反例：冻结后换成已发布 V2、再弄坏冻结引用——同卡重试必须 failed，不得重新检索成交付 V2。"""
    from app.utils.path_config import resolve_agent_path

    first = _first_round(tmp_path)
    freeze = _freeze_for(first)
    calls = _forbid_retrieval(monkeypatch)
    frozen_path = resolve_agent_path(first["record_ref"])
    v2 = publish_v2(tmp_path)                      # 若实现把"冻结不可用"当成"没冻结"，这里就会静默交付 V2
    assert v2 != first["asset"]["content_digest"]
    _damage_freeze(damage, freeze, frozen_path)
    registered = json.dumps(freeze, sort_keys=True)
    card = _card(dispatch_token="tok-2", automatic_attempts=2, guidance_freeze=freeze)
    shadow_files = sorted((tmp_path / sh.SHADOW_DIRNAME).glob("*/*.json"))
    retry = sh.run_shadow_sync(sh.ShadowSettings.from_config(_settings()), _pm10_event(), card,
                               None, tmp_path, None, tmp_path)
    assert calls == []                              # 检索调用次数为零
    assert retry["retrieval"]["status"] == "failed" and retry["error"] is not None
    assert fragment in retry["error"]["message"] and retry["summary"] == ""
    assert retry["error"]["code"] == "frozen_record_unavailable"
    assert "block" not in retry and retry.get("frozen_reuse") is not True
    assert retry["asset"].get("content_digest") != v2   # 没有换成 V2
    assert json.dumps(card["guidance_freeze"], sort_keys=True) == registered   # 原冻结原样保留
    assert sorted((tmp_path / sh.SHADOW_DIRNAME).glob("*/*.json")) == shadow_files   # 不写新影子文件


def test_frozen_record_that_becomes_usable_again_is_reused_as_the_original_version(tmp_path):
    """正例一：冻结文件短暂不可用后恢复（字节不变），同卡同版本重试仍复用原记录。"""
    from app.utils.path_config import resolve_agent_path

    first = _first_round(tmp_path)
    freeze = _freeze_for(first)
    settings = sh.ShadowSettings.from_config(_settings())
    frozen_path = resolve_agent_path(first["record_ref"])
    original = frozen_path.read_bytes()
    frozen_path.unlink()
    missing = sh.run_shadow_sync(settings, _pm10_event(),
                                 _card(dispatch_token="tok-2", automatic_attempts=2, guidance_freeze=freeze),
                                 None, tmp_path, None, tmp_path)
    assert missing["retrieval"]["status"] == "failed" and "不可读" in missing["error"]["message"]
    frozen_path.write_bytes(original)
    retry = sh.run_shadow_sync(settings, _pm10_event(),
                               _card(dispatch_token="tok-3", automatic_attempts=3, guidance_freeze=freeze),
                               None, tmp_path, None, tmp_path)
    assert retry.get("frozen_reuse") is True and retry["error"] is None
    assert retry["block"] == first["block"] and retry["detail"] == first["detail"]
    assert retry["dispatch_token"] == "tok-1" and frozen_path.read_bytes() == original


def test_new_card_may_retrieve_the_approved_v2_while_the_frozen_card_stops(tmp_path):
    """正例二：换版后，已冻结的卡停止引用；未建立冻结的新卡（新的业务轮次）允许检索获准的 V2。"""
    first = _first_round(tmp_path)
    v2 = publish_v2(tmp_path)
    settings = sh.ShadowSettings.from_config(_settings())
    stopped = sh.run_shadow_sync(settings, _pm10_event(),
                                 _card(dispatch_token="tok-2", automatic_attempts=2, guidance_freeze=_freeze_for(first)),
                                 None, tmp_path, None, tmp_path)
    assert stopped["retrieval"]["status"] == "failed" and "版本已变化" in stopped["error"]["message"]
    fresh = sh.run_shadow_sync(settings, _pm10_event(),
                               _card(task_id="task:2", dispatch_token="tok-9"), None, tmp_path, None, tmp_path)
    assert fresh["error"] is None and fresh["retrieval"]["status"] == "success"
    assert fresh["asset"]["content_digest"] == v2 and fresh.get("frozen_reuse") is not True
    assert fresh["task_id"] == "task:2" and fresh["dispatch_token"] == "tok-9"
    assert "仪器异常（新版）" in json.dumps(fresh["block"], ensure_ascii=False)
    assert fresh["record_ref"] != first["record_ref"]

# ---------- 评审 14.1 整改：冻结登记损坏与冻结记录的交付内容核验 ----------

def _reuse(settings, card, tmp_path):
    return sh.run_shadow_sync(settings, _pm10_event(), card, None, tmp_path, None, tmp_path)


@pytest.mark.parametrize("registration, fragment", [
    ({}, "冻结登记损坏"),
    ("damaged", "冻结登记损坏"),
    (["damaged"], "冻结登记损坏"),
    (None, "冻结登记损坏"),
    (7, "冻结登记损坏"),
    ({"task_id": "task:1"}, "引用缺失"),
])
def test_damaged_freeze_registration_stops_reference_without_overwriting(tmp_path, monkeypatch, registration, fragment):
    """评审 14.1 P1 反例：guidance_freeze 为 {} 或异常类型不得当成"从未冻结"重新检索并交付 V2。"""
    import copy

    first = _first_round(tmp_path)
    assert first["error"] is None
    calls = _forbid_retrieval(monkeypatch)
    publish_v2(tmp_path)
    card = _card(dispatch_token="tok-2", automatic_attempts=2, guidance_freeze=copy.deepcopy(registration))
    before = copy.deepcopy(card["guidance_freeze"])
    shadow_files = sorted((tmp_path / sh.SHADOW_DIRNAME).glob("*/*.json"))
    retry = _reuse(sh.ShadowSettings.from_config(_settings()), card, tmp_path)
    assert calls == []                                   # 检索调用次数为零
    assert retry["retrieval"]["status"] == "failed" and retry["error"]["code"] == "frozen_record_unavailable"
    assert fragment in retry["error"]["message"] and "block" not in retry
    assert card["guidance_freeze"] == before             # 原登记不被覆盖
    assert sorted((tmp_path / sh.SHADOW_DIRNAME).glob("*/*.json")) == shadow_files   # 不写新影子文件


def test_card_without_a_freeze_registration_still_does_first_retrieval(tmp_path):
    """正例：从未冻结的卡（含重试次数已大于 1 的历史卡）仍能首次检索。"""
    write_asset(tmp_path, released=True)
    card = _card(dispatch_token="tok-2", automatic_attempts=2)
    assert "guidance_freeze" not in card
    record = _reuse(sh.ShadowSettings.from_config(_settings()), card, tmp_path)
    assert record["error"] is None and record["retrieval"]["status"] == "success"
    assert record.get("frozen_reuse") is not True and record["block"] and record["detail"]


def _damage_frozen_file(first: dict, mutate) -> None:
    """改写首试冻结的记录文件：保留合法 JSON、任务、事件与资产摘要，只改交付内容。"""
    from app.utils.path_config import resolve_agent_path

    path = resolve_agent_path(first["record_ref"])
    data = json.loads(path.read_text(encoding="utf-8"))
    mutate(data)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _causes(record: dict) -> list[str]:
    return [path["cause_id"] for path in record["retrieval"]["paths"]]


def _trim_without_degrade(record: dict) -> None:
    causes = _causes(record)
    record["block"]["included_causes"] = causes[:-1]
    record["block"]["omitted_causes"] = causes[-1:]


def _two_candidates_without_gaps_block(record: dict) -> None:
    pass


@pytest.mark.parametrize("damage", [
    "missing_detail", "detail_type", "detail_paths_type", "detail_paths_short", "detail_item_type",
    "detail_item_cause", "detail_item_edges", "detail_gaps", "detail_omitted", "retrieval_paths_short",
    "path_count_wrong", "status_failed", "status_partial_without_gaps", "status_empty_with_paths",
    "missing_block", "block_included_short", "block_omitted_extra", "block_trim_without_degrade",
    "block_gaps", "block_chars", "block_fits", "render_error_with_block", "record_is_failed",
])
def test_damaged_frozen_delivery_content_stops_reference(tmp_path, monkeypatch, damage):
    """评审 14.1 P2 反例：保留合法 JSON/任务/事件/摘要，仅破坏交付明细或制造解释不了的数量矛盾 → failed、不检索。"""
    mutations = {
        "missing_detail": (lambda r: r.pop("detail"), "缺少交付明细"),
        "detail_type": (lambda r: r.__setitem__("detail", "text"), "交付明细（detail）类型错误"),
        "detail_paths_type": (lambda r: r["detail"].__setitem__("paths", "not-a-list"), "缺少路径列表"),
        "detail_paths_short": (lambda r: r["detail"].__setitem__("paths", r["detail"]["paths"][:1]), "交付明细路径数"),
        "detail_item_type": (lambda r: r["detail"]["paths"].__setitem__(0, "x"), "交付明细类型错误"),
        "detail_item_cause": (lambda r: r["detail"]["paths"][0].__setitem__("cause_id", "cause.other"), "原因不一致"),
        "detail_item_edges": (lambda r: r["detail"]["paths"][0].pop("tail_edge_ids"), "缺少关系编号"),
        "detail_gaps": (lambda r: r["detail"].__setitem__("gaps", ["x"]), "缺口与检索结果不一致"),
        "detail_omitted": (lambda r: r["detail"].__setitem__("omitted", ["x"]), "省略清单与检索结果不一致"),
        "retrieval_paths_short": (lambda r: r["retrieval"].__setitem__("paths", r["retrieval"]["paths"][:1]),
                                  "命中数 2 与路径列表数 1 不符"),
        "path_count_wrong": (lambda r: r["retrieval"].__setitem__("path_count", 3), "命中数 3 与路径列表数 2 不符"),
        "status_failed": (lambda r: r["retrieval"].__setitem__("status", "failed"), "检索状态异常"),
        "status_partial_without_gaps": (lambda r: r["retrieval"].__setitem__("status", "partial"),
                                        "状态为 partial 但没有缺口或省略"),
        "status_empty_with_paths": (lambda r: r["retrieval"].__setitem__("status", "empty"), "空命中"),
        "missing_block": (lambda r: r.pop("block"), "缺少交付区块"),
        "block_included_short": (lambda r: r["block"].__setitem__("included_causes", r["block"]["included_causes"][:1]),
                                 "在场与未展示的候选合计"),
        "block_omitted_extra": (lambda r: r["block"].__setitem__("omitted_causes", ["cause.x"]),
                                "在场与未展示的候选合计"),
        "block_trim_without_degrade": (_trim_without_degrade, "降级记录"),
        "block_gaps": (lambda r: r["block"].__setitem__("gaps", ["x"]), "交付区块的缺口与检索结果不一致"),
        "block_chars": (lambda r: r["block"].__setitem__("chars", r["block"]["chars"] + 5), "字数与正文长度不符"),
        "block_fits": (lambda r: r["block"].__setitem__("fits", False), "预算结论与正文长度不符"),
        "render_error_with_block": (lambda r: r.__setitem__("render_error", "RuntimeError: boom"), "渲染失败"),
        "record_is_failed": (lambda r: r.__setitem__("error", {"type": "X", "code": "frozen_record_unavailable",
                                                               "message": "x"}), "失败记录"),
    }
    mutate, fragment = mutations[damage]
    first = _first_round(tmp_path)
    freeze = _freeze_for(first)
    calls = _forbid_retrieval(monkeypatch)
    _damage_frozen_file(first, mutate)
    card = _card(dispatch_token="tok-2", automatic_attempts=2, guidance_freeze=freeze)
    retry = _reuse(sh.ShadowSettings.from_config(_settings()), card, tmp_path)
    assert calls == []
    assert retry["retrieval"]["status"] == "failed" and retry["error"]["code"] == "frozen_record_unavailable"
    assert fragment in retry["error"]["message"] and "block" not in retry
    assert card["guidance_freeze"] == freeze


def test_empty_frozen_record_is_reused_not_misjudged_as_damage(tmp_path):
    """合法省略一：正常空命中的冻结记录复用不误判为损坏。"""
    write_asset(tmp_path, released=True)
    settings = sh.ShadowSettings.from_config(_settings())
    event = _event([_tag("仪器状态超上下限报警", "alarm:9:alarm", start=T0, clue_id="9")],
                   alarms=[{"id": "9", "callType": "Instrument"}])
    first = sh.run_shadow_sync(settings, event, _card(dispatch_token="tok-1"), None, tmp_path, None, tmp_path)
    assert first["error"] is None and first["retrieval"]["status"] == "empty" and first.get("record_ref")
    resumed = sh.run_shadow_sync(
        settings, event, _card(dispatch_token="tok-2", automatic_attempts=2, guidance_freeze=_freeze_for(first)),
        None, tmp_path, None, tmp_path)
    assert resumed.get("frozen_reuse") is True and resumed["error"] is None
    assert resumed["retrieval"]["status"] == "empty" and "block" not in resumed


def test_partial_frozen_record_is_reused_not_misjudged_as_damage(tmp_path):
    """合法省略二：部分命中（有路径也有缺口）的冻结记录复用不误判为损坏。"""
    write_asset(tmp_path, released=True)
    settings = sh.ShadowSettings.from_config(_settings())
    event = _event([
        _tag("监测数据实时报警", "alarm:1:alarm", start=T0, clue_id="1"),
        _tag("断数报警", "alarm:2:alarm", start=T0, clue_id="2"),
    ], alarms=[{"id": "1", "callType": "RealTimeAlarm", "pollutant": "PM10"}, {"id": "2", "callType": "BreakNumber"}])
    first = sh.run_shadow_sync(settings, event, _card(dispatch_token="tok-1"), None, tmp_path, None, tmp_path)
    assert first["error"] is None and first["retrieval"]["status"] == "partial" and first["retrieval"]["gaps"]
    resumed = sh.run_shadow_sync(
        settings, event, _card(dispatch_token="tok-2", automatic_attempts=2, guidance_freeze=_freeze_for(first)),
        None, tmp_path, None, tmp_path)
    assert resumed.get("frozen_reuse") is True and resumed["block"] == first["block"]


@pytest.mark.parametrize("single_budget, expect_omitted", [(90, False), (80, True)])
def test_budget_trimmed_frozen_block_is_reused_not_misjudged_as_damage(tmp_path, monkeypatch, single_budget, expect_omitted):
    """合法省略三：预算降级与省略候选计数（按渲染规则可解释）复用不误判为损坏。"""
    from app.services.jiangsu_fault_reason_graph import render as render_module

    with monkeypatch.context() as context:
        context.setattr(render_module, "BUDGET", {"single": single_budget, "compound": 600, "block": 800})
        first = _first_round(tmp_path)
    block = first["block"]
    assert bool(block["omitted_causes"]) is expect_omitted
    assert block["degraded"], "预假设剪必须留下降级记录"
    assert len(block["included_causes"]) + len(block["omitted_causes"]) == 2
    resumed = _reuse(sh.ShadowSettings.from_config(_settings()),
                     _card(dispatch_token="tok-2", automatic_attempts=2, guidance_freeze=_freeze_for(first)), tmp_path)
    assert resumed.get("frozen_reuse") is True and resumed["block"] == block
