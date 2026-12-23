"""许昌工具面规范契约回归（借鉴江苏/广东工具审查实践）。

- 大结果外置依赖 ExecutionContext：使用 context.save_data/get_raw_data 的工具必须声明
  requires_context=True 且 execute 首参为 context，否则适配器不注入，大结果会全量内联；
- 许昌项目工具 schema 的每个参数都有说明；
- 查询工具统一四态语义与参数校验（细分回归见各工具测试文件）。
"""

import inspect

from app.project_config.loader import load_project_context
from app.tools import create_global_tool_registry

XUCHANG_PROJECT_TOOLS = {
    "query_airdata_platform",
    "airdata_calc_report_summary",
    "xuchang_station_catalog",
    "xuchang_cube_metrics",
    "query_xuchang_traffic_status",
    "execute_crawler_sql_query",
    "execute_bigdata_sql_query",
    "query_xuchang_emission_inventory",
    "analyze_xuchang_upwind_permit_sources",
}


def _xuchang_registry():
    return create_global_tool_registry(load_project_context("xuchang"))


def test_tools_calling_save_data_declare_requires_context_and_first_param():
    registry = _xuchang_registry()
    offenders = []
    for item in registry.get_all_tools():
        tool = item["tool"]
        try:
            source = inspect.getsource(type(tool))
        except (OSError, TypeError):
            continue
        uses_context = (
            "context.save_data" in source
            or "context.get_raw_data" in source
            or "data_manager.save_data" in source
        )
        if not uses_context:
            continue
        if not getattr(tool, "requires_context", False):
            offenders.append(tool.name)
            continue
        params = list(inspect.signature(tool.execute).parameters)
        if not params or params[0] != "context":
            offenders.append(f"{tool.name}(首参不是 context: {params[:1]})")
    assert offenders == [], f"外置依赖声明与 execute 签名不一致：{offenders}"


def test_xuchang_project_tool_parameters_all_carry_descriptions():
    registry = _xuchang_registry()
    missing: dict[str, list[str]] = {}
    for item in registry.get_all_tools():
        tool = item["tool"]
        if tool.name not in XUCHANG_PROJECT_TOOLS:
            continue
        schema = tool.get_function_schema() or {}
        properties = (schema.get("parameters") or {}).get("properties") or {}
        gaps = [
            name
            for name, spec in properties.items()
            if not isinstance(spec, dict)
            or not str(spec.get("description") or "").strip()
        ]
        if gaps:
            missing[tool.name] = gaps
    assert missing == {}, f"工具参数缺少说明：{missing}"


def test_xuchang_project_tools_are_registered():
    registry = _xuchang_registry()
    names = set(registry.list_tools())
    assert XUCHANG_PROJECT_TOOLS <= names
