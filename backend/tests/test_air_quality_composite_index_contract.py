"""综合指数加权口径只注入取数/研判/成稿模式。"""

from app.agent.prompts import prompt_builder as pb


def test_composite_index_contract_injected_for_query_expert_report(monkeypatch):
    monkeypatch.setattr(pb, "load_project_audience_contract", lambda: None)
    monkeypatch.setattr(pb, "load_project_prompt_switches", lambda: (True, True))

    for mode in ("query", "expert", "report"):
        prompt = pb._with_platform_contracts(mode, "BASE_PROMPT")
        assert pb.AIR_QUALITY_COMPOSITE_INDEX_CONTRACT in prompt
        assert pb.AIR_QUALITY_STANDARD_TRANSITION_CONTRACT in prompt

    for mode in ("ops", "assistant", "office", "knowledge"):
        prompt = pb._with_platform_contracts(mode, "BASE_PROMPT")
        assert pb.AIR_QUALITY_COMPOSITE_INDEX_CONTRACT not in prompt


def test_composite_index_contract_carries_weights_and_annual_limits():
    text = pb.AIR_QUALITY_COMPOSITE_INDEX_CONTRACT

    assert "3×I(PM2.5)" in text
    assert "2×I(O3-8h)" in text and "2×I(NO2)" in text
    assert "PM2.5 30" in text and "PM10 60" in text
    assert "旧标准" in text and "权重均为 1" in text


def test_composite_index_contract_carries_rounding_rules():
    text = pb.AIR_QUALITY_COMPOSITE_INDEX_CONTRACT

    assert "GB/T 8170-2008" in text and "四舍六入五成双" in text
    assert "IAQI" in text and "向上取整" in text
    assert "单项质量指数" in text and "保留3位" in text
    assert "综合指数按单项指数3位加权求和后保留3位" in text
    assert "由固定计算流程完成" in text and "不得自行提前修约" in text
