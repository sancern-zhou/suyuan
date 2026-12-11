"""API 查询时间窗限制的回归测试。

护栏在多源监测接口客户端层生效，覆盖所有走 VOCs / PM2.5 组分接口的问数工具。
"""

from __future__ import annotations

import importlib
import json
import logging

import pytest

from app.utils import query_window_limits as limits
from app.utils.query_window_limits import (
    check_query_window,
    normalize_granularity,
)
from app.tools.guangdong.component_query.particulate_api_client import ParticulateAPIClient
from app.tools.guangdong.component_query.vocs_api_client import VocApiClient


def _allows(start: str, end: str, granularity) -> bool:
    return check_query_window(start, end, granularity) is None


def test_hourly_window_allows_one_month_and_rejects_longer():
    assert _allows("2026-01-01 00:00:00", "2026-01-31 00:00:00", 1)
    assert not _allows("2026-01-01 00:00:00", "2026-02-02 00:00:00", 1)

    message = check_query_window("2026-01-01 00:00:00", "2026-04-01 00:00:00", "hour")
    assert "上限 31 天" in message
    assert "接口超时或拥堵" in message
    assert "长时间范围的细粒度全量取数量大、分析意义有限" in message
    assert "重点时段" in message
    assert "分段查询" in message
    # 报错把各粒度的上限一次给全，模型下一步就能选对粒度
    assert f"各粒度单次上限：{limits.describe_span_limits()}" in message
    assert "长时段改用更粗粒度" in message


def test_daily_window_allows_three_months_and_rejects_longer():
    assert _allows("2026-01-01 00:00:00", "2026-04-02 00:00:00", 2)
    assert not _allows("2026-01-01 00:00:00", "2026-04-10 00:00:00", 2)

    message = check_query_window("2026-01-01", "2026-07-01", "day")
    assert "上限 92 天" in message


def test_monthly_and_yearly_windows_have_coarse_limits():
    assert _allows("2024-01-01", "2024-12-31", 3)
    assert not _allows("2024-01-01", "2025-06-01", 3)
    assert _allows("2016-01-01", "2025-12-31", 5)


def test_unparseable_or_reversed_times_are_left_to_existing_validators():
    assert check_query_window("", "2026-01-01", 1) is None
    assert check_query_window("not-a-date", "2026-01-01", 1) is None
    assert check_query_window("2026-02-01", "2026-01-01", 1) is None


@pytest.mark.parametrize(
    "value,expected",
    [
        (0, "hour"),
        (1, "hour"),
        ("1", "hour"),
        ("hour", "hour"),
        ("小时", "hour"),
        (2, "day"),
        ("daily", "day"),
        (3, "month"),
        (5, "year"),
        ("unknown", "hour"),
    ],
)
def test_normalize_granularity(value, expected):
    assert normalize_granularity(value) == expected


def _bare_particulate_client() -> ParticulateAPIClient:
    client = object.__new__(ParticulateAPIClient)
    client.logger = logging.getLogger("test.particulate")
    client.ionic_endpoint = "/test/ionic"
    client.carbon_endpoint = "/test/carbon"
    client.recovery_endpoint = "/test/recovery"
    return client


def test_particulate_client_rejects_oversized_hourly_window_before_network():
    client = _bare_particulate_client()

    result = client.get_ionic_analysis(
        station="技师学院",
        code="1036b",
        start_time="2026-01-01 00:00:00",
        end_time="2026-04-01 00:00:00",
        time_type=1,
        data_type=0,
    )

    assert result["success"] is False
    assert result["error_code"] == "query_range_too_large"
    assert "水溶性离子查询" in result["error"]


def test_particulate_client_valid_window_reaches_api_layer():
    client = _bare_particulate_client()
    calls = []

    def fake_call_api(endpoint, payload):
        calls.append((endpoint, payload))
        return {"success": True, "api_response": {"ok": True}}

    client._call_api = fake_call_api

    result = client.get_carbon_components(
        station="技师学院",
        code="1036b",
        start_time="2026-10-01 00:00:00",
        end_time="2026-10-10 00:00:00",
        table_type=1,
    )

    assert result["success"] is True
    assert len(calls) == 1


def _bare_voc_client() -> VocApiClient:
    client = object.__new__(VocApiClient)
    client.logger = logging.getLogger("test.voc")
    client.voc_category_endpoint = "/test/voc-category"
    client.voc_species_endpoint = "/test/voc-species"
    client.ofp_timeseries_endpoint = "/test/ofp-timeseries"
    client.ofp_top10_endpoint = "/test/ofp-top10"
    return client


def test_voc_client_rejects_oversized_hourly_window_before_network():
    client = _bare_voc_client()

    result = client.get_voc_categories(
        station_code="1036b",
        start_time="2026-01-01 00:00:00",
        end_time="2026-04-01 00:00:00",
        table_type=1,
        data_type=0,
    )

    assert result["success"] is False
    assert result["error_code"] == "query_range_too_large"
    assert "VOCs 类别查询" in result["error"]


def test_voc_ofp_client_valid_window_reaches_api_layer():
    client = _bare_voc_client()
    calls = []

    def fake_get_json(endpoint, params, op):
        calls.append((endpoint, params, op))
        return {"success": True, "api_response": {"ok": True}}

    client._get_json = fake_get_json

    result = client.get_ofp_top10(
        station_code="1036b",
        start_time="2026-10-01 00:00:00",
        end_time="2026-10-10 00:00:00",
        table_type=1,
        data_type=0,
    )

    assert result["success"] is True
    assert len(calls) == 1


def test_generated_text_follows_the_limit_table(monkeypatch):
    """描述由上限表生成：改表即改文案，不会再出现描述与校验各写一版。"""
    monkeypatch.setitem(limits.MAX_SPAN_BY_GRANULARITY, "day", limits.timedelta(days=120))
    assert "2日（单次≤120天）" in limits.describe_time_granularity()
    assert "日≤120天" in limits.describe_span_limits()
    assert limits.span_limit_label("day") == "日≤120天"
    assert "默认" in limits.describe_time_granularity(default_code=1)
    assert "默认" not in limits.describe_time_granularity(default_code=None)


def test_span_rule_distinguishes_hourly_only_tools():
    """只有小时粒度有数值的工具不能被引导去改用粗粒度，只能分段。"""
    assert "更粗粒度" in limits.describe_span_rule()
    hourly = limits.describe_span_rule(hourly_only=True)
    assert "分段查询" in hourly
    assert f"不超过 {limits.MAX_SPAN_BY_GRANULARITY['hour'].days} 天" in hourly
    assert "更粗粒度" not in hourly


def _granularity_options() -> str:
    """生成说明里“1小时（默认，单次≤31天），2日（…）…”这一段。"""
    return limits.describe_time_granularity().split("：", 1)[1]


# (模块, 类, 上限在 schema 里的形态)：full=各粒度逐项列出；hour=只有小时上限；line=一行速查
# 组分工具 2026-12-11 迁入 tools/guangdong/component_query/：接口与站点表都是
# 广东超站专用，不再放共享路径。跨项目复用时须先提炼为可配置实现。
COMPONENT_TOOLS = [
    ("app.tools.guangdong.component_query.get_vocs_data.tool_api", "GetVOCsDataTool", "full"),
    ("app.tools.guangdong.component_query.get_pm25_ionic.tool", "GetPM25IonicTool", "full"),
    ("app.tools.guangdong.component_query.get_pm25_carbon.tool", "GetPM25CarbonTool", "full"),
    ("app.tools.guangdong.component_query.get_pm25_crustal.tool", "GetPM25CrustalTool", "hour"),
]


@pytest.mark.parametrize("module_name, class_name, shape", COMPONENT_TOOLS)
def test_shared_component_tool_schemas_carry_the_span_limits(module_name, class_name, shape):
    """调用前就能看到上限。

    历史轨迹里模型多次在调用前不知道上限（如按月粒度请求约 11 年），超限被拒后才
    收窄重试；描述曾与校验各写一版而漂移。
    """
    tool = importlib.import_module(module_name).__dict__[class_name]()
    schema = json.dumps(tool.get_function_schema(), ensure_ascii=False)
    if shape == "full":
        assert _granularity_options() in schema
    elif shape == "hour":
        assert limits.span_limit_label("hour") in schema
    else:
        assert limits.describe_span_limits() in schema
    # 描述里带跨度纪律：细粒度不做长时间全量拉取
    assert "全量拉取" in schema or "wholesale" in schema
