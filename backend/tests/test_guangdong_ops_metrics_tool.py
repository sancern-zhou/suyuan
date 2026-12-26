"""Web 助手受限运维指标入口守卫。

授权边界由一份允许名单承担：目录、度量、分组、时间维度、过滤、排序和结果投影
必须一致；名单随生成目录漂移要有显式评审，不能因为 Cube 新增了成员就自动开放。
"""

import json
from types import SimpleNamespace

import pytest

from app.services.semantic_governance import cube_entry, cube_names, load_catalog, validate_result
from app.tools.query.guangdong_cube_metrics.tool import (
    CATALOG_PATH,
    CONTRACT,
    GuangdongQueryMetricsTool,
)
from app.tools.query.guangdong_ops_metrics.tool import (
    ALLOWED_MEMBERS,
    TIME_DIMENSIONS,
    QueryGuangdongOpsMetricsTool,
)

# 目录里有、但不开放给助手直查的成员。评审新成员时改这里和 ALLOWED_MEMBERS。
EXPECTED_EXCLUDED = {
    "WorkOrder": {
        "measures": {"avgExpense"},
        "dimensions": {"createUserName", "currentUserName", "regionId", "deviceCode"},
    },
    "StationAlarmStatus": {"measures": set(), "dimensions": {"managerName"}},
    "DeviceLifecycle": {"measures": set(), "dimensions": {"deviceCode", "orderRef"}},
    "Performance": {
        "measures": {"sumDeductionAmount", "sumPaidAmount", "sumPenaltyAmount"},
        "dimensions": set(),
    },
    "RoutineAuditEffectiveness": {"measures": set(), "dimensions": {"executionId"}},
}


def _catalog():
    return load_catalog(CATALOG_PATH)


def test_allowlist_covers_the_catalog_and_pins_excluded_members():
    catalog = _catalog()
    assert set(ALLOWED_MEMBERS) == set(cube_names(catalog))
    for cube, parts in ALLOWED_MEMBERS.items():
        entry = cube_entry(catalog, cube)
        for part in ("measures", "dimensions"):
            allowed = set(parts[part])
            declared = set(entry[part])
            assert allowed <= declared, f"{cube}.{part} 有名单外或不存在的成员"
            assert declared - allowed == EXPECTED_EXCLUDED.get(cube, {}).get(part, set())
        assert set(TIME_DIMENSIONS[cube]) <= set(parts["dimensions"])


def test_describe_only_lists_queryable_members():
    tool = QueryGuangdongOpsMetricsTool()
    visible = tool._visible_catalog(_catalog())
    work_order = cube_entry(visible, "WorkOrder")
    assert "createUserName" not in work_order["dimensions"]
    assert "avgExpense" not in work_order["measures"]
    assert "finishRate" in work_order["measures"]
    assert "cityName" in work_order["dimensions"]


@pytest.mark.asyncio
async def test_describe_cube_returns_caliber_and_value_dictionary(monkeypatch):
    tool = QueryGuangdongOpsMetricsTool()
    result = await tool.execute(describe_cube="WorkOrder")
    assert result["success"] is True
    assert result["value_dictionary"].endswith("01-工单类型与流程字典.md")
    assert "WorkOrder.createTime" in result["time_dimensions"]
    context = result["semantic_context"]
    assert "createUserName" not in json.dumps(context, ensure_ascii=False)
    assert context["metric_definitions"]["finishRate"]
    assert validate_result(CONTRACT, "metric_definition", result) == []


@pytest.mark.asyncio
async def test_describe_index_only_contains_allowed_cubes():
    tool = QueryGuangdongOpsMetricsTool()
    result = await tool.execute(describe_cube="cubes")
    assert result["success"] is True
    assert {item["cube"] for item in result["cubes"]} == set(ALLOWED_MEMBERS)
    unknown = await tool.execute(describe_cube="Nope")
    assert unknown["success"] is False
    assert "describe_cube" in unknown["summary"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kwargs, expected",
    [
        ({"measures": ["WorkOrder.count"], "dimensions": ["WorkOrder.createUserName"]}, "不在助手可查范围"),
        ({"measures": ["WorkOrder.avgExpense"]}, "不在助手可查范围"),
        ({"measures": ["WorkOrder.count"], "filters": [{"member": "StationAlarmStatus.managerName", "operator": "equals", "values": ["张三"]}]}, "不在助手可查范围"),
        ({"measures": ["WorkOrder.count"], "order": {"WorkOrder.currentUserName": "asc"}}, "不在助手可查范围"),
        ({"measures": ["WorkOrder.count"], "order": {"WorkOrder.count": "down"}}, "asc"),
        ({"measures": ["WorkOrder.count"], "time_dimension": "WorkOrder.stationName"}, "时间维度"),
        ({"measures": ["WorkOrder.count"], "order": {"AlarmNotify.count": "desc"}}, "同属一个 Cube"),
        ({"measures": ["WorkOrder.count"], "dimensions": ["AlarmNotify.cityName"]}, "只能用一个 Cube"),
        ({"measures": ["WorkOrder.finishRat"]}, "相近的可查成员"),
        ({"measures": ["WorkOrder.count"], "filters": [{"member": "WorkOrder.orderType", "operator": "like", "values": ["Fault"]}]}, "过滤操作符"),
        ({"measures": []}, "measures 不能为空"),
    ],
)
async def test_disallowed_members_are_refused_with_actionable_errors(kwargs, expected):
    tool = QueryGuangdongOpsMetricsTool()
    result = await tool.execute(**kwargs)
    assert result["success"] is False
    assert expected in result["summary"], result["summary"]


def test_platform_metrics_tool_keeps_its_original_member_scope():
    """平台原模式的成员范围不受助手受限入口影响。"""
    cube, err = GuangdongQueryMetricsTool()._validate(
        _catalog(), ["WorkOrder.count"], ["WorkOrder.createUserName"], None, []
    )
    assert (cube, err) == ("WorkOrder", None)


@pytest.mark.asyncio
async def test_query_projects_rows_before_model_and_session_delivery(monkeypatch):
    from app.tools.query.guangdong_cube_metrics import tool as base_module

    seen = {}

    async def fake_query(base_url, secret, query, **kwargs):
        seen["query"] = query
        return {
            "data": [
                {
                    "WorkOrder.cityName": {"value": city},
                    "WorkOrder.finishRate": {"value": 91.5},
                    "WorkOrder.count": {"value": 120},
                    # 语义层多返回的列也不能越过投影进入模型结果或落盘文件。
                    "WorkOrder.createUserName": {"value": "张三"},
                }
                for city in ["广州市", "深圳市"]
            ]
        }

    async def fake_data_as_of(*args, **kwargs):
        return "2026-12-03 01:00:00"

    async def fake_quality(*args, **kwargs):
        return "ok", []

    async def fake_audit(dsn, table, record, **kwargs):
        seen["audit"] = record
        return True

    monkeypatch.setattr(base_module, "query_cube", fake_query)
    monkeypatch.setattr(base_module, "data_as_of", fake_data_as_of)
    monkeypatch.setattr(base_module, "quality_status", fake_quality)
    monkeypatch.setattr(base_module, "write_audit", fake_audit)

    tool = QueryGuangdongOpsMetricsTool()
    result = await tool.execute(
        measures=["WorkOrder.finishRate", "WorkOrder.count"],
        dimensions=["WorkOrder.cityName"],
        filters=[{"member": "WorkOrder.orderType", "operator": "in", "values": ["Fault", "SupFault"]}],
        order={"WorkOrder.finishRate": "desc"},
    )
    assert result["success"] is True, result["summary"]
    assert seen["query"]["order"] == {"WorkOrder.finishRate": "desc"}
    assert result["data_as_of"] == "2026-12-03 01:00:00"
    assert result["quality_status"] == "ok"
    assert result["count"] == 2 and result["file_path"] is None
    for row in result["data"]:
        assert set(row) == {"WorkOrder.cityName", "WorkOrder.finishRate", "WorkOrder.count"}
    assert result["semantic_context"]["metric_definitions"]["finishRate"]
    assert validate_result(CONTRACT, "metric_query", result) == []
    assert json.loads(seen["audit"]["params"])["scope"] == "assistant_restricted"
    assert seen["audit"]["tool"] == "query_guangdong_ops_metrics"


@pytest.mark.asyncio
async def test_large_result_is_saved_after_projection(monkeypatch):
    from app.tools.query.guangdong_cube_metrics import tool as base_module

    async def fake_query(*args, **kwargs):
        return {
            "data": [
                {"WorkOrder.cityName": {"value": f"城市{i}"}, "WorkOrder.count": {"value": i},
                 "WorkOrder.currentUserName": {"value": "李四"}}
                for i in range(30)
            ]
        }

    async def fake_noop(*args, **kwargs):
        return None

    async def fake_quality(*args, **kwargs):
        return "unknown", []

    monkeypatch.setattr(base_module, "query_cube", fake_query)
    monkeypatch.setattr(base_module, "data_as_of", fake_noop)
    monkeypatch.setattr(base_module, "quality_status", fake_quality)

    saved = {}

    def save_data(data, schema, metadata=None, **kwargs):
        saved["data"] = data
        saved["schema"] = schema
        return "backend/backend_data_registry/sessions/demo/data/metrics.json"

    context = SimpleNamespace(save_data=save_data, user_id="u1", agent_mode="assistant")
    tool = QueryGuangdongOpsMetricsTool()
    result = await tool.execute(
        context=context, measures=["WorkOrder.count"], dimensions=["WorkOrder.cityName"], limit=50,
    )
    assert result["success"] is True
    assert result["file_path"].endswith("metrics.json")
    assert len(saved["data"]) == 30
    assert all(set(row) == {"WorkOrder.cityName", "WorkOrder.count"} for row in saved["data"])
    assert len(result["data"]) == 24
    assert result["semantic_context"]["data_as_of"] is None
