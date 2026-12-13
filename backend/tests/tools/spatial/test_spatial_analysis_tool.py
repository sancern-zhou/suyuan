from __future__ import annotations

import asyncio

from app.agent.context.data_context_manager import DataContextManager
from app.agent.context.execution_context import ExecutionContext
from app.agent.memory.hybrid_manager import HybridMemoryManager
from app.agent.tool_adapter import call_llm_tool
from app.tools.spatial.spatial_analysis.tool import SpatialAnalysisTool


def _make_context(tmp_path, monkeypatch, session_id="spatial_analysis") -> ExecutionContext:
    from config.settings import settings

    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    memory = HybridMemoryManager("assistant", max_working_iterations=1)
    memory.session.session_dir = tmp_path / "sessions" / f"agent_session_{session_id}"
    memory.session.data_dir = memory.session.session_dir / "data"
    memory.session.data_dir.mkdir(parents=True, exist_ok=True)
    return ExecutionContext(session_id, 1, DataContextManager(memory))


def _seed_pollution_sources(context: ExecutionContext) -> str:
    return context.save_data(
        [
            {
                "source_name": "近距离企业",
                "industry_type": "涂装",
                "longitude": 113.215,
                "latitude": 23.392,
            },
            {
                "source_name": "远距离企业",
                "industry_type": "化工",
                "longitude": 113.31,
                "latitude": 23.49,
            },
        ],
        schema="pollution_source_asset",
        metadata={
            "name": "污染源点位",
            "map_capabilities": {"geometry": "point", "lon_field": "longitude", "lat_field": "latitude"},
        },
    )


def test_spatial_analysis_executes_buffer_intersect_and_aggregate(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    sources_path = _seed_pollution_sources(context)

    result = asyncio.run(
        SpatialAnalysisTool().execute(
            context,
            spec={
                "version": "spatial-spec.v1",
                "intent": "查询花都师范站 3km 范围内污染源并按行业统计",
                "inputs": {
                    "station": {
                        "type": "inline-feature",
                        "geometry": {"type": "Point", "coordinates": [113.2146, 23.3917]},
                        "properties": {"name": "花都师范"},
                    },
                    "pollution_sources": {
                        "type": "data-asset",
                        "file_path": sources_path,
                        "geometry": {"lon": "longitude", "lat": "latitude"},
                    },
                },
                "steps": [
                    {
                        "id": "station_buffer",
                        "op": "buffer",
                        "input": "station",
                        "distance": 3000,
                        "unit": "m",
                    },
                    {
                        "id": "sources_in_buffer",
                        "op": "intersect",
                        "left": "pollution_sources",
                        "right": "station_buffer",
                    },
                    {
                        "id": "summary",
                        "op": "aggregate",
                        "input": "sources_in_buffer",
                        "group_by": ["industry_type"],
                        "metrics": [{"func": "count", "as": "count"}],
                    },
                ],
                "outputs": [
                    {"id": "station_buffer", "as": "map-layer", "asset_schema": "spatial_polygon_asset"},
                    {"id": "sources_in_buffer", "as": "map-layer", "asset_schema": "spatial_point_asset"},
                    {"id": "summary", "as": "table", "asset_schema": "analysis_table_asset"},
                ],
            }
        )
    )

    assert result["success"] is True
    outputs = {item["id"]: item for item in result["data"]["outputs"]}
    assert outputs["station_buffer"]["record_count"] == 1
    assert outputs["sources_in_buffer"]["record_count"] == 1
    assert outputs["summary"]["record_count"] == 1

    point_records = context.get_raw_data(outputs["sources_in_buffer"]["file_path"])
    assert point_records[0]["source_name"] == "近距离企业"
    summary_records = context.get_raw_data(outputs["summary"]["file_path"])
    assert summary_records == [{"industry_type": "涂装", "count": 1}]


def test_spatial_analysis_rejects_unknown_operation(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    result = asyncio.run(
        SpatialAnalysisTool().execute(
            context,
            spec={
                "version": "spatial-spec.v1",
                "inputs": {},
                "steps": [{"id": "bad_step", "op": "unknown"}],
                "outputs": [],
            }
        )
    )

    assert result["success"] is False
    assert result["metadata"]["error_code"] == "SPATIAL_SPEC_UNSUPPORTED_OP"
    assert result["metadata"]["step_id"] == "bad_step"


def test_spatial_analysis_accepts_agent_output_object_for_buffer_layer(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    result = asyncio.run(
        SpatialAnalysisTool().execute(
            context,
            spec={
                "version": "spatial-spec.v1",
                "inputs": {
                    "station": {
                        "type": "inline-feature",
                        "geometry": {"type": "Point", "coordinates": [113.2146, 23.3917]},
                        "properties": {"name": "花都师范"},
                    }
                },
                "steps": [
                    {
                        "id": "buffer_3km",
                        "op": "buffer",
                        "input": "station",
                        "distance": 3000,
                        "unit": "meter",
                    }
                ],
                "outputs": {
                    "buffer_layer": {
                        "type": "layer",
                        "from_step": "buffer_3km",
                        "name": "花都师范3km缓冲区",
                    }
                },
            }
        )
    )

    assert result["success"] is True
    output = result["data"]["outputs"][0]
    assert output["id"] == "buffer_layer"
    assert output["asset_schema"] == "spatial_polygon_asset"
    records = context.get_raw_data(output["file_path"])
    assert records[0]["geometry"]["type"] == "Polygon"
    assert records[0]["name"] == "花都师范"


def test_spatial_analysis_infers_point_fields_from_data_asset(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    station_path = context.save_data(
        [
            {
                "station_name": "花都师范",
                "longitude": 113.2146,
                "latitude": 23.3917,
            }
        ],
        schema="map_point_asset",
        metadata={
            "name": "站点点位",
            "asset_type": "map_point_asset",
            "map_capabilities": {"geometry": "point", "lon_field": "longitude", "lat_field": "latitude"},
        },
    )

    result = asyncio.run(
        SpatialAnalysisTool().execute(
            context,
            spec={
                "version": "spatial-spec.v1",
                "inputs": {
                    "point": {
                        "type": "data-asset",
                        "file_path": station_path,
                    }
                },
                "steps": [
                    {"id": "buffer_3km", "op": "buffer", "input": "point", "distance": 3000, "unit": "meter"}
                ],
                "outputs": {
                    "buffer_layer": {"type": "layer", "from_step": "buffer_3km", "name": "花都师范3km缓冲区"}
                },
            }
        )
    )

    assert result["success"] is True
    output = result["data"]["outputs"][0]
    assert output["asset_schema"] == "spatial_polygon_asset"
    records = context.get_raw_data(output["file_path"])
    assert records[0]["geometry"]["type"] == "Polygon"
    assert records[0]["buffer_center"] == [113.2146, 23.3917]


def test_spatial_analysis_accepts_actual_agent_polygon_layer_spec_variant(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    result = asyncio.run(
        SpatialAnalysisTool().execute(
            context,
            spec={
                "inputs": [
                    {
                        "name": "huadu_station",
                        "type": "inline-feature",
                        "geometry": {"type": "Point", "coordinates": [113.2146, 23.3917]},
                        "properties": {"station_name": "花都师范", "station_code": "1007A"},
                    }
                ],
                "steps": [
                    {
                        "name": "buffer_3km",
                        "op": "buffer",
                        "input": "huadu_station",
                        "params": {"distance": 3000, "units": "meters"},
                    }
                ],
                "outputs": [
                    {
                        "name": "buffer_layer",
                        "type": "polygon-layer",
                        "from": "buffer_3km",
                    }
                ],
            }
        )
    )

    assert result["success"] is True
    output = result["data"]["outputs"][0]
    assert output["id"] == "buffer_layer"
    assert output["as"] == "map-layer"
    assert output["asset_schema"] == "spatial_polygon_asset"
    records = context.get_raw_data(output["file_path"])
    assert records[0]["geometry"]["type"] == "Polygon"
    assert records[0]["station_name"] == "花都师范"
    assert records[0]["buffer_distance_m"] == 3000


def test_spatial_analysis_is_exposed_to_llm_adapter(tmp_path, monkeypatch):
    context = _make_context(tmp_path, monkeypatch)
    result = asyncio.run(
        call_llm_tool(
            "spatial_analysis",
            context=context,
            spec={
                "version": "spatial-spec.v1",
                "inputs": {
                    "station": {
                        "type": "inline-feature",
                        "geometry": {"type": "Point", "coordinates": [113.2146, 23.3917]},
                    }
                },
                "steps": [
                    {"id": "station_buffer", "op": "buffer", "input": "station", "distance": 1000, "unit": "m"}
                ],
                "outputs": [{"id": "station_buffer", "as": "map-layer", "asset_schema": "spatial_polygon_asset"}],
            },
        )
    )

    assert result["success"] is True
    assert result["data"]["outputs"][0]["file_path"]
