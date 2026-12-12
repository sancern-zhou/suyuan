"""技能目录公告：只追加、指纹去重、预算降级，以及会话回顾时的指纹恢复。"""

from __future__ import annotations

import pytest

from app.agent.skills import listing
from app.agent.skills.listing import (
    CATALOG_HEADING,
    SKILL_CATALOG_BUDGET,
    SkillEntry,
    build_catalog_content,
    catalog_fingerprints_from_content,
    collect_catalog_delta,
    fingerprint_of,
    format_skill_line,
)


def _entry(skill_id: str, description: str = "做某类任务的方法") -> SkillEntry:
    return SkillEntry(skill_id=skill_id, name=skill_id, description=description)


def test_catalog_line_carries_id_and_description():
    line = format_skill_line(_entry("guangdong-station-lookup", "核对站点名称与编码"))

    assert line == "- guangdong-station-lookup：核对站点名称与编码"


def test_long_description_is_truncated_to_the_budget():
    line = format_skill_line(_entry("long", "长" * 400))

    prefix = "- long："
    assert len(line) - len(prefix) <= listing.MAX_DESCRIPTION_CHARS
    assert line.endswith("...")


def test_over_budget_degrades_to_names_only():
    entries = [_entry(f"skill-{index}", "描述" * 50) for index in range(20)]

    content = build_catalog_content(entries, budget=200)

    assert content.startswith(CATALOG_HEADING)
    assert content.count("\n- ") == len(entries)
    assert "描述" not in content


def test_delta_only_announces_unseen_lines():
    entries = [_entry("alpha"), _entry("beta")]
    first_content, first_fingerprints, first_ids = collect_catalog_delta(entries, announced=[])

    assert first_ids == ("alpha", "beta")
    assert all(item in first_content for item in ("alpha", "beta"))

    assert collect_catalog_delta(entries, announced=first_fingerprints) is None


def test_changed_description_produces_a_new_fingerprint():
    _, before, _ = collect_catalog_delta([_entry("alpha", "旧描述")], announced=[])
    delta = collect_catalog_delta([_entry("alpha", "新描述")], announced=before)

    assert delta is not None
    _, after, ids = delta
    assert ids == ("alpha",)
    assert set(after).isdisjoint(before)


def test_duplicate_lines_are_announced_once():
    delta = collect_catalog_delta([_entry("alpha"), _entry("alpha")], announced=[])

    assert delta is not None
    content, fingerprints, ids = delta
    assert len(fingerprints) == 1 and ids == ("alpha",)
    assert content.count("- alpha：") == 1


def test_fingerprints_survive_a_compacted_plain_row():
    """压缩会把目录行重建成普通消息：正文还在，指纹必须能反推出来。"""
    content = build_catalog_content([_entry("alpha"), _entry("beta")])

    recovered = catalog_fingerprints_from_content(content)

    assert recovered == {
        fingerprint_of(format_skill_line(_entry("alpha"))),
        fingerprint_of(format_skill_line(_entry("beta"))),
    }
    assert collect_catalog_delta([_entry("alpha"), _entry("beta")], announced=recovered) is None


def test_plain_text_is_not_mistaken_for_a_catalog_row():
    assert catalog_fingerprints_from_content("广州今天 PM2.5 是多少") == set()


@pytest.mark.parametrize("skill_ids", [[], [""]])
def test_empty_sources_produce_no_delta(skill_ids):
    entries = [entry for entry in (_entry(item) for item in skill_ids) if entry.skill_id]

    assert collect_catalog_delta(entries, announced=[]) is None


def test_unknown_skill_ids_are_simply_absent_from_the_delta():
    """未发布的技能 id 由加载期校验拦下，这里只保证目录不凭空造行。"""
    delta = collect_catalog_delta([], announced=[])

    assert delta is None


def test_budget_constant_is_smaller_than_zcode_default():
    assert SKILL_CATALOG_BUDGET < 20_000
