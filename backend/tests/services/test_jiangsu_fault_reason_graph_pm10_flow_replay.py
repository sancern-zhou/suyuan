# -*- coding: utf-8 -*-
"""评审 14.2：PM10 采样流量越限的候选关系与四情形隔离回放。

候选资产是草稿（版本 draft、关系 draft）；隔离回放只在**内存中**把候选关系临时视为可用
（Purpose.TEST），不是发布、不进生产检索。未执行模型调用，只报告确定性映射与渲染结果。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services.jiangsu_fault_reason_graph import build_index, graph_from_dict, retrieve_guidance
from app.services.jiangsu_fault_reason_graph.grouping import build_groups
from app.services.jiangsu_fault_reason_graph.mapping import PhenomenonMap
from app.services.jiangsu_fault_reason_graph.render import CHECK_ONLY, DROP_SUPPORTS, LIMITS, NAMES_ONLY, TITLE, render_block
from app.services.jiangsu_fault_reason_graph.retrieve import IndexReleaseError, Purpose

GRAPH_DIR = Path(__file__).resolve().parents[3] / "projects" / "jiangsu-ops" / "fault_reason_graph"
CANDIDATE = GRAPH_DIR / "pm10_flow_alarm_candidate.json"
TAG_NAME = "仪器状态超上下限报警"
FLOW_TAG = "PM10-TH-2000PM-采样流量的值为17.973L/min，超过限定值【17.201】"
START = "2026-12-28T10:00:00+08:00"
CAUSES = ["cause.flow.control", "cause.flow.inlet", "cause.flow.maintenance",
          "cause.flow.pump_path", "cause.flow.reporting", "cause.flow.transport"]
FORBIDDEN = ("已排除", "数据无效", "建议剔除", "确定故障", "无需处理")


def _mapping() -> PhenomenonMap:
    return PhenomenonMap.from_dict(json.loads((GRAPH_DIR / "phenomenon_map.json").read_text(encoding="utf-8")))


def _candidate_dict() -> dict:
    return json.loads(CANDIDATE.read_text(encoding="utf-8"))


def _replay_index():
    """仅测试用：把草稿关系在内存中视为可用，加载 Purpose.TEST 索引。"""
    data = _candidate_dict()
    data["version"]["content_digest"] = ""
    for edge in data["edges"]:
        assert edge["status"] == "draft"
        edge["status"] = "published"      # 隔离回放临时提升，不回写资产文件
    graph = graph_from_dict(data)
    return graph, build_index(graph, purpose=Purpose.TEST)


def _flow_tag(tag_id: str = "alarm:201:alarm") -> dict:
    return {"tag_id": tag_id, "clue_id": "201", "tag_name": TAG_NAME, "tag_category": "报警",
            "tag_source": "子站报警", "tag_object": FLOW_TAG, "tag_start_time": START, "tag_end_time": START}


def _compliance(tag_id: str, rule: str) -> dict:
    return {"tag_id": tag_id, "clue_id": tag_id, "tag_name": rule, "tag_category": "合规",
            "tag_source": "合规记录", "tag_object": "", "tag_start_time": START, "tag_end_time": START}


def _event(tags: list[dict]) -> dict:
    return {"event_id": "alarm:replay", "site_id": "3001A", "clue_tags": tags,
            "evidence": {"alarms": [{"id": "201", "callType": "Instrument", "ddRuleType": TAG_NAME}]}}


# 四种情形只差「额外出现的合规线索」，告警本身完全相同。
CONDITIONS = {
    "maintenance_overlap": [_compliance("mt:1", "质控记录")],          # 维护/校准/质控时段重合
    "onsite_abnormal": [_compliance("vis:1", "进站记录")],             # 现场核查（现场异常）
    "local_platform_mismatch": [_compliance("dev:1", "偏差报警"),
                               _compliance("vis:1", "进站记录")],       # 本地与平台不一致的旁证
    "missing_records": [],                                             # 缺关键记录（只有告警本身）
}


def test_candidate_asset_is_draft_and_the_production_gate_rejects_it():
    graph = graph_from_dict(_candidate_dict())
    assert graph.version.release_status == "draft"
    assert graph.version.version == "candidate-pm10-flow-0.1.0"
    assert all(edge.status.value == "draft" for edge in graph.edges)
    assert all(edge.source_ref is not None and edge.source_ref.kind.value == "work_order_batch"
               for edge in graph.edges)
    index = build_index(graph, purpose=Purpose.TEST)
    assert index.explain == {}                       # 草稿关系不进检索索引
    with pytest.raises(IndexReleaseError):
        build_index(graph, purpose=Purpose.PRODUCTION)


@pytest.mark.parametrize("condition", list(CONDITIONS))
def test_four_conditions_replay_maps_the_same_alarm_and_keeps_uncertainty(condition):
    mapping = _mapping()
    _, index = _replay_index()
    tags = [_flow_tag(), *CONDITIONS[condition]]
    grouping = build_groups(_event(tags), mapping)
    assert grouping.compliance_tags == len(CONDITIONS[condition])
    (group,) = grouping.groups
    assert group.phenomena == ("phenomenon.pm.flow_alarm",) and group.factor == "PM10"
    assert group.device_model == "TH-2000PM" and group.scope == "single_factor"

    guidance = retrieve_guidance(index, grouping.groups)
    assert guidance.status == "success" and guidance.success is True
    assert sorted(path.cause_id for path in guidance.paths) == CAUSES
    block = render_block(guidance, index, phenomena=1)
    assert block.fits and block.chars <= block.limit == 350
    assert block.degraded == (DROP_SUPPORTS, CHECK_ONLY, NAMES_ONLY)
    assert list(block.included_causes) == CAUSES and block.omitted_causes == ()
    assert block.text.startswith(TITLE) and block.text.endswith(LIMITS)
    assert all(name in block.text for name in (
        "流量控制或测量异常", "采样通道受堵", "维护/校准/质控期间或之后状态未恢复",
        "采样泵或采样气路异常", "状态采集或平台告警不一致", "走纸或传动机构异常"))
    # 下一步取证（完整检查项在摘要/明细里；区块按预算降级为候选名）
    summary = guidance.summary(index)
    assert "核对流量校准系数、比例阀动作与流量传感器读数" in summary
    assert "核对维护、校准、质控与进站/现场记录是否与告警时段重合" in summary
    assert "比对本地仪表（面板/原始记录）与平台同一时段的流量读数" in summary
    # 缺证时保留不确定性：只说待核与下一步检查，不下结论、不建议剔除
    assert "待核假设" in block.text and "不是证据" in block.text and "待核假设" in summary
    for forbidden in FORBIDDEN:
        assert forbidden not in block.text and forbidden not in summary


def test_four_conditions_are_identical_for_mapping_and_paths():
    """同一告警在四种情形下映射、候选路径与渲染区块完全一致——差异要靠后续取证，不在判定前猜。"""
    mapping = _mapping()
    _, index = _replay_index()
    outputs = []
    for tags in CONDITIONS.values():
        grouping = build_groups(_event([_flow_tag(), *tags]), mapping)
        guidance = retrieve_guidance(index, grouping.groups)
        block = render_block(guidance, index, phenomena=1)
        outputs.append((grouping.groups[0].to_dict(), guidance.status,
                        [p.cause_id for p in guidance.paths], block.to_dict()))
    assert all(item == outputs[0] for item in outputs[1:])


def test_same_budget_checks_preserving_alternative_offline_comparison():
    """评审 16.3：350 字预算下现版只剩候选名；离线给出同预算保留鉴别检查的对照（未改生产渲染器）。"""
    from app.services.jiangsu_fault_reason_graph import render as render_module

    mapping = _mapping()
    _, index = _replay_index()
    grouping = build_groups(_event([_flow_tag()]), mapping)
    guidance = retrieve_guidance(index, grouping.groups)
    block = render_block(guidance, index, phenomena=1)
    assert block.degraded == (DROP_SUPPORTS, CHECK_ONLY, NAMES_ONLY) and "：查" not in block.text

    paths = guidance.render(index)["data"]["paths"]
    lines = [render_module._candidate_lines(index, path)["check"] for path in paths]
    assert len(lines) == 6
    keep = 0
    alternative = ""
    for k in range(len(lines) + 1):
        body = [TITLE, *(f"- {line}" for line in lines[:k]), LIMITS]
        if k < len(lines):
            body.append(render_module.OMITTED.format(n=len(lines) - k))
        candidate = "\n".join(body)
        if len(candidate) > block.limit:
            break
        keep, alternative = k, candidate
    # 同预算（≤350）：保留 3 个候选的检查与削弱条件，其余 3 项显式计数
    assert 0 < keep < len(lines) and len(alternative) <= block.limit
    assert alternative.startswith(TITLE) and LIMITS in alternative
    assert "另有3项未展示，可按需查询。" in alternative and alternative.count("：查") == keep == 3
    assert "则削弱" in alternative
