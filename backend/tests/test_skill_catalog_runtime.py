"""运行时技能目录公告：只发一次、没有技能工具时不发、未公告行才发。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.agent.runtime.types import RunState
from app.agent.skills.listing import SkillEntry, collect_catalog_delta


class _Session:
    def __init__(self, announced=()):
        self._announced = set(announced)
        self.added: list[tuple[str, list[str]]] = []

    def announced_skill_catalog_fingerprints(self):
        return set(self._announced)

    def add_skill_catalog(self, content, fingerprints):
        self.added.append((content, list(fingerprints)))
        self._announced.update(fingerprints)


def _runtime(session, *, tools, plugins):
    from app.agent.runtime.agent_runtime import AgentRuntime

    executor = SimpleNamespace(
        tool_registry={name: object() for name in tools},
        plugin_tools=SimpleNamespace(plugins=plugins) if plugins is not None else None,
    )
    runtime = AgentRuntime.__new__(AgentRuntime)
    runtime.executor = executor
    runtime.memory = SimpleNamespace(session=session)
    return runtime


def _plugin(*skill_ids):
    return SimpleNamespace(manifest=SimpleNamespace(skills=list(skill_ids)))


def _drain(runtime, state):
    async def collect():
        return [event async for event in runtime._announce_skill_catalog(state)]

    return asyncio.run(collect())


def _state(iteration=1, **kwargs):
    return RunState(session_id="catalog-runtime", user_query="问数", mode="assistant", iteration=iteration, **kwargs)


def test_announces_once_then_stops(monkeypatch):
    from app.agent.skills import listing as listing_module

    entries = [SkillEntry("alpha", "alpha", "做甲类任务")]
    monkeypatch.setattr(listing_module, "discover_skills", lambda ids: entries)
    session = _Session()
    runtime = _runtime(session, tools=["view_skill"], plugins=[_plugin("alpha")])

    events = _drain(runtime, _state())

    assert len(events) == 1 and events[0]["type"] == "skill_catalog"
    assert "alpha" in events[0]["data"]["content"]
    assert session.added and session.added[0][0] == events[0]["data"]["content"]

    # 第二次迭代不再发；内容已写进会话，后续回合也不会重复。
    assert _drain(runtime, _state(iteration=2)) == []
    assert _drain(runtime, _state()) == []
    assert len(session.added) == 1


def test_skips_when_the_turn_has_no_skill_reader(monkeypatch):
    from app.agent.skills import listing as listing_module

    monkeypatch.setattr(listing_module, "discover_skills", lambda ids: [SkillEntry("alpha", "a", "x")])
    runtime = _runtime(_Session(), tools=["read_file"], plugins=[_plugin("alpha")])

    assert _drain(runtime, _state()) == []


def test_skips_when_no_plugin_is_effective(monkeypatch):
    from app.agent.skills import listing as listing_module

    monkeypatch.setattr(listing_module, "discover_skills", lambda ids: [SkillEntry("alpha", "a", "x")])
    runtime = _runtime(_Session(), tools=["view_skill"], plugins=None)

    assert _drain(runtime, _state()) == []


def test_collects_skill_ids_from_every_enabled_plugin(monkeypatch):
    from app.agent.skills import listing as listing_module

    seen: list[list[str]] = []
    entries = [SkillEntry("alpha", "a", "x"), SkillEntry("beta", "b", "y")]

    def fake_discover(ids):
        seen.append(list(ids))
        return entries

    monkeypatch.setattr(listing_module, "discover_skills", fake_discover)
    runtime = _runtime(
        _Session(), tools=["view_skill"], plugins=[_plugin("alpha", "shared"), _plugin("beta", "shared")]
    )

    events = _drain(runtime, _state())

    # 同一技能被多个插件声明时只取一次，目录按技能去重。
    assert seen == [["alpha", "shared", "beta"]]
    _, expected_fingerprints, expected_ids = collect_catalog_delta(entries, announced=[])
    assert expected_ids == ("alpha", "beta")
    assert set(events[0]["data"]["fingerprints"]) == set(expected_fingerprints)
