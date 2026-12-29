# -*- coding: utf-8 -*-
"""评审 §2 离线校验例：按情形构造的鉴别指引（C 修正版）与专家短指引草稿（D）。

覆盖评审要求的验证项：适用型号与未知（外来）型号、缺证、超预算、工具不可用提示、
现场异常例包含泵与气路核查方法、按情形构造与确定性。
"""
import importlib.util
from pathlib import Path

from app.services.jiangsu_fault_reason_graph.render import LIMITS, TITLE

REPO = Path(__file__).resolve().parents[3]
EXPERIMENT = REPO / "projects" / "jiangsu-ops" / "fault_reason_graph" / "experiment" / "model_compare.py"
ASSET = REPO / "projects" / "jiangsu-ops" / "fault_reason_graph" / "pm10_flow_alarm_candidate.json"


def _load_module():
    spec = importlib.util.spec_from_file_location("kg_model_compare", EXPERIMENT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_texts():
    module = _load_module()
    return module, module.build_guidance_texts(ASSET)


def test_all_situations_within_budget_without_unavailable_tool_mention():
    module, texts = _build_texts()
    for situation, entry in texts["C"].items():
        assert entry["chars"] <= module.BUDGET_C, situation
        assert entry["text"].startswith(TITLE)
        assert "可按需查询" not in entry["text"]          # P2-1：不提示未开放的工具
        assert entry["text"].rstrip().endswith(LIMITS)


def test_onsite_includes_pump_and_air_path_checks():
    _, texts = _build_texts()
    text = texts["C"]["onsite_abnormal"]["text"]
    assert "泵膜" in text                                  # 泵核查方法在场
    assert "采样气管" in text and "验漏" in text            # 气路核查方法在场


def test_known_model_shows_local_applicability_without_model_list():
    _, texts = _build_texts()
    text = texts["C"]["onsite_abnormal"]["text"]
    assert text.count("（本机适用）") == 1                  # 只在 transport 行展示本机相关限制
    assert "TH-2000PM" not in text                         # 不逐行重复六个型号
    assert "限PM10" not in text                            # 因子限制与本例因子一致，不再逐行重复


def test_clue_triggered_check_comes_first():
    _, texts = _build_texts()
    first_line = lambda s: texts["C"][s]["text"].splitlines()[1]
    assert first_line("maintenance_overlap").startswith("- 维护/校准/质控时段核对")
    assert first_line("local_platform_mismatch").startswith("- 本地与平台读数比对")
    assert first_line("missing_records").startswith("- 走纸或传动机构异常")   # 无触发线索：候选按稳定序在前


def test_foreign_model_drops_transport_candidate():
    module = _load_module()
    index, mapping, _, _ = module._elevate_asset(ASSET)
    tag = dict(module.situation_clue_tags("missing_records")[0])
    tag["tag_object"] = "PM10-TH-9999X-采样流量的值为17.973L/min，超过限定值【17.201】"
    event = {"event_id": "alarm:201", "site_id": "3001A", "clue_tags": [tag], "evidence": {}}
    result = module._guidance_for_event(event, index, mapping)
    assert "走纸或传动机构异常" not in result["text"]       # 外来型号：型号受限候选不交付
    assert "（本机适用）" not in result["text"]


def test_over_budget_keeps_lines_with_explicit_count():
    module = _load_module()
    lines = [f"- 候选甲：查第{i}项鉴别动作" for i in range(5)]
    text, kept, omitted = module._assemble(lines, gaps=(), budget=120)
    assert kept < len(lines)
    assert omitted == len(lines) - kept
    assert f"另有{omitted}项未展示。" in text
    assert len(text) <= 120


def test_d_draft_shape_and_status():
    module, texts = _build_texts()
    assert texts["D_chars"] <= module.BUDGET_C
    assert texts["D"].startswith(TITLE)
    assert "以上仅为检查建议" in texts["D"]
    assert "试验草稿" in texts["D_status"]


def test_generation_is_deterministic_and_situation_specific():
    module, texts = _build_texts()
    again = module.build_guidance_texts(ASSET)
    for situation in module.SITUATIONS:
        assert texts["C"][situation]["text"] == again["C"][situation]["text"]
    assert texts["C"]["maintenance_overlap"]["text"] != texts["C"]["missing_records"]["text"]
