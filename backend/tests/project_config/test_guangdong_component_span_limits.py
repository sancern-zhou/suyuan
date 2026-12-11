"""广东组分工具的时间跨度上限守卫。

凡走带跨度校验的组分接口客户端的工具，schema 里都要在调用前写明各粒度的单次上限，
上限文案与校验同源（query_window_limits），避免描述与校验各写一版而漂移。
"""

import inspect
import json

import pytest

from app.utils import query_window_limits as limits

# 客户端层做跨度校验的方法；新工具只要调用它们就会被下面的发现逻辑扫到
SPAN_CHECKED_CLIENT_METHODS = (
    "get_voc_categories",
    "get_voc_species",
    "get_ofp_timeseries",
    "get_ofp_top10",
    "get_ionic_analysis",
    "get_carbon_components",
    "get_heavy_metal_analysis",
    "get_pm25_recovery",
)

# 广东项目路径的组分工具及其粒度形态：full=各粒度逐项列出上限；hour=仅小时粒度有数值
PROJECT_COMPONENT_TOOLS = [
    ("get_vocs_ofp", "full"),
    ("get_vocs_species", "full"),
    ("get_ofp_top10", "full"),
    ("get_pm25_recovery", "full"),
    ("get_pm25_trace", "hour"),
]


def _span_checked_tool_schemas() -> dict[str, str]:
    """已注册工具中调用了跨度校验客户端的那些：工具名 → schema 文本。"""
    from app.project_config.loader import load_project_context
    from app.tools import create_global_tool_registry

    registry = create_global_tool_registry(load_project_context("guangdong"))
    schemas = {}
    for item in registry.get_all_tools():
        tool = item["tool"]
        source = inspect.getsource(type(tool).execute)
        if any(f".{method}(" in source for method in SPAN_CHECKED_CLIENT_METHODS):
            schemas[tool.name] = json.dumps(tool.get_function_schema(), ensure_ascii=False)
    return schemas


@pytest.fixture(scope="module")
def schemas() -> dict[str, str]:
    return _span_checked_tool_schemas()


def test_project_component_tools_are_registered(schemas):
    assert {name for name, _shape in PROJECT_COMPONENT_TOOLS} <= set(schemas)


@pytest.mark.parametrize("name, shape", PROJECT_COMPONENT_TOOLS)
def test_project_component_tool_schema_states_limits(schemas, name, shape):
    schema = schemas[name]
    if shape == "full":
        # 只取标题后的粒度选项，各工具的标题用词（统计粒度/时间粒度）可不同
        assert limits.describe_time_granularity().split("：", 1)[1] in schema
    else:
        assert limits.span_limit_label("hour") in schema
    assert "全量拉取" in schema
    # 过时的“小时窗口不超过 24 小时”说法不得回潮（统一上限自 2026-11-04 起为 31 天）
    assert "24小时" not in schema and "24 小时" not in schema


def test_every_span_checked_tool_states_limits(schemas):
    """发现逻辑兜住新增工具：任何人走这些客户端的工具都不能不带上限。"""
    assert schemas, "发现逻辑失效：没有扫到任何组分工具"
    for name, schema in schemas.items():
        assert f"≤{limits.MAX_SPAN_BY_GRANULARITY['hour'].days}天" in schema, name
        assert "全量拉取" in schema or "wholesale" in schema, name
