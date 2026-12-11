from datetime import datetime
from types import SimpleNamespace

import pytest

from app.agent.resources.chart_placeholders import (
    CHART_UNAVAILABLE,
    ChartDraftFilter,
    collect_placeholder_ids,
    normalize_chart_placeholders,
    project_chart_ids_to_paths,
    redact_chart_paths,
)
from app.agent.resources.resource_service import StoredResource, normalize_chart_path
from app.agent.runtime.event_bus import RuntimeEventBus
from app.agent.runtime.finalizer import Finalizer
from app.agent.runtime.types import RunState
from app.utils.path_config import PROJECT_ROOT

IMAGE = "a" * 32
SPEC = "b" * 32
IMAGE_PATH = "backend/snapshots/浓度 趋势.png"
SPEC_PATH = "backend/snapshots/交互趋势.json"


def marker(value):
    return f"[[chart:{value}]]"


class Catalog:
    async def find_inline_charts_by_paths(self, session_id, paths):
        assert session_id == "owned"
        image = SimpleNamespace(resource_id=IMAGE)
        spec = SimpleNamespace(resource_id=SPEC)
        known = {
            normalize_chart_path(IMAGE_PATH): [image],
            normalize_chart_path(SPEC_PATH): [spec],
            normalize_chart_path("backend/ambiguous.png"): [image, spec],
        }
        return {normalize_chart_path(path): known.get(normalize_chart_path(path), []) for path in paths}

    async def get_resources_by_ids(self, session_id, ids):
        assert session_id == "owned"
        return []


def _stored(resource_id, relative_path, *, inline_chart=True):
    recorded = datetime(2026, 12, 3, 10, 0, 0)
    return StoredResource(
        resource_id=resource_id,
        session_id="owned",
        group_id="g",
        parent_resource_id=None,
        resource_key="chart-image",
        relation="rendition",
        kind="file",
        role="output",
        label="owned.png",
        locator={"path": str(PROJECT_ROOT / relative_path)},
        format="png",
        media_type="image/png",
        renderer="image",
        capabilities=["preview"],
        metadata={"inline_chart": inline_chart},
        tool_name="create_business_chart",
        run_id="r",
        turn_sequence=1,
        version=1,
        status="active",
        created_at=recorded,
        updated_at=recorded,
    )


class OwnedCatalog(Catalog):
    async def get_resources_by_ids(self, session_id, ids):
        assert session_id == "owned"
        owned = {
            IMAGE: _stored(IMAGE, "backend/snapshots/owned.png"),
            SPEC: _stored(SPEC, "backend/snapshots/owned.json"),
        }
        return [owned[resource_id] for resource_id in ids if resource_id in owned]


@pytest.mark.asyncio
async def test_owned_id_markers_survive_renormalization():
    text = f"图\n{marker(IMAGE)}\n交互\n{marker(SPEC)}"
    assert await normalize_chart_placeholders(text, "owned", OwnedCatalog()) == text


@pytest.mark.asyncio
async def test_owned_non_inline_id_marker_still_unavailable():
    class NonInlineCatalog(OwnedCatalog):
        async def get_resources_by_ids(self, session_id, ids):
            return [_stored(IMAGE, "backend/snapshots/owned.png", inline_chart=False) for _ in ids]

    assert await normalize_chart_placeholders(marker(IMAGE), "owned", NonInlineCatalog()) == CHART_UNAVAILABLE


@pytest.mark.asyncio
async def test_path_marker_resolves_static_and_interactive_resources_in_order():
    text = f"趋势\n{marker(IMAGE_PATH)}\n交互\n{marker(SPEC_PATH)}"
    expected = f"趋势\n{marker(IMAGE)}\n交互\n{marker(SPEC)}"
    assert await normalize_chart_placeholders(text, "owned", Catalog()) == expected


@pytest.mark.asyncio
async def test_unresolved_paths_and_unowned_ids_render_as_plain_text():
    values = ["backend/other-session.png", "backend/ambiguous.png", "https://example.com/p.png", "chart_0", IMAGE]
    text = " ".join(map(marker, values))
    assert await normalize_chart_placeholders(text, "owned", Catalog()) == " ".join([CHART_UNAVAILABLE] * len(values))
    assert await normalize_chart_placeholders(marker(IMAGE_PATH), None, Catalog()) == CHART_UNAVAILABLE


class SettledCatalog:
    """本会话已发布的图表：resource_id 合法，且具备 inline_chart 能力。"""

    def __init__(self, resource_id, path):
        self.resource = SimpleNamespace(
            resource_id=resource_id,
            status="active",
            metadata={"inline_chart": True},
            locator={"path": path},
        )

    async def find_inline_charts_by_paths(self, session_id, paths):
        return {normalize_chart_path(path): [] for path in paths}

    async def get_resources_by_ids(self, session_id, ids):
        return [self.resource] if self.resource.resource_id in ids else []


@pytest.mark.asyncio
async def test_settled_resource_id_is_kept_after_ownership_check(tmp_path):
    """已在册的资源 ID 不被二次规范化判死（回合 0f1f0283 的语义）。"""
    png = tmp_path / "chart.png"
    png.write_bytes(b"png")
    catalog = SettledCatalog("c" * 32, str(png))

    assert await normalize_chart_placeholders(marker("c" * 32), "owned", catalog) == marker("c" * 32)


@pytest.mark.asyncio
async def test_settled_id_emits_path_mapping_for_llm_projection(tmp_path):
    png = tmp_path / "chart.png"
    png.write_bytes(b"png")
    mapping = {}
    await normalize_chart_placeholders(
        marker("c" * 32), "owned", SettledCatalog("c" * 32, str(png)), path_by_resource_id=mapping
    )

    assert mapping["c" * 32].endswith("chart.png")


@pytest.mark.asyncio
async def test_path_marker_emits_id_to_path_mapping():
    mapping = {}
    await normalize_chart_placeholders(marker(IMAGE_PATH), "owned", Catalog(), path_by_resource_id=mapping)
    assert mapping == {IMAGE: IMAGE_PATH}


def test_project_chart_ids_to_paths_only_rewrites_known_ids_and_keeps_others():
    text = f"甲 {marker(IMAGE)} 乙 {marker('d' * 32)} 丙 {marker(IMAGE_PATH)}"
    projected = project_chart_ids_to_paths(text, {IMAGE: IMAGE_PATH})

    assert projected == f"甲 {marker(IMAGE_PATH)} 乙 {marker('d' * 32)} 丙 {marker(IMAGE_PATH)}"


def test_project_chart_ids_to_paths_ignores_code_examples():
    code = f"示例 `{marker(IMAGE)}`\n\n```text\n{marker(IMAGE)}\n```"
    assert project_chart_ids_to_paths(code, {IMAGE: IMAGE_PATH}) == code


def test_code_examples_and_escaped_markers_are_not_chart_references():
    code = f"示例 `{marker(IMAGE)}`\n\n```text\n{marker(IMAGE)}\n```\n\n\\{marker(IMAGE)}"
    assert collect_placeholder_ids(f"{code}\n\n{marker(SPEC)}") == {SPEC}
    assert redact_chart_paths(f"{code}\n\n{marker(IMAGE_PATH)}") == f"{code}\n\n{CHART_UNAVAILABLE}"


def test_quoted_fences_and_indented_examples_remain_literal():
    code = f"> ~~~text\n> {marker(IMAGE)}\n> ~~~\n\n    {marker(IMAGE)}"
    assert collect_placeholder_ids(f"{code}\n\n{marker(SPEC)}") == {SPEC}
    unclosed_quote = f"> ```\n> {marker(IMAGE)}\n\n{marker(SPEC)}"
    assert collect_placeholder_ids(unclosed_quote) == {SPEC}


@pytest.mark.parametrize("chunk_size", [1, 3, 5, 31, 4096])
def test_draft_filter_buffers_chart_delimiters_and_redacts_incomplete_paths(chunk_size):
    filter_ = ChartDraftFilter()
    answer = f"前文 {marker(IMAGE_PATH)} 中间 [[chart:backend/private.png\n后文"
    visible = "".join(filter_.append(answer[i:i + chunk_size]) for i in range(0, len(answer), chunk_size))
    assert visible + filter_.flush() == f"前文 {CHART_UNAVAILABLE} 中间 {CHART_UNAVAILABLE}\n后文"


@pytest.mark.asyncio
async def test_finalizer_uses_same_resolved_text_for_iteration_persistence_and_terminal_events(monkeypatch):
    monkeypatch.setattr("app.agent.resources.chart_placeholders.SessionResourceService.database", lambda: Catalog())
    entries = {}
    writer = SimpleNamespace(
        add_iteration=lambda thought, action, observation: entries.update(iteration=action["answer"]),
        add_final_assistant_message=lambda state, planner_result, thought: entries.update(saved=state.response_text),
    )
    state = RunState(session_id="owned", user_query="画图", mode="expert", response_streamed=True)
    events = [event async for event in Finalizer(writer, RuntimeEventBus()).complete(
        state, f"图\n{marker(IMAGE_PATH)}", completion_action={"type": "PLAIN_TEXT_REPLY"}
    )]
    assert entries == {"iteration": f"图\n{marker(IMAGE)}", "saved": f"图\n{marker(IMAGE)}"}
    assert [event["type"] for event in events] == ["agent_finish", "complete"]
    assert events[0]["answer"] == events[1]["data"]["answer"] == events[1]["data"]["response"] == entries["saved"]
