"""标准 ECharts visual 组装：execute_python / execute_echarts_python 与结构化图表工具共用。

一个 ECharts option 进入前端交互图面板前统一经过主题、图例、布局与字体四步
规范化；任何工具产出 ``echarts_standard`` visual 都走这里，保证同一份 option
在不同工具下渲染一致。
"""

from typing import Any, Dict, List

import structlog

from app.utils.echarts_layout import normalize_echarts_layout
from app.utils.echarts_legend import ensure_echarts_legend
from app.utils.echarts_theme import apply_echarts_report_theme
from app.utils.font_utils import BROWSER_CHART_FONT_FAMILY
from app.utils.visual_ids import new_visual_id

logger = structlog.get_logger()


def detect_echarts_chart_type(echarts_data: Dict[str, Any]) -> str:
    series_list = echarts_data.get("series")
    if isinstance(series_list, list) and len(series_list) > 0:
        first_series = series_list[0]
        if isinstance(first_series, dict):
            series_type = first_series.get("type", "chart").lower()
            if first_series.get("coordinateSystem") == "polar":
                return f"polar_{series_type}"
            return series_type
    return "chart"


def detect_echarts_title(echarts_data: Dict[str, Any], chart_type: str) -> str:
    echarts_title = echarts_data.get("title", {})
    if isinstance(echarts_title, dict):
        return echarts_title.get("text", f"{chart_type.upper()}图表")
    return echarts_title or f"{chart_type.upper()}图表"


def build_echarts_visuals(
    echarts_options: List[Dict[str, Any]],
    *,
    generator: str,
) -> List[Dict[str, Any]]:
    """Convert parsed ECharts options into frontend visuals."""
    visuals: List[Dict[str, Any]] = []
    for index, echarts_data in enumerate(echarts_options):
        try:
            echarts_data = apply_echarts_report_theme(echarts_data)
            echarts_data = ensure_echarts_legend(echarts_data)
            echarts_data = normalize_echarts_layout(echarts_data)
            echarts_data["textStyle"] = {
                **(echarts_data.get("textStyle") or {}),
                "fontFamily": BROWSER_CHART_FONT_FAMILY,
            }
            chart_type = detect_echarts_chart_type(echarts_data)
            display_title = detect_echarts_title(echarts_data, chart_type)
            visuals.append({
                "id": new_visual_id("echarts", index),
                "type": chart_type,
                "title": display_title,
                "data": echarts_data,
                "meta": {
                    "generator": generator,
                    "schema_version": "echarts_standard"
                }
            })
            logger.info(
                "echarts_format_added",
                chart_type=chart_type,
                display_title=display_title,
                has_title_text="title" in echarts_data,
                data_format=list(echarts_data.keys()) if isinstance(echarts_data, dict) else type(echarts_data).__name__
            )
        except Exception as e:
            logger.warning(
                "echarts_processing_failed",
                error=str(e),
                echarts_data=echarts_data
            )
    return visuals
