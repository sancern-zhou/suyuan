import json
from types import SimpleNamespace

import pytest

from app.tools.utility.read_data_tool import ReadDataTool


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", [".json", ".csv"])
async def test_authorized_page(tmp_path, suffix):
    path = tmp_path / ("data" + suffix)
    rows = [{"site": "AB"[i % 2], "value": str(i)} for i in range(40)]
    path.write_text(json.dumps(rows) if suffix == ".json" else chr(10).join(
        ["site,value"] + [r["site"] + "," + r["value"] for r in rows]), encoding="utf8")
    ctx = SimpleNamespace(session_id="test", available_file_paths=[])
    tool = ReadDataTool()
    assert not (await tool.execute(ctx, str(path)))["success"]
    ctx.available_file_paths.append(str(path))
    result = await tool.execute(ctx, str(path), where={"site": "B"}, select=["value"], offset=1, limit=2)
    assert result["data"] == [{"value": "3"}, {"value": "5"}]
    assert result["metadata"]["next_offset"] == 3
    assert (await tool.execute(ctx, str(path), where={"site": "X"}))["status"] == "empty"
    assert not (await tool.execute(ctx, str(path), select=["missing"]))["success"]


def test_python_archive_is_a_source(tmp_path, monkeypatch):
    from app.tools.utility.execute_python_tool import _externalize_output
    from app.agent.context import data_files
    from app.utils.path_config import resolve_agent_path
    monkeypatch.setattr(data_files, "get_data_root", lambda: tmp_path)
    def save(value, name, file_format):
        path = tmp_path / (name + "." + file_format)
        path.write_text(value, encoding="utf8")
        return str(path)
    session = SimpleNamespace(save_data_to_file=save)
    ctx = SimpleNamespace(data_manager=SimpleNamespace(memory=SimpleNamespace(session=session)))
    output = "a" * 30000 + "END"
    result = {"success": True, "data": {"output": output}, "stdout": output[:2000]}
    _externalize_output(ctx, result, output, "execute_python")
    assert result["resources"][0]["role"] == "source"
    assert resolve_agent_path(result["data"]["output_file_path"]).read_text(encoding="utf8") == output
    assert len(result["data"]["output"]) < 4000 and "stdout" not in result


def test_compute_is_only_owner_of_read_data():
    from pathlib import Path
    import yaml
    manifests = Path(__file__).resolve().parents[1] / "app/agent/plugins/manifests"
    owners = []
    for path in manifests.glob("*.yaml"):
        plugin = yaml.safe_load(path.read_text(encoding="utf8"))
        for group in ("resident", "deferred"):
            if "read_data" in plugin["tools"].get(group, []):
                owners.append((plugin["id"], group))
    assert owners == [("compute", "deferred")]


def test_read_data_only_on_data_oriented_mode_whitelists(monkeypatch):
    from app.agent.prompts.tool_registry import get_tools_by_mode
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "default")
    expected = {
        "office",
        "ppt",
        "expert",
        "expert_meteorology",
        "expert_analysis",
        "query",
        "query_monitoring",
        "query_forecast",
        "query_monitoring_station",
        "query_monitoring_city",
        "report",
        "ops",
    }
    excluded = {
        "knowledge",
        "board",
        "graph",
        "enforcement_exam",
        "memory_consolidator",
        "deliberation_meteorology",
        "deliberation_monitoring",
        "deliberation_chemistry",
        "deliberation_reviewer",
    }
    for mode in expected:
        assert "read_data" in get_tools_by_mode(mode), mode
    for mode in excluded:
        assert "read_data" not in get_tools_by_mode(mode), mode
