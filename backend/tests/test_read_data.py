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
    secret = tmp_path / ".env.json"
    secret.write_text('{"a": 1}', encoding="utf8")
    assert not (await tool.execute(ctx, str(secret)))["success"]
    ctx.available_file_paths.append(str(path))
    result = await tool.execute(ctx, str(path), where={"site": "B"}, select=["value"], offset=1, limit=2)
    assert result["data"] == [{"value": "3"}, {"value": "5"}]
    assert result["metadata"]["next_offset"] == 3
    assert (await tool.execute(ctx, str(path), where={"site": "X"}))["status"] == "empty"
    assert not (await tool.execute(ctx, str(path), select=["missing"]))["success"]


@pytest.mark.asyncio
async def test_data_registry_file_needs_no_session_authorization(tmp_path, monkeypatch):
    """数据注册表等只读根下的文件与 read_file 同一边界，无需会话授权即可查看。"""
    from app.utils import path_config

    path = tmp_path / "sources.json"
    path.write_text(json.dumps({"data": [{"a": 1}]}), encoding="utf8")
    monkeypatch.setattr(path_config, "agent_content_read_roots", lambda: [tmp_path])
    ctx = SimpleNamespace(session_id="test", available_file_paths=[])
    result = await ReadDataTool().execute(ctx, str(path))
    assert result["success"] and result["data"] == [{"a": 1}]


@pytest.mark.asyncio
async def test_nested_json_path(tmp_path):
    path = tmp_path / "monitoring.json"
    payload = {
        "data": {
            "station_5minute": {"data": [
                {"timePoint": "2026-12-26T10:35:00", "so2": 5},
                {"timePoint": "2026-12-26T10:40:00", "so2": 7},
            ]},
            "station_hour": {"data": []},
        }
    }
    path.write_text(json.dumps(payload), encoding="utf8")
    ctx = SimpleNamespace(session_id="test", available_file_paths=[str(path)])
    tool = ReadDataTool()
    result = await tool.execute(ctx, str(path), path="data.station_5minute.data", where={"so2": 7})
    assert result["success"] and result["data"] == [{"timePoint": "2026-12-26T10:40:00", "so2": 7}]
    indexed = await tool.execute(ctx, str(path), path="data.station_5minute.data.0")
    assert indexed["success"] and indexed["data"][0]["so2"] == 5
    bad = await tool.execute(ctx, str(path), path="data.nope")
    assert not bad["success"] and "path 不存在" in bad["error"]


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
    """read_data 归宿主模式白名单（2026-12-17 起，compute 清单已不得声明）。"""
    from pathlib import Path
    import yaml
    manifests = Path(__file__).resolve().parents[1] / "app/agent/plugins/manifests"
    owners = []
    for path in manifests.glob("*.yaml"):
        plugin = yaml.safe_load(path.read_text(encoding="utf8"))
        for group in ("resident", "deferred"):
            if "read_data" in plugin["tools"].get(group, []):
                owners.append((plugin["id"], group))
    assert owners == []
