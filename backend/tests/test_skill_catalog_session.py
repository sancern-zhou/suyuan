"""技能目录行在会话内存里的存活、回放与压缩后的指纹恢复。"""

from __future__ import annotations

from app.agent.memory.session_memory import SessionMemory
from app.agent.skills.listing import (
    SkillEntry,
    build_catalog_content,
    collect_catalog_delta,
    format_skill_line,
    fingerprint_of,
)


def _catalog(tmp_path):
    entries = [SkillEntry("alpha", "alpha", "做甲类任务"), SkillEntry("beta", "beta", "做乙类任务")]
    content, fingerprints, skill_ids = collect_catalog_delta(entries, announced=[])
    return entries, content, fingerprints, skill_ids


def test_announced_catalog_is_model_visible_and_tracked(tmp_path):
    session = SessionMemory("catalog-visible", base_dir=tmp_path)
    _, content, fingerprints, _ = _catalog(tmp_path)

    session.add_skill_catalog(content, list(fingerprints))

    assert session.announced_skill_catalog_fingerprints() == set(fingerprints)
    messages = session.get_messages_for_llm()
    assert any(message["role"] == "user" and content in str(message["content"]) for message in messages)


def test_announced_catalog_survives_a_persisted_reload(tmp_path):
    session = SessionMemory("catalog-reload", base_dir=tmp_path)
    entries, content, fingerprints, _ = _catalog(tmp_path)
    session.add_skill_catalog(content, list(fingerprints))

    restored = SessionMemory("catalog-reload-2", base_dir=tmp_path)
    restored.load_history_messages(
        [
            {
                "type": "skill_catalog",
                "content": content,
                "data": {"fingerprints": list(fingerprints)},
                "timestamp": "2026-12-04T00:00:00",
            },
            {"type": "user", "content": "用户在问监测数据", "timestamp": "2026-12-04T00:00:01"},
        ]
    )

    assert restored.announced_skill_catalog_fingerprints() == set(fingerprints)
    assert collect_catalog_delta(entries, announced=restored.announced_skill_catalog_fingerprints()) is None


def test_compacted_plain_row_still_blocks_a_repeat_announcement(tmp_path):
    """压缩会把目录行重建为普通消息：正文还在，指纹按行重算即可继续去重。"""
    session = SessionMemory("catalog-compacted", base_dir=tmp_path)
    entries, content, fingerprints, _ = _catalog(tmp_path)

    session.update_messages([{"role": "user", "content": content, "type": None}])

    assert session.announced_skill_catalog_fingerprints() == set(fingerprints)
    assert collect_catalog_delta(entries, announced=session.announced_skill_catalog_fingerprints()) is None


def test_a_changed_description_is_announced_again(tmp_path):
    session = SessionMemory("catalog-changed", base_dir=tmp_path)
    _, content, fingerprints, _ = _catalog(tmp_path)
    session.add_skill_catalog(content, list(fingerprints))

    changed = [SkillEntry("alpha", "alpha", "做甲类任务（新口径）"), SkillEntry("beta", "beta", "做乙类任务")]
    delta = collect_catalog_delta(changed, announced=session.announced_skill_catalog_fingerprints())

    assert delta is not None
    new_content, new_fingerprints, ids = delta
    assert ids == ("alpha",)
    assert format_skill_line(changed[0]) in new_content
    assert set(new_fingerprints).isdisjoint(fingerprints)


def test_catalog_replacement_only_mentions_fresh_rows(tmp_path):
    session = SessionMemory("catalog-incremental", base_dir=tmp_path)
    _, content, fingerprints, _ = _catalog(tmp_path)
    session.add_skill_catalog(content, list(fingerprints))

    entries = [
        SkillEntry("alpha", "alpha", "做甲类任务"),
        SkillEntry("beta", "beta", "做乙类任务"),
        SkillEntry("gamma", "gamma", "做丙类任务"),
    ]
    delta = collect_catalog_delta(entries, announced=session.announced_skill_catalog_fingerprints())

    assert delta is not None
    new_content, new_fingerprints, ids = delta
    assert ids == ("gamma",)
    assert new_fingerprints == (fingerprint_of(format_skill_line(entries[2])),)
    assert "alpha" not in new_content and "beta" not in new_content


def test_content_equals_the_full_build_when_nothing_was_announced(tmp_path):
    entries, _, _, _ = _catalog(tmp_path)

    delta = collect_catalog_delta(entries, announced=[])

    assert delta is not None
    assert delta[0] == build_catalog_content(entries)
