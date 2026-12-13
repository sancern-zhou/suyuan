"""Guangdong-owned standard report tool import and registration guards."""

import inspect
from pathlib import Path

import pytest

from app.tools.guangdong.city_standard_report import (
    QueryCityStandardReportTool,
    QueryCityStandardYoyReportTool,
    execute_query_city_standard_report,
    execute_query_city_standard_yoy_report,
)
from app.tools.guangdong.station_standard_report import (
    QueryStationStandardReportTool,
    QueryStationStandardYoyReportTool,
    execute_query_station_standard_report,
    execute_query_station_standard_yoy_report,
)

BACKEND_ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("tool_class", "public_name"),
    [
        (QueryCityStandardReportTool, "query_city_standard_report"),
        (QueryCityStandardYoyReportTool, "query_city_standard_yoy_report"),
        (QueryStationStandardReportTool, "query_station_standard_report"),
        (QueryStationStandardYoyReportTool, "query_station_standard_yoy_report"),
    ],
)
def test_standard_report_tool_public_names(tool_class, public_name):
    tool = tool_class()

    assert tool.name == public_name
    assert tool.function_schema["name"] == public_name


def test_standard_report_execute_functions_are_importable():
    assert inspect.iscoroutinefunction(execute_query_city_standard_report)
    assert inspect.iscoroutinefunction(execute_query_city_standard_yoy_report)
    assert callable(execute_query_station_standard_report)
    assert callable(execute_query_station_standard_yoy_report)


def test_registration_uses_only_guangdong_standard_report_packages():
    source = (BACKEND_ROOT.parent / "projects/guangdong/backend/tools/__init__.py").read_text(encoding="utf-8")

    for package in ("city_standard_report", "station_standard_report"):
        new_import = f"from app.tools.guangdong.{package}.tool import ("
        old_import = f"app.tools.query.query_{package}"
        assert source.count(new_import) == 1
        assert old_import not in source

    for tool_class in (
        "QueryCityStandardReportTool",
        "QueryCityStandardYoyReportTool",
        "QueryStationStandardReportTool",
        "QueryStationStandardYoyReportTool",
    ):
        registration = f"registry.register({tool_class}(), priority=47)"
        assert source.count(registration) == 1


def test_consultation_uses_guangdong_city_standard_report_package():
    source = (BACKEND_ROOT.parent / "projects/default/backend/fetchers/consultation.py").read_text(
        encoding="utf-8"
    )

    assert source.count("from app.tools.guangdong.city_standard_report.tool import") == 3
    assert "app.tools.query.query_city_standard_report" not in source


def test_city_standard_report_schema_owns_query_policy_text():
    source = (
        BACKEND_ROOT / "app/tools/guangdong/city_standard_report/tool.py"
    ).read_text(encoding="utf-8")

    assert "综合指数、达标/超标天数、污染物统计浓度、首要污染物、排名" in source
    assert "ns_type=2 表示新国标；ns_type=1 表示旧国标" in source
