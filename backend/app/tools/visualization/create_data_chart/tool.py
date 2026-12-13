"""结构化数据图表：把分类与数值序列画成趋势、对比、堆积或占比图。

与 execute_echarts_python 的区别在授权边界：这里不执行代码，也不接受 ECharts
option——调用方只给「分类 + 数值」或一个当前会话的数据文件，图表配置由服务端
按固定模板生成，再走与 ECharts 工具相同的 visual 规范化与会话资源登记。
专用业务图型（风玫瑰、污染日历等）仍由 create_business_chart 绘制。
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.tools.resource_declarations import resources_for_visuals
from app.tools.visualization.echarts_visual import build_echarts_visuals

MAX_CATEGORIES = 500
MAX_SERIES = 12
_CHART_TYPES = ("line", "bar", "stacked_bar", "pie")
_TYPE_LABELS = {"line": "折线图", "bar": "柱状图", "stacked_bar": "堆积柱状图", "pie": "饼图"}

_TOOL_HINT = (
    "The chart is published through session resources. Inline placement "
    "copies the [[chart:…]] marker from chart_references exactly; inspect "
    "the image with read_file on its published path "
    "(as_multimodal_attachment=true). Do not place any server path or "
    "resource ID in the final answer or Markdown image URL."
)


def _number(value: Any) -> Optional[float]:
    """数值或数值字符串转为 float；空值与缺数标记保留为 None（图上留缺口）。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text or text in {"-", "--", "—", "null", "None", "NA", "N/A"}:
        return None
    try:
        return float(text.replace(",", ""))
    except ValueError:
        raise ValueError(f"非数值数据：{value!r}（缺数请留空或用 null）") from None


def _records(payload: Any) -> List[Dict[str, Any]]:
    """会话数据文件 → 记录列表：接受记录数组，或含 records/data 记录数组的对象。"""
    if isinstance(payload, list) and all(isinstance(item, dict) for item in payload):
        return payload
    if isinstance(payload, dict):
        for key in ("records", "data", "rows"):
            items = payload.get(key)
            if isinstance(items, list) and all(isinstance(item, dict) for item in items):
                return items
    raise ValueError("数据文件须为记录数组，或含 records/data 记录数组的对象。")


def _series_from_records(
    records: List[Dict[str, Any]], category_field: str, value_fields: List[str],
    series_names: Dict[str, str],
) -> Dict[str, Any]:
    categories = []
    values = {field: [] for field in value_fields}
    for record in records:
        if category_field not in record:
            raise ValueError(f"记录中缺少分类字段 {category_field!r}。")
        categories.append(str(record[category_field]))
        for field in value_fields:
            if field not in record:
                raise ValueError(f"记录中缺少数值字段 {field!r}。")
            values[field].append(_number(record[field]))
    return {
        "categories": categories,
        "series": [
            {"name": series_names.get(field, field), "values": values[field]}
            for field in value_fields
        ],
    }


def build_chart_option(
    chart_type: str, title: str, unit: Optional[str], data: Dict[str, Any]
) -> Dict[str, Any]:
    """分类 + 数值序列 → 固定模板的 ECharts option。"""
    categories: List[str] = data["categories"]
    series: List[Dict[str, Any]] = data["series"]
    if not 1 <= len(categories) <= MAX_CATEGORIES:
        raise ValueError(f"分类数量须在 1 到 {MAX_CATEGORIES} 之间，当前 {len(categories)}。")
    if not 1 <= len(series) <= MAX_SERIES:
        raise ValueError(f"序列数量须在 1 到 {MAX_SERIES} 之间，当前 {len(series)}。")
    for item in series:
        if len(item["values"]) != len(categories):
            raise ValueError(
                f"序列「{item['name']}」有 {len(item['values'])} 个值，与分类数量 {len(categories)} 不一致。"
            )

    if chart_type == "pie":
        if len(series) > 1:
            raise ValueError("饼图只表达一个指标的占比，请只提供一组数值；多指标对比请用柱状图。")
        points = [
            {"name": category, "value": value}
            for category, value in zip(categories, series[0]["values"])
            if value is not None
        ]
        return {
            "title": {"text": title},
            "tooltip": {"trigger": "item", "formatter": "{b}: {c}" + (f" {unit}" if unit else "") + " ({d}%)"},
            "series": [{"type": "pie", "radius": "60%", "data": points}],
        }

    series_type = "bar" if chart_type != "line" else "line"
    option: Dict[str, Any] = {
        "title": {"text": title},
        "tooltip": {"trigger": "axis"},
        "xAxis": {"type": "category", "data": categories},
        "yAxis": {"type": "value"},
        "series": [
            {"name": item["name"], "type": series_type, "data": item["values"]}
            for item in series
        ],
    }
    if unit:
        option["yAxis"]["name"] = unit
        option["tooltip"]["valueFormatter"] = f"{{value}} {unit}"
    if chart_type == "stacked_bar":
        for item in option["series"]:
            item["stack"] = "total"
    return option


class CreateDataChartTool(LLMTool):
    """用结构化数据生成趋势、对比与占比图。"""

    def __init__(self):
        function_schema = {
            "name": "create_data_chart",
            "description": (
                "把已取到的数据画成趋势折线图、对比柱状图、堆积柱状图或占比饼图，图表登记为会话资源并在对话中展示。"
                "两种输入任选其一：① 直接给 categories（分类顺序）与 series（每组一条等长数值序列）；"
                "② 给当前会话数据文件的 file_path 并用 category_field、value_fields 指定列。"
                "不执行代码，也不接受 ECharts option。专用业务图型（风玫瑰、污染日历、气象时序、行政区地图）用 "
                "create_business_chart；本工具只负责通用图型。"
                "缺数用 null 占位，不要填 0。交付时原样复制发布结果中的 [[chart:<已发布文件路径>]] 标记，"
                "不要自行拼图片地址。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "chart_type": {
                        "type": "string",
                        "enum": list(_CHART_TYPES),
                        "description": "趋势用 line，对比用 bar，构成对比用 stacked_bar，单指标占比用 pie。",
                    },
                    "title": {"type": "string", "description": "图表标题，建议带上口径与时间范围。"},
                    "categories": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "分类标签，按展示顺序排列，如日期或城市名。",
                    },
                    "series": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string", "description": "序列名，如图例与指标口径。"},
                                "values": {
                                    "type": "array",
                                    "items": {"type": ["number", "null"]},
                                    "description": "与 categories 等长的数值序列，缺数用 null。",
                                },
                            },
                            "required": ["name", "values"],
                        },
                        "description": "一个或多个数值序列。",
                    },
                    "unit": {"type": "string", "description": "(可选)数值单位，如 μg/m³、%、小时。"},
                    "file_path": {
                        "type": "string",
                        "description": (
                            "(可选)本轮会话上游工具返回的已授权数据文件路径，逐字原样复用返回值；"
                            "提供后必须同时给出 category_field 与 value_fields。"
                        ),
                    },
                    "category_field": {"type": "string", "description": "file_path 数据中作为分类的列名。"},
                    "value_fields": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "file_path 数据中作为数值的列名，每列一条序列。",
                    },
                    "series_names": {
                        "type": "object",
                        "additionalProperties": {"type": "string"},
                        "description": "(可选)value_fields 列名到图例名的映射。",
                    },
                },
                "required": ["chart_type", "title"],
            },
        }
        super().__init__(
            name="create_data_chart",
            description="结构化数据生成趋势、对比与占比图",
            category=ToolCategory.VISUALIZATION,
            function_schema=function_schema,
            version="1.0.0",
            requires_context=True,
        )

    async def execute(
        self,
        context: Optional[Any] = None,
        chart_type: str = "",
        title: str = "",
        categories: Optional[List[str]] = None,
        series: Optional[List[Dict[str, Any]]] = None,
        unit: Optional[str] = None,
        file_path: Optional[str] = None,
        category_field: Optional[str] = None,
        value_fields: Optional[List[str]] = None,
        series_names: Optional[Dict[str, str]] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        metadata: Dict[str, Any] = {"tool_name": self.name, "chart_type": chart_type}
        try:
            data = self._resolve_data(
                inline_ok=categories is not None or series is not None,
                categories=categories,
                series=series,
                context=context,
                file_path=file_path,
                category_field=category_field,
                value_fields=value_fields,
                series_names=series_names or {},
            )
            if chart_type not in _CHART_TYPES:
                raise ValueError(
                    f"不支持的图型 {chart_type!r}；可选：{'、'.join(_CHART_TYPES)}。"
                    "专用业务图型请用 create_business_chart。"
                )
            option = build_chart_option(chart_type, title, unit, data)
        except KeyError:
            return self._failed(
                f"未找到会话数据文件 {file_path}：请逐字复用上游工具返回的 file_path，"
                "该路径不在当前会话已授权的数据文件中。",
                metadata, chart_type, title,
            )
        except (ValueError, TypeError) as exc:
            return self._failed(str(exc), metadata, chart_type, title)

        visuals = build_echarts_visuals([option], generator=self.name)
        if visuals:
            metadata.update(visuals[0].get("meta", {}))
        if file_path:
            metadata["source_file_path"] = file_path
        label = _TYPE_LABELS[chart_type]
        return {
            "success": True,
            "status": "success",
            "metadata": metadata,
            "data": {
                "chart_type": chart_type,
                "title": title,
                "categories": len(data["categories"]),
                "series": [
                    {"name": item["name"], "points": len(item["values"]),
                     "missing": sum(1 for value in item["values"] if value is None)}
                    for item in data["series"]
                ],
            },
            "visuals": visuals,
            "resources": await asyncio.to_thread(
                resources_for_visuals, visuals, tool_name=self.name
            ),
            "llm_resume": {"tool_hint": _TOOL_HINT},
            "summary": f"{label}「{title}」已生成并登记为会话资源。",
        }

    @staticmethod
    def _resolve_data(
        *,
        inline_ok: bool,
        categories: Optional[List[str]],
        series: Optional[List[Dict[str, Any]]],
        context: Optional[Any],
        file_path: Optional[str],
        category_field: Optional[str],
        value_fields: Optional[List[str]],
        series_names: Dict[str, str],
    ) -> Dict[str, Any]:
        """内联数据与数据文件二选一：两者都给时以内联数据为准（意图已明确）。"""
        if inline_ok:
            if not categories or not series:
                raise ValueError("直接给数据时须同时提供 categories 与 series。")
            return {
                "categories": [str(item) for item in categories],
                "series": [
                    {"name": str(item.get("name") or f"序列{index + 1}"),
                     "values": [_number(value) for value in (item.get("values") or [])]}
                    for index, item in enumerate(series)
                ],
            }
        if not file_path:
            raise ValueError(
                "须提供数据：直接给 categories 与 series，或给会话数据文件的 file_path "
                "并指定 category_field 与 value_fields。"
            )
        if not category_field or not value_fields:
            raise ValueError("使用 file_path 时须同时指定 category_field 与 value_fields。")
        if context is None:
            raise ValueError("使用 file_path 需要当前会话上下文。")
        payload = context.get_data_payload(file_path)
        return _series_from_records(
            _records(payload), category_field, list(value_fields), series_names
        )

    @staticmethod
    def _failed(error: str, metadata: Dict[str, Any], chart_type: str, title: str) -> Dict[str, Any]:
        return {
            "success": False,
            "status": "failed",
            "error": error,
            "metadata": metadata,
            "data": {"chart_type": chart_type, "title": title},
            "visuals": [],
            "summary": f"数据图表生成失败：{error}",
        }
