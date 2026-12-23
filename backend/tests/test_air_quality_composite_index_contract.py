"""综合指数口径只在提示词中指引读取手册，不内联公式。"""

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


def test_composite_index_contract_points_to_manual():
    text = pb.AIR_QUALITY_COMPOSITE_INDEX_CONTRACT

    assert "execute_python_air_quality_index_manual.md" in text
    assert "calculate_air_quality_index" in text
    assert "calculate_composite_index" in text
    assert "禁止" in text and "手写" in text


def test_composite_index_contract_does_not_inline_formula():
    text = pb.AIR_QUALITY_COMPOSITE_INDEX_CONTRACT

    for forbidden in (
        "3×I(",
        "PM2.5 30",
        "PM10 60",
        "保留3位",
        "四舍六入五成双",
        "Ii = Ci / Si",
        "= ΣIi",
    ):
        assert forbidden not in text


def test_composite_index_contract_still_requires_caliber_label():
    text = pb.AIR_QUALITY_COMPOSITE_INDEX_CONTRACT

    assert "新标准" in text and "旧标准" in text and "不得混用" in text
