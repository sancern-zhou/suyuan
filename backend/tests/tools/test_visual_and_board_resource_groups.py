import json
from pathlib import Path

import pytest

from app.agent.resources.contracts import ResourceDeclaration
from app.tools.resource_declarations import (
    board_product,
    generated_file_products,
    resources_for_visuals,
)
from app.tools.visualization.create_business_chart.tool import CreateBusinessChartTool


def validate(resources):
    return [ResourceDeclaration.model_validate(resource) for resource in resources]


def test_chart_spec_and_image_are_one_resource_group(tmp_path, monkeypatch):
    image = tmp_path / "chart.png"
    image.write_bytes(b"png")
    monkeypatch.setattr(
        "app.tools.resource_declarations.get_data_registry", lambda: tmp_path
    )
    resources = validate(
        resources_for_visuals(
            [
                {
                    "id": "chart-1",
                    "type": "bar",
                    "title": "Air quality",
                    "local_path": str(image),
                    "payload": {"series": [1, 2], "image_url": "/api/image/chart-1"},
                }
            ],
            tool_name="create_business_chart",
        )
    )
    by_key = {resource.resource_key: resource for resource in resources}

    chart = by_key["chart-spec"]
    rendition = by_key["chart-image"]
    assert chart.kind.value == "visual"
    assert chart.renderer.value == "chart"
    assert chart.media_type == "application/json"
    assert chart.metadata["interactive"] is False
    assert rendition.relation.value == "rendition"
    assert rendition.parent_key == "chart-spec"
    spec = json.loads(Path(chart.locator.path).read_text(encoding="utf-8"))
    assert "image_url" not in str(spec)
    assert str(tmp_path) not in str(spec)


def test_board_xml_and_screenshot_are_bound(tmp_path):
    xml = tmp_path / "board.drawio"
    screenshot = tmp_path / "board.png"
    xml.write_text("<mxfile/>")
    screenshot.write_bytes(b"png")
    resources = validate(
        board_product(
            xml_path=xml,
            artifact_id="board-1",
            screenshot_path=screenshot,
            tool_name="create_drawio_board",
        )
    )
    by_key = {resource.resource_key: resource for resource in resources}

    board = by_key["board-xml"]
    preview = by_key["board-preview"]
    assert board.renderer.value == "board"
    assert board.media_type == "application/xml"
    assert preview.parent_key == board.resource_key
    assert preview.relation.value == "preview"
    assert {resource.group_key for resource in resources} == {"board:board-1"}


def test_generated_office_file_and_pdf_preview_are_one_resource_group(tmp_path):
    document = tmp_path / "report.docx"
    preview = tmp_path / "report.pdf"
    document.write_bytes(b"docx")
    preview.write_bytes(b"pdf")

    resources = validate(
        generated_file_products(
            [document],
            tool_name="execute_python",
            preview_paths={str(document): str(preview)},
        )
    )

    assert len(resources) == 2
    primary, child = resources
    assert primary.resource_key == "primary:docx"
    assert primary.renderer.value == "docx"
    assert set(item.value for item in primary.capabilities) == {
        "preview",
        "download",
        "edit",
    }
    assert child.parent_key == primary.resource_key
    assert child.relation.value == "preview"
    assert child.renderer.value == "pdf"
    assert {resource.group_key for resource in resources} == {primary.group_key}


def test_generated_image_is_previewable_resource(tmp_path):
    image = tmp_path / "analysis.png"
    image.write_bytes(b"png")

    [resource] = validate(
        generated_file_products([image], tool_name="execute_python")
    )

    assert resource.renderer.value == "image"
    assert set(item.value for item in resource.capabilities) == {"preview", "download"}


@pytest.mark.asyncio
async def test_create_business_chart_publishes_visual_and_image_resources(tmp_path, monkeypatch):
    image = tmp_path / "generated-chart.png"
    image.write_bytes(b"png")
    monkeypatch.setattr(
        "app.tools.resource_declarations.get_data_registry", lambda: tmp_path
    )
    monkeypatch.setattr(
        "app.tools.visualization.create_business_chart.renderer.render_business_chart",
        lambda **_kwargs: {
            "visuals": [{
                "id": "generated-chart",
                "type": "pollutant_calendar",
                "title": "Generated chart",
                "local_path": str(image),
            }],
            "summary": "generated",
        },
    )

    result = await CreateBusinessChartTool().execute(
        chart_type="pollutant_calendar",
        title="Generated chart",
        data={"values": [{"date": "2026-05-01", "value": 18}]},
    )
    resources = validate(result["resources"])

    assert "image_url" not in result["visuals"][0]
    assert "url" not in result["visuals"][0]
    assert [resource.resource_key for resource in resources] == [
        "chart-spec", "chart-image"
    ]
    assert resources[0].kind.value == "visual"
    assert resources[1].renderer.value == "image"


def test_create_business_chart_loads_structured_object_from_file_payload():
    expected = {"labels": ["A", "B"], "values": [1, 2]}

    class Context:
        def get_data_payload(self, file_path):
            assert file_path == "/session/data/chart-input.json"
            return expected

    actual = CreateBusinessChartTool()._resolve_chart_data(
        data=None,
        file_path="/session/data/chart-input.json",
        context=Context(),
    )

    assert actual == expected


def test_business_chart_visuals_never_emit_legacy_image_url(tmp_path, monkeypatch):
    """图表契约：/api/image/{image_id} 已废弃，visuals/refs 只许回落地路径。

    见 backend/docs/chart-aliases.md 第 7 节。回归到这里即说明有工具又把
    缓存 URL 塞回了模型可见字段。
    """
    image = tmp_path / "legacy-url-guard.png"
    image.write_bytes(b"png")

    class FakeCache:
        def save(self, *_args, **_kwargs):
            return {
                "image_id": "chart_1",
                "url": "/api/image/chart_1",
                "local_path": str(image),
                "size_kb": 1.0,
            }

    monkeypatch.setattr(
        "app.tools.visualization.create_business_chart.renderer.get_image_cache",
        lambda: FakeCache(),
    )
    from app.tools.visualization.create_business_chart.renderer import _cache_figure

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, ax = plt.subplots()
    ax.plot([1, 2], [3, 4], label="系列")
    try:
        visual = _cache_figure(fig, "chart_1", "保护用例")
    finally:
        plt.close(fig)

    assert visual["local_path"] == str(image)
    assert "image_url" not in visual
    assert "url" not in visual
    assert "/api/image/" not in json.dumps(visual, ensure_ascii=False)


def test_execute_python_visual_refs_never_emit_legacy_image_url(tmp_path):
    """execute_python 的 refs/visuals 同样不得携带 /api/image/ 地址。"""
    from app.tools.utility.execute_python_tool import ExecutePythonTool

    chart_file = tmp_path / "chart.png"
    chart_file.write_bytes(b"png")
    result = {
        "success": True,
        "data": {},
        "visuals": [{
            "id": "chart_1",
            "type": "image",
            "title": "图表",
            "image_url": "/api/image/chart_1",
            "data": {
                "url": "/api/image/chart_1",
                "local_path": str(chart_file),
                "source_file_path": str(chart_file),
            },
        }],
    }

    ExecutePythonTool()._attach_resume_context(result)

    assert "/api/image/" not in json.dumps(result.get("refs") or {}, ensure_ascii=False)
    assert result["refs"]["visuals"][0]["tool_path"] == str(chart_file)
