"""Visual rule tunables and prompts: precedence, override context, prompt integrity."""

import pytest

from app.services.ops_audit import visual_config
from app.services.ops_audit.visual_config import (
    DEFAULT_VISUAL_PROFILE,
    PROFILE_FILE,
    load_visual_profile,
    load_visual_prompts,
    use_visual_overrides,
    visual_profile,
    visual_prompt,
    visual_versions,
)

PROMPT_KEYS = (
    "pm_flow_calibration_value",
    "gas_flow_display_value",
    "pm_membrane_value",
    "pm_temp_pressure_value",
    "two_week_cleaning_photo_time",
    "halfyear_station_photo_date",
    "o3_transfer_six_point_review",
    "multipoint_curve_gradient_review",
    "sup_watermark",
)

# 每条提示词允许出现的占位符（= 规则代码调用时传入的字段）。多出未声明的占位符，
# 发给模型的提示词里就会残留 {{...}}。
ALLOWED_PLACEHOLDERS = {
    "pm_flow_calibration_value": set(),
    "gas_flow_display_value": {"filename"},
    "pm_membrane_value": {"filename"},
    "pm_temp_pressure_value": {"filename"},
    "two_week_cleaning_photo_time": set(),
    "halfyear_station_photo_date": set(),
    "o3_transfer_six_point_review": {"filename"},
    "multipoint_curve_gradient_review": {"concentrations", "filename", "pollutant", "station_name", "unit"},
    "sup_watermark": set(),
}


def _placeholders(text):
    import re

    return set(re.findall(r"\{\{\s*([a-z_]+)\s*\}\}", text))


def _document(section=None):
    return {visual_config.PROFILE_SECTION: section} if section is not None else {}


def test_shipped_profile_section_matches_builtin_defaults():
    """部署行为不变：YAML 的 visual_rules 节与内置默认逐项相等。"""

    assert load_visual_profile() == dict(DEFAULT_VISUAL_PROFILE)
    assert set(load_visual_profile()) == {
        "value_tolerance",
        "value_rel_tolerance",
        "quarterly_value_rel_tolerance",
        "pm_membrane_value_tolerance",
        "watermark_confidence_min",
        "promotion_confidence_min",
        "review_confidence_min",
        "max_attachments_per_order",
        "concurrency",
        "timeout_seconds",
    }


def test_recognition_slots_cover_the_largest_audited_order():
    """每单识别名额不低于实际工单的峰值。

    2026-12-11/12 常规站 70 单里，单张工单可比对照片最多 19 张（…006855：季度 12 张 + 月度 4 张 +
    环境照 3 张）；名额不足时排在后面的照片按文件名被截掉、从不识别。
    """

    assert load_visual_profile()["max_attachments_per_order"] >= 20


def test_unknown_profile_keys_in_yaml_are_ignored(monkeypatch):
    monkeypatch.setattr(visual_config, "_load_document", lambda name: _document({"concurrency": 3, "typo_key": 1}))

    profile = load_visual_profile()

    assert profile["concurrency"] == 3
    assert "typo_key" not in profile


def test_invalid_yaml_value_raises_at_load_with_its_location(monkeypatch):
    monkeypatch.setattr(visual_config, "_load_document", lambda name: _document({"value_tolerance": "wide"}))

    with pytest.raises(ValueError, match=r"semantic_review\.yaml 的 visual_rules\.value_tolerance"):
        load_visual_profile()


def test_environment_overrides_yaml_and_override_context_replaces_both(monkeypatch):
    monkeypatch.setattr(visual_config, "_load_document", lambda name: _document({"concurrency": 3, "timeout_seconds": 60}))
    monkeypatch.setenv("OPS_AUDIT_FLOW_VISUAL_CONCURRENCY", "2")
    monkeypatch.setenv("OPS_AUDIT_FLOW_VISUAL_TIMEOUT_SECONDS", "not-a-number")

    # 环境变量优先于 YAML；非法超时视为未设置，回退到下一层（YAML 值）。
    # 容差与数量的非法值直接报错，不吞掉配置错误。
    assert load_visual_profile()["concurrency"] == 2
    assert load_visual_profile()["timeout_seconds"] == 60

    candidate = {**DEFAULT_VISUAL_PROFILE, "concurrency": 5}
    with use_visual_overrides(profile=candidate):
        # 评测候选必须按它声明的配置执行：覆盖上下文里环境变量不再生效。
        assert visual_profile() == candidate
        with pytest.raises(ValueError, match="OPS_AUDIT_FLOW_VISUAL_VALUE_TOLERANCE"):
            monkeypatch.setenv("OPS_AUDIT_FLOW_VISUAL_VALUE_TOLERANCE", "wide")
            load_visual_profile()
    monkeypatch.delenv("OPS_AUDIT_FLOW_VISUAL_VALUE_TOLERANCE")
    assert visual_profile()["concurrency"] == 2


def test_invalid_environment_value_raises_for_tolerances_and_counts(monkeypatch):
    monkeypatch.setenv("OPS_AUDIT_OCR_MAX_ATTACHMENTS_PER_ORDER", "many")

    with pytest.raises(ValueError, match="OPS_AUDIT_OCR_MAX_ATTACHMENTS_PER_ORDER"):
        load_visual_profile()


def test_override_without_profile_keeps_deployed_profile():
    with use_visual_overrides(prompts={"pm_flow_calibration_value": "候选提示词"}):
        assert visual_profile() == load_visual_profile()
        assert visual_prompt("pm_flow_calibration_value") == "候选提示词"
    assert visual_prompt("pm_flow_calibration_value") != "候选提示词"


def test_all_prompt_keys_are_present_and_placeholders_are_declared():
    prompts = load_visual_prompts()

    assert set(prompts) == set(PROMPT_KEYS)
    for key, text in prompts.items():
        assert text.strip(), key
        assert _placeholders(text) == ALLOWED_PLACEHOLDERS[key], key


@pytest.mark.parametrize(
    ("key", "fields", "expected_head"),
    [
        ("gas_flow_display_value", {"filename": "IMG_001.jpg"}, "附件文件名：IMG_001.jpg。"),
        ("pm_membrane_value", {"filename": "IMG_001.jpg"}, "附件文件名：IMG_001.jpg。"),
        ("pm_temp_pressure_value", {"filename": "IMG_001.jpg"}, "附件文件名：IMG_001.jpg。"),
        ("o3_transfer_six_point_review", {"filename": "IMG_001.jpg"}, "附件文件名：IMG_001.jpg。"),
    ],
)
def test_filename_appears_exactly_once_at_the_declared_position(key, fields, expected_head):
    """迁移时曾把提取脚本的示例文件名固化进正文，实际发出"示例名+真实文件名"。

    文件名必须在声明位置出现且只出现一次，提示词里不能残留占位符。
    """

    text = visual_prompt(key, **fields)

    assert text.startswith(expected_head)
    assert text.count("IMG_001.jpg") == 1
    assert "{{" not in text


@pytest.mark.parametrize("filename", [None, ""])
def test_missing_filename_renders_as_empty_like_the_previous_inline_prompt(filename):
    assert visual_prompt("pm_membrane_value", filename=filename).startswith("附件文件名：。")


def test_multipoint_prompt_fills_every_field_and_empty_station_name():
    text = visual_prompt(
        "multipoint_curve_gradient_review",
        pollutant="O3",
        filename=None,
        concentrations="10、20、40",
        unit="ppb",
        station_name="",
    )

    assert "你正在审核O3多点校准曲线，附件文件名为。" in text
    assert "依次为：10、20、40 ppb" in text
    assert "工单期望站点名称为：。" in text
    assert "{{" not in text


def test_missing_prompt_raises_instead_of_sending_an_empty_prompt():
    with pytest.raises(KeyError, match="two_week_cleaning_photo_time"):
        _prompt_without_key()


def _prompt_without_key():
    prompts = {key: text for key, text in load_visual_prompts().items() if key != "two_week_cleaning_photo_time"}
    with use_visual_overrides(prompts=prompts):
        return visual_prompt("two_week_cleaning_photo_time")


def test_versions_track_profile_and_prompt_content():
    baseline = visual_versions()
    assert set(baseline) == {"visual_profile_sha256", "visual_prompts_sha256"}
    assert baseline == visual_versions()

    changed_profile = visual_versions()
    with use_visual_overrides(profile={**DEFAULT_VISUAL_PROFILE, "concurrency": 1}):
        changed_profile = visual_versions()
    prompts = dict(load_visual_prompts())
    prompts["sup_watermark"] = prompts["sup_watermark"] + " 候选改动。"
    with use_visual_overrides(prompts=prompts):
        changed_prompts = visual_versions()

    assert changed_profile["visual_profile_sha256"] != baseline["visual_profile_sha256"]
    assert changed_profile["visual_prompts_sha256"] == baseline["visual_prompts_sha256"]
    assert changed_prompts["visual_prompts_sha256"] != baseline["visual_prompts_sha256"]
    assert changed_prompts["visual_profile_sha256"] == baseline["visual_profile_sha256"]


def test_profile_file_name_is_the_shared_semantic_review_config():
    assert PROFILE_FILE == "semantic_review.yaml"
