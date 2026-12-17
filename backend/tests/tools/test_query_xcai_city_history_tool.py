"""query_xcai_city_history 的阻断城市规则（配置驱动）。

规则来自 projects/<id>/project.yaml 的 backend.tool_options（许昌项目用它屏蔽
许昌市）。共享工具代码不写死任何项目地名，因此测试显式注入配置来验证机制，
不依赖当前部署项目是否配置了该规则。
"""

import asyncio

import pytest

from app.tools.query.query_xcai_city_history import tool as xcai_tool
from app.tools.query.query_xcai_city_history.tool import (
    QueryXcAiCityHistoryTool,
    find_blocked_cities,
)


BLOCKED = frozenset({"许昌", "许昌市"})
GUIDANCE = "该城市不支持本通道，请改用 query_airdata_platform。"


@pytest.fixture(autouse=True)
def _inject_block_rule(monkeypatch):
    """注入许昌阻断规则（等价于 projects/xuchang 的 tool_options 配置）。"""
    monkeypatch.setattr(xcai_tool, "_BLOCKED_CITY_NAMES", BLOCKED)
    monkeypatch.setattr(xcai_tool, "_BLOCKED_GUIDANCE", GUIDANCE)


def test_find_blocked_cities_matches_short_and_full_names():
    assert find_blocked_cities(["许昌", "广州市"]) == ["许昌", "许昌市"]
    assert find_blocked_cities(["许昌市"]) == ["许昌市"]
    assert find_blocked_cities(["广州市", "深圳市"]) == []


def test_execute_rejects_blocked_city_before_querying():
    tool = QueryXcAiCityHistoryTool()

    result = asyncio.run(
        tool.execute(
            context=None,
            cities=["许昌"],
            data_type="hour",
            start_time="2025-01-01 00:00:00",
            end_time="2025-01-02 00:00:00",
        )
    )

    assert result["success"] is False
    assert result["status"] == "failed"
    assert result["metadata"]["blocked_cities"] == ["许昌", "许昌市"]
    assert "query_airdata_platform" in result["summary"]
    assert result["data"] is None


def test_unconfigured_project_opens_all_cities(monkeypatch):
    """未配置阻断规则的项目对全部城市开放（共享代码不写死地名）。"""
    monkeypatch.setattr(xcai_tool, "_BLOCKED_CITY_NAMES", frozenset())
    monkeypatch.setattr(xcai_tool, "_BLOCKED_GUIDANCE", "")

    assert find_blocked_cities(["许昌", "许昌市"]) == []
