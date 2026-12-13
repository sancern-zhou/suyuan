from app.agent.context.data_context_manager import DataContextManager
from app.agent.context.execution_context import ExecutionContext
from app.agent.memory.hybrid_manager import HybridMemoryManager
from app.tools.spatial.spatial_interpolation import engine
from app.tools.spatial.spatial_interpolation.tool import (
    SPATIAL_INTERPOLATION_GUIDE_PATH,
    SpatialInterpolationTool,
)
from app.utils.path_config import PROJECT_ROOT


def _read_guide() -> str:
    return (PROJECT_ROOT / SPATIAL_INTERPOLATION_GUIDE_PATH).read_text(encoding="utf-8")


def test_spatial_interpolation_schema_points_to_required_guide():
    tool = SpatialInterpolationTool()
    schema_text = str(tool.get_function_schema())

    assert SPATIAL_INTERPOLATION_GUIDE_PATH in tool.description
    assert SPATIAL_INTERPOLATION_GUIDE_PATH in schema_text
    assert "read_file" in schema_text
    assert "visual_interaction" in schema_text
    assert "wait_map_program_receipt" in schema_text


def test_spatial_interpolation_guide_documents_map_layer_closure():
    guide_text = _read_guide()

    assert "spatial_interpolation" in guide_text
    assert "visual_interaction" in guide_text
    assert "line-layer" in guide_text
    assert "wait_map_program_receipt" in guide_text
    assert "不得" in guide_text


def test_spatial_interpolation_guide_documents_session_file_path_chain():
    guide_text = _read_guide()

    assert "不得手工构造" in guide_text
    assert "execute_python" in guide_text
    assert "会话数据文件" in guide_text
    assert "file_path" in guide_text
    assert "surface.file_path" in guide_text


def _make_context(tmp_path, monkeypatch, session_id="spatial_interp") -> ExecutionContext:
    from config.settings import settings

    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    memory = HybridMemoryManager("assistant", max_working_iterations=1)
    memory.session.session_dir = tmp_path / "sessions" / f"agent_session_{session_id}"
    memory.session.data_dir = memory.session.session_dir / "data"
    memory.session.data_dir.mkdir(parents=True, exist_ok=True)
    return ExecutionContext(session_id, 1, DataContextManager(memory))


def _seed_concentration_points(context: ExecutionContext) -> str:
    return context.save_data(
        [
            {"station": "A", "longitude": 113.00, "latitude": 23.00, "pm25": 20.0},
            {"station": "B", "longitude": 113.04, "latitude": 23.00, "pm25": 35.0},
            {"station": "C", "longitude": 113.00, "latitude": 23.04, "pm25": 45.0},
            {"station": "D", "longitude": 113.04, "latitude": 23.04, "pm25": 60.0},
            {"station": "E", "longitude": 113.02, "latitude": 23.02, "pm25": 50.0},
        ],
        schema="station_concentration_asset",
        metadata={
            "name": "测试点位浓度",
            "map_capabilities": {
                "geometry": "point",
                "lon_field": "longitude",
                "lat_field": "latitude",
            },
        },
    )


def _execute_interpolation(context: ExecutionContext, file_path: str, **overrides):
    spec = {
        "file_path": file_path,
        "lon": "longitude",
        "lat": "latitude",
        "value": "pm25",
        "pollutant": "PM2.5",
        "unit": "ug/m3",
        "method": "idw",
    }
    spec.update(overrides)
    return engine.execute_interpolation(spec, context)


def test_idw_interpolation_registers_grid_and_contour_outputs(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    file_path = _seed_concentration_points(context)

    result = _execute_interpolation(context, file_path, grid_size=20, contour_levels=6)

    assert result["success"] is True
    assert result["metadata"]["method_applied"] == "idw"
    outputs = {item["id"]: item for item in result["data"]["outputs"]}
    assert outputs["grid"]["record_count"] == 400
    assert outputs["surface"]["record_count"] == 361
    assert outputs["contours"]["record_count"] > 0
    assert result["visuals"] == []

    grid_records = context.get_raw_data(outputs["grid"]["file_path"])
    assert {"longitude", "latitude", "value"}.issubset(grid_records[0])
    assert min(record["value"] for record in grid_records) >= 20.0
    assert max(record["value"] for record in grid_records) <= 60.0

    surface_records = context.get_raw_data(outputs["surface"]["file_path"])
    assert surface_records[0]["geometry"]["type"] == "Polygon"
    assert {"value", "fill_color", "fill_opacity"}.issubset(surface_records[0])

    contour_records = context.get_raw_data(outputs["contours"]["file_path"])
    assert contour_records[0]["geometry"]["type"] == "LineString"
    assert "level" in contour_records[0]


def test_kriging_without_pykrige_reports_dependency_error_without_fallback(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    file_path = _seed_concentration_points(context)
    monkeypatch.setattr(engine, "HAS_PYKRIGE", False)

    result = _execute_interpolation(context, file_path, method="kriging", allow_fallback=False)

    assert result["success"] is False
    assert result["metadata"]["error_code"] == "SPATIAL_DEPENDENCY_MISSING"
    assert "PyKrige" in result["summary"]


def test_kriging_with_fallback_uses_idw_and_records_warning(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    file_path = _seed_concentration_points(context)
    monkeypatch.setattr(engine, "HAS_PYKRIGE", False)

    result = _execute_interpolation(
        context, file_path, method="kriging", allow_fallback=True, grid_size=12
    )

    assert result["success"] is True
    assert result["metadata"]["method_requested"] == "kriging"
    assert result["metadata"]["method_applied"] == "idw"
    assert any(warning["code"] == "SPATIAL_INTERPOLATION_FALLBACK" for warning in result["metadata"]["warnings"])


def test_interpolation_result_never_returns_static_image_visuals(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    file_path = _seed_concentration_points(context)

    result = _execute_interpolation(context, file_path, include_static_image=True)

    assert result["success"] is True
    assert result["visuals"] == []
    assert "image_url" not in str(result)
