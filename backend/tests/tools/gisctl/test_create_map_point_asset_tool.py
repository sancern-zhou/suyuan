import asyncio

from app.agent.context.data_context_manager import DataContextManager
from app.agent.context.execution_context import ExecutionContext
from app.agent.memory.hybrid_manager import HybridMemoryManager
from app.agent.tool_adapter import call_llm_tool
from app.tools.gisctl.create_map_point_asset_tool import CreateMapPointAssetTool
from app.tools.gisctl.tool import execute_gisctl


def _make_context(tmp_path, monkeypatch, session_id="gis_point_asset") -> ExecutionContext:
    """Build an ExecutionContext over an isolated session data root."""
    from config.settings import settings

    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    memory = HybridMemoryManager("assistant", max_working_iterations=1)
    memory.session.session_dir = tmp_path / "sessions" / f"agent_session_{session_id}"
    memory.session.data_dir = memory.session.session_dir / "data"
    memory.session.data_dir.mkdir(parents=True, exist_ok=True)
    return ExecutionContext(session_id, 1, DataContextManager(memory))


def test_create_map_point_asset_registers_agent_selected_station(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    result = asyncio.run(
        CreateMapPointAssetTool().execute(
            context,
            name="PM2.5最高站点",
            records=[
                {
                    "station_name": "麓湖",
                    "station_code": "1010A",
                    "city": "广州",
                    "longitude": 113.2765,
                    "latitude": 23.1544,
                    "pm25": 88,
                    "rank_reason": "PM2.5最高",
                }
            ],
            layer_id="turn_pm25_top_station",
            color_by="pm25",
            turn_id="turn_pm25_top",
        )
    )

    assert result["success"] is True
    file_path = result["data"]["file_path"]
    assert file_path
    records = context.get_raw_data(file_path)
    assert records[0]["station_name"] == "麓湖"
    assert result["data"]["longitude_field"] == "longitude"
    assert result["data"]["latitude_field"] == "latitude"
    assert result["data"]["suggested_gisctl_commands"][0]["kind"] == "point-layer"
    assert result["data"]["suggested_gisctl_commands"][0]["file_path"] == file_path
    assert result["data"]["suggested_gisctl_commands"][1]["kind"] == "set-view"
    assert result["data"]["suggested_gisctl_commands"][1]["center"] == [113.2765, 23.1544]


def test_created_map_point_asset_can_drive_gisctl_layer_and_view(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    asset = asyncio.run(
        CreateMapPointAssetTool().execute(
            context,
            name="PM2.5最高站点",
            records=[
                {
                    "station_name": "麓湖",
                    "city": "广州",
                    "longitude": 113.2765,
                    "latitude": 23.1544,
                    "pm25": 88,
                }
            ],
            layer_id="turn_pm25_top_station",
            color_by="pm25",
        )
    )

    point_layer = execute_gisctl(asset["data"]["suggested_gisctl_commands"][0])
    set_view = execute_gisctl(asset["data"]["suggested_gisctl_commands"][1])

    assert point_layer["success"] is True
    assert point_layer["metadata"]["map_program"]["state"]["layers"][0]["id"] == "turn_pm25_top_station"
    assert set_view["success"] is True
    assert set_view["metadata"]["map_program"]["state"]["view"]["center"] == [113.2765, 23.1544]


def test_create_map_point_asset_rejects_records_without_coordinates(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    result = asyncio.run(
        CreateMapPointAssetTool().execute(
            context,
            name="无坐标站点",
            records=[{"station_name": "麓湖", "pm25": 88}],
        )
    )

    assert result["success"] is False
    assert result["metadata"]["error_code"] == "MAP_POINT_COORDINATES_REQUIRED"
    assert "resolve_station_geo" in result["metadata"]["suggested_next_tools"]


def test_create_map_point_asset_is_exposed_to_llm_adapter(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    result = asyncio.run(
        call_llm_tool(
            "create_map_point_asset",
            context=context,
            name="PM2.5最高站点",
            records=[
                {
                    "station_name": "麓湖",
                    "city": "广州",
                    "longitude": 113.2765,
                    "latitude": 23.1544,
                    "pm25": 88,
                }
            ],
            layer_id="turn_pm25_top_station",
            color_by="pm25",
        )
    )

    assert result["success"] is True
    assert result["data"]["file_path"]
