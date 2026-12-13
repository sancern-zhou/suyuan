import asyncio
import json

from app.agent.tool_adapter import call_llm_tool
from app.tools.gisctl.tool import execute_gisctl


def _write_session_file(tmp_path, monkeypatch, records, filename="layer_source.json") -> str:
    """Seed a session data file under an isolated data root and return its absolute path."""
    from config.settings import settings

    data_root = tmp_path / "data_registry"
    data_root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "data_registry_dir", str(data_root))

    file_path = data_root / filename
    file_path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    return str(file_path)


def test_execute_gisctl_map_spec_point_layer(tmp_path, monkeypatch):
    file_path = _write_session_file(
        tmp_path,
        monkeypatch,
        [
            {
                "station_name": "测试站点",
                "city": "广州",
                "longitude": 113.2644,
                "latitude": 23.1291,
                "pm25": 38,
            }
        ],
    )

    result = execute_gisctl(
        {
            "family": "map-spec",
            "action": "create",
            "kind": "point-layer",
            "file_path": file_path,
            "layer_id": "turn_12_pm25_high",
            "name": "PM2.5 high stations",
            "lon": "longitude",
            "lat": "latitude",
            "color_by": "pm25",
            "breaks": [35, 75, 115],
            "colors": ["#facc15", "#fb923c", "#ef4444"],
        }
    )

    assert result["success"] is True
    assert result["status"] == "success"
    assert result["metadata"]["schema_version"] == "gisctl.v1"
    assert result["metadata"]["generator"] == "visual_interaction"
    assert result["data"]["command"] == "map-spec create point-layer"
    assert result["data"]["map_program"] == result["metadata"]["map_program"]
    assert result["metadata"]["map_program"]["state"]["layers"][0]["id"] == "turn_12_pm25_high"


def test_execute_gisctl_rejects_missing_point_layer_file_path():
    result = execute_gisctl(
        {
            "family": "map-spec",
            "action": "create",
            "kind": "point-layer",
            "file_path": "sessions/agent_session_demo/data/gd_stations.json",
            "layer_id": "stations",
            "name": "站点图层",
            "lon": "longitude",
            "lat": "latitude",
        }
    )

    assert result["success"] is False
    assert result["status"] == "failed"
    assert result["data"]["map_program"] is None
    assert result["metadata"]["error_code"] == "MAP_DATA_ASSET_NOT_FOUND"
    assert result["metadata"]["suggested_next_tool"] == "resolve_map_data_asset"


def test_execute_gisctl_map_spec_set_view():
    result = execute_gisctl(
        {
            "family": "map-spec",
            "action": "create",
            "kind": "set-view",
            "center": [113.2644, 23.1291],
            "zoom": 10,
            "name": "广州",
        }
    )

    assert result["success"] is True
    assert result["status"] == "success"
    assert result["data"]["map_program"] == result["metadata"]["map_program"]
    assert result["metadata"]["map_program"]["state"]["view"]["center"] == [113.2644, 23.1291]
    assert result["metadata"]["map_program"]["state"]["view"]["zoom"] == 10
    assert result["metadata"]["map_program"]["state"]["layers"] == []


def test_execute_gisctl_map_spec_dashboard_layer_visibility():
    result = execute_gisctl(
        {
            "family": "map-spec",
            "action": "create",
            "kind": "dashboard-layer",
            "layer_id": "stations",
            "name": "站点",
            "visible": True,
        }
    )

    assert result["success"] is True
    assert result["status"] == "success"
    program = result["metadata"]["map_program"]
    assert program["type"] == "map_program"
    assert program["state"]["layers"] == []
    assert program["state"]["dashboard_layers"] == [{"id": "stations", "visible": True}]
    assert result["data"]["map_program"] == program


def test_execute_gisctl_map_spec_polygon_layer(tmp_path, monkeypatch):
    file_path = _write_session_file(
        tmp_path,
        monkeypatch,
        [
            {
                "name": "花都师范 3km 缓冲区",
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [113.2, 23.1],
                        [113.3, 23.1],
                        [113.3, 23.2],
                        [113.2, 23.1],
                    ]],
                },
            }
        ],
        filename="buffer_polygon.json",
    )

    result = execute_gisctl(
        {
            "family": "map-spec",
            "action": "create",
            "kind": "polygon-layer",
            "file_path": file_path,
            "layer_id": "huadu_buffer_3km",
            "name": "花都师范 3km 缓冲区",
            "fill_color": "#2f80ed",
            "fill_opacity": 0.18,
            "stroke_color": "#1f5fbf",
            "stroke_weight": 2,
        }
    )

    assert result["success"] is True
    program = result["metadata"]["map_program"]
    layer = program["state"]["layers"][0]
    assert layer["id"] == "huadu_buffer_3km"
    assert layer["layer_type"] == "polygon"
    assert layer["geometry"]["type"] == "geojson"
    assert layer["style"]["fill_color"] == "#2f80ed"
    assert layer["style"]["fill_opacity"] == 0.18


def test_execute_gisctl_map_spec_line_layer_for_interpolation_contours(tmp_path, monkeypatch):
    file_path = _write_session_file(
        tmp_path,
        monkeypatch,
        [
            {
                "level": 35.0,
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [113.0, 23.0],
                        [113.01, 23.01],
                        [113.02, 23.0],
                    ],
                },
            }
        ],
        filename="pm25_contours.json",
    )

    result = execute_gisctl(
        {
            "family": "map-spec",
            "action": "create",
            "kind": "line-layer",
            "file_path": file_path,
            "layer_id": "pm25_interpolation_contours",
            "name": "PM2.5 插值等值线",
            "stroke_color": "#d7191c",
            "stroke_weight": 2,
            "fit_bounds": True,
        }
    )

    assert result["success"] is True
    program = result["metadata"]["map_program"]
    layer = program["state"]["layers"][0]
    assert layer["id"] == "pm25_interpolation_contours"
    assert layer["layer_type"] == "line"
    assert layer["geometry"]["type"] == "geojson"
    assert layer["style"]["stroke_color"] == "#d7191c"
    assert layer["style"]["stroke_weight"] == 2


def test_execute_gisctl_map_spec_interpolation_layer_for_surface_asset(tmp_path, monkeypatch):
    file_path = _write_session_file(
        tmp_path,
        monkeypatch,
        [
            {
                "value": 35.0,
                "fill_color": "#fee08b",
                "fill_opacity": 0.58,
                "geometry": {
                    "type": "Polygon",
                    "coordinates": [[
                        [113.0, 23.0],
                        [113.01, 23.0],
                        [113.01, 23.01],
                        [113.0, 23.01],
                        [113.0, 23.0],
                    ]],
                },
            }
        ],
        filename="pm25_surface.json",
    )

    result = execute_gisctl(
        {
            "family": "map-spec",
            "action": "create",
            "kind": "interpolation-layer",
            "file_path": file_path,
            "layer_id": "pm25_interpolation_surface",
            "name": "PM2.5 插值渲染",
            "fit_bounds": True,
        }
    )

    assert result["success"] is True
    assert result["data"]["command"] == "map-spec create interpolation-layer"
    layer = result["metadata"]["map_program"]["state"]["layers"][0]
    assert layer["id"] == "pm25_interpolation_surface"
    assert layer["layer_type"] == "polygon"
    assert layer["style"]["type"] == "interpolation_surface"
    assert layer["style"]["feature_fill_color_field"] == "fill_color"
    assert layer["interactions"]["popup_fields"] == ["value", "level", "name"]


def test_execute_gisctl_map_spec_set_view_resolves_target_place():
    result = execute_gisctl(
        {
            "family": "map-spec",
            "action": "create",
            "kind": "set-view",
            "target": "佛山",
            "name": "佛山",
        }
    )

    assert result["success"] is True
    assert result["metadata"]["map_program"]["state"]["view"]["center"] == [113.1214, 23.0219]
    assert result["metadata"]["map_program"]["state"]["view"]["zoom"] == 10


def test_gisctl_adapter_preserves_map_program_metadata():
    result = asyncio.run(
        call_llm_tool(
            "visual_interaction",
            command={
                "family": "map-spec",
                "action": "create",
                "kind": "set-view",
                "target": "东莞",
                "name": "东莞",
            },
        )
    )

    assert result["success"] is True
    assert result["status"] == "success"
    assert result["metadata"]["generator"] == "visual_interaction"
    assert result["metadata"]["map_program"]["type"] == "map_program"
    assert result["metadata"]["map_program"]["state"]["view"]["center"] == [113.7518, 23.0205]
    assert result["data"]["map_program"] == result["metadata"]["map_program"]
