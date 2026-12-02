from __future__ import annotations

import base64
import calendar
import math
from datetime import date, datetime
from io import BytesIO
from typing import Any, Dict, List, Sequence

import matplotlib.colors as mcolors
import matplotlib.pyplot as plt
import numpy as np
from matplotlib.patches import Patch

from app.utils.font_utils import apply_font_to_figure, configure_chinese_font
from app.services.image_cache import get_image_cache
from app.tools.visualization.create_business_chart.renderer import ChartDataError, WORD_TARGET_WIDTH_IN
from app.tools.visualization.create_business_chart.text import normalize_matplotlib_label_text
from app.utils.environment_charts import (
    MISSING_COLOR,
    get_six_level_scale,
    legend_below,
    level_color,
    level_index,
    text_color_for,
)


def render_specialized_chart(
    chart_id: str | None,
    chart_type: str,
    title: str,
    data: Dict[str, Any],
    output_context: str,
    style_profile: str,
    options: Dict[str, Any],
) -> Dict[str, Any]:
    configure_chinese_font()
    if chart_type == "aqi_calendar":
        return _render_aqi_calendar(chart_id, title, data, output_context, options)
    if chart_type == "pollutant_wind_rose":
        return _render_pollutant_wind_rose(chart_id, title, data, output_context, options)
    if chart_type == "pollutant_calendar":
        return _render_pollutant_calendar(chart_id, title, data, output_context, options)
    if chart_type == "wind_rose":
        return _render_wind_rose(chart_id, title, data, output_context, options)
    if chart_type == "generic_pollutant_wind_rose":
        return _render_generic_pollutant_wind_rose(chart_id, title, data, output_context, options)
    if chart_type == "wind_timeseries":
        return _render_wind_timeseries(chart_id, title, data, output_context, style_profile, options)
    if chart_type == "weather_timeseries":
        from app.tools.visualization.create_business_chart.domain.weather_timeseries import (
            render_weather_timeseries,
        )

        image_base64, metadata, warnings = render_weather_timeseries(
            title=title, data=data, options=options,
            output_context=output_context, style_profile=style_profile,
        )
        visual = _cache_base64_image(image_base64, chart_id or "weather_timeseries", title)
        return {
            "chart_id": visual["image_id"], "title": title, "visuals": [visual],
            "layout_warnings": warnings,
            "metadata": {
                "requested_chart_type": "weather_timeseries",
                "applied_chart_type": "weather_timeseries",
                "scope": "weather",
                "output_context": output_context,
                **metadata,
            },
            "summary": f"报告图表已生成：{title}。",
        }
    if chart_type == "city_boundary_map":
        from app.tools.visualization.create_business_chart.domain.city_boundary_map import (
            render_city_boundary_map,
        )

        image_base64, metadata, warnings = render_city_boundary_map(
            title, data, options, output_context
        )
        visual = _cache_base64_image(image_base64, chart_id or "city_boundary_map", title)
        return {
            "chart_id": visual["image_id"],
            "title": title,
            "visuals": [visual],
            "layout_warnings": warnings,
            "metadata": {
                "requested_chart_type": "city_boundary_map",
                "applied_chart_type": "city_boundary_map",
                "output_context": output_context,
                **metadata,
            },
            "summary": f"报告图表已生成：{title}。",
        }
    if chart_type == "henan_city_map":
        from app.tools.visualization.create_business_chart.domain.henan_city_map import render_henan_city_map

        image_base64, metadata, warnings = render_henan_city_map(title, data, options, output_context)
        visual = _cache_base64_image(image_base64, chart_id or "henan_city_map", title)
        return {
            "chart_id": visual["image_id"],
            "title": title,
            "visuals": [visual],
            "layout_warnings": warnings,
            "metadata": {
                "requested_chart_type": "henan_city_map",
                "applied_chart_type": "henan_city_map",
                "output_context": output_context,
                **metadata,
            },
            "summary": f"报告图表已生成：{title}。",
        }
    if chart_type == "xuchang_district_map":
        from app.tools.visualization.create_business_chart.domain.xuchang_district_map import (
            render_xuchang_district_map,
        )

        image_base64, metadata, warnings = render_xuchang_district_map(title, data, options, output_context)
        visual = _cache_base64_image(image_base64, chart_id or "xuchang_district_map", title)
        return {
            "chart_id": visual["image_id"],
            "title": title,
            "visuals": [visual],
            "layout_warnings": warnings,
            "metadata": {
                "requested_chart_type": "xuchang_district_map",
                "applied_chart_type": "xuchang_district_map",
                "output_context": output_context,
                **metadata,
            },
            "summary": f"报告图表已生成：{title}。",
        }
    raise ChartDataError(f"不支持的专用 chart_type：{chart_type}。")


def _render_wind_timeseries(
    chart_id: str | None,
    title: str,
    data: Dict[str, Any],
    output_context: str,
    style_profile: str,
    options: Dict[str, Any],
) -> Dict[str, Any]:
    from app.tools.visualization.create_business_chart.domain.wind_timeseries import (
        render_wind_timeseries,
    )

    image_base64, metadata, warnings = render_wind_timeseries(
        title=title,
        data=data,
        options=options,
        output_context=output_context,
        style_profile=style_profile,
    )
    pollutant_name = metadata["pollutant_name"]
    visual = _cache_base64_image(
        image_base64,
        chart_id or f"wind_timeseries_{pollutant_name}",
        title,
    )
    return {
        "chart_id": visual["image_id"],
        "title": title,
        "visuals": [visual],
        "layout_warnings": warnings,
        "metadata": {
            "requested_chart_type": "wind_timeseries",
            "applied_chart_type": "wind_timeseries",
            "scope": "generic",
            "output_context": output_context,
            **metadata,
        },
        "summary": f"报告图表已生成：{title}。",
    }


def _render_aqi_calendar(
    chart_id: str | None,
    title: str,
    data: Dict[str, Any],
    output_context: str,
    options: Dict[str, Any],
) -> Dict[str, Any]:
    from app.tools.visualization.create_business_chart.domain.aqi_calendar import (
        AQICalendarRenderer,
        GUANGDONG_CITIES,
        _process_city_data_impl,
    )

    year = _int_option(data, options, "year")
    month = _int_option(data, options, "month")
    pollutant = str(data.get("pollutant") or options.get("pollutant") or "AQI")
    if year is None or month is None:
        raise ChartDataError("aqi_calendar 需要 year 和 month。")
    if month < 1 or month > 12:
        raise ChartDataError("aqi_calendar 的 month 必须为 1-12。")

    city_data_map = data.get("city_data_map")
    if isinstance(city_data_map, dict):
        prepared = _normalize_city_data_map(city_data_map)
    else:
        records = _records_from_data(data)
        if not records:
            raise ChartDataError("aqi_calendar 需要 city_data_map 或 records。")
        cities = data.get("cities") or options.get("cities")
        if not isinstance(cities, list) or not cities:
            cities = _cities_from_records(records) or GUANGDONG_CITIES
        prepared = _process_city_data_impl(records, cities[:21], year, month, pollutant)

    if not any(day_map for day_map in prepared.values()):
        raise ChartDataError("aqi_calendar 没有可渲染的有效日期数据。")

    image_base64 = AQICalendarRenderer().render_calendar(
        prepared,
        year,
        month,
        pollutant,
        font_scale=options.get("font_scale"),
    )
    visual = _cache_base64_image(image_base64, chart_id or f"aqi_calendar_{year}_{month}_{pollutant}", title)
    statistics = _calendar_statistics(prepared, year, month)

    return {
        "chart_id": visual["image_id"],
        "title": title,
        "visuals": [visual],
        "layout_warnings": [],
        "metadata": {
            "requested_chart_type": "aqi_calendar",
            "applied_chart_type": "aqi_calendar",
            "scope": "guangdong_only",
            "scope_note": "广东省专用图表，其他地区请使用 pollutant_calendar。",
            "output_context": output_context,
            "year": year,
            "month": month,
            "pollutant": pollutant,
            **statistics,
        },
        "summary": f"报告图表已生成：{title}。",
    }


def _render_pollutant_wind_rose(
    chart_id: str | None,
    title: str,
    data: Dict[str, Any],
    output_context: str,
    options: Dict[str, Any],
) -> Dict[str, Any]:
    from app.tools.visualization.create_business_chart.domain.pollutant_wind_rose import (
        aggregate_by_time,
        generate_pollution_rose_contour,
    )

    pollutant_name = str(data.get("pollutant_name") or options.get("pollutant_name") or "PM10")
    unit = str(normalize_matplotlib_label_text(data.get("unit") or options.get("unit") or "μg/m³"))

    wind_directions = _number_sequence(data.get("wind_directions"))
    wind_speeds = _number_sequence(data.get("wind_speeds"))
    concentrations = _number_sequence(data.get("concentrations"))

    records = _records_from_data(data)
    if not wind_directions and records:
        extracted = _extract_wind_rose_arrays(records, data, options, pollutant_name)
        wind_directions = extracted["wind_directions"]
        wind_speeds = extracted["wind_speeds"]
        concentrations = extracted["concentrations"]
        timestamps = extracted["timestamps"]
        time_resolution = str(data.get("time_resolution") or options.get("time_resolution") or "5min")
        if time_resolution in {"hour", "day"} and timestamps:
            wind_directions, wind_speeds, concentrations = aggregate_by_time(
                timestamps=timestamps,
                wind_directions=wind_directions,
                wind_speeds=wind_speeds,
                concentrations=concentrations,
                resolution=time_resolution,
            )

    if not (wind_directions and wind_speeds and concentrations):
        raise ChartDataError("pollutant_wind_rose 需要 wind_directions、wind_speeds、concentrations 或 records。")
    if not (len(wind_directions) == len(wind_speeds) == len(concentrations)):
        raise ChartDataError("pollutant_wind_rose 的风向、风速、浓度长度必须一致。")

    image_base64 = generate_pollution_rose_contour(
        wind_directions=wind_directions,
        wind_speeds=wind_speeds,
        concentrations=concentrations,
        title=title,
        pollutant_name=pollutant_name,
        unit=unit,
        use_six_level=bool(options.get("use_six_level", data.get("use_six_level", True))),
        output_context=output_context,
        target_width_in=WORD_TARGET_WIDTH_IN,
        font_scale=options.get("font_scale"),
        show_colorbar=_bool_option(data, options, "show_colorbar", False),
    )
    visual = _cache_base64_image(image_base64, chart_id or f"pollutant_wind_rose_{pollutant_name}", title)

    return {
        "chart_id": visual["image_id"],
        "title": title,
        "visuals": [visual],
        "layout_warnings": [],
        "metadata": {
            "requested_chart_type": "pollutant_wind_rose",
            "applied_chart_type": "pollutant_wind_rose",
            "scope": "guangdong_only",
            "scope_note": "广东省专用图表，其他地区请使用 generic_pollutant_wind_rose。",
            "output_context": output_context,
            "pollutant_name": pollutant_name,
            "unit": unit,
            "valid_point_count": len(wind_directions),
            "use_six_level": bool(options.get("use_six_level", data.get("use_six_level", True))),
            "show_colorbar": _bool_option(data, options, "show_colorbar", False),
        },
        "summary": f"报告图表已生成：{title}。",
    }


def _render_pollutant_calendar(
    chart_id: str | None,
    title: str,
    data: Dict[str, Any],
    output_context: str,
    options: Dict[str, Any],
) -> Dict[str, Any]:
    year = _int_option(data, options, "year")
    month = _int_option(data, options, "month")
    raw_pollutant = str(data.get("pollutant") or options.get("pollutant") or "AQI")
    pollutant = str(normalize_matplotlib_label_text(raw_pollutant))
    unit = str(normalize_matplotlib_label_text(data.get("unit") or options.get("unit") or ""))
    if year is None or month is None:
        raise ChartDataError("pollutant_calendar 需要 year 和 month。")
    if month < 1 or month > 12:
        raise ChartDataError("pollutant_calendar 的 month 必须为 1-12。")

    average_time = str(data.get("average_time") or options.get("average_time") or "").strip() or None
    try:
        scale = get_six_level_scale(pollutant=raw_pollutant, average_time=average_time)
    except ValueError as exc:
        raise ChartDataError(
            f"pollutant_calendar 无法按 HJ 633-2026 六级着色：{exc}"
        ) from exc

    day_values = _extract_calendar_day_values(data, year, month)
    if not day_values:
        raise ChartDataError("pollutant_calendar 需要 values 或 records 中包含 date/value。")

    image_base64 = _render_generic_calendar_image(
        title=title,
        year=year,
        month=month,
        pollutant=pollutant,
        unit=unit,
        day_values=day_values,
        scale=scale,
    )
    visual = _cache_base64_image(image_base64, chart_id or f"pollutant_calendar_{year}_{month}_{pollutant}", title)
    values = list(day_values.values())
    return {
        "chart_id": visual["image_id"],
        "title": title,
        "visuals": [visual],
        "layout_warnings": [],
        "metadata": {
            "requested_chart_type": "pollutant_calendar",
            "applied_chart_type": "pollutant_calendar",
            "scope": "generic",
            "output_context": output_context,
            "year": year,
            "month": month,
            "pollutant": pollutant,
            "unit": unit,
            "days_in_month": calendar.monthrange(year, month)[1],
            "covered_days": len(day_values),
            "avg_value": f"{sum(values) / len(values):.1f}",
            "max_value": max(values),
            "min_value": min(values),
            "level_standard": scale["standard"],
            "level_breaks": list(scale["breaks"]),
        },
        "summary": f"报告图表已生成：{title}。",
    }


def _normalized_unit_text(unit: str) -> str:
    return (
        str(unit)
        .replace("$", "")
        .replace("{", "")
        .replace("}", "")
        .replace("μ", "u")
        .replace("µ", "u")
        .replace("³", "3")
        .replace("^", "")
        .strip()
    )


def _render_generic_pollutant_wind_rose(
    chart_id: str | None,
    title: str,
    data: Dict[str, Any],
    output_context: str,
    options: Dict[str, Any],
) -> Dict[str, Any]:
    raw_pollutant = str(data.get("pollutant_name") or options.get("pollutant_name") or "污染物")
    pollutant_name = str(normalize_matplotlib_label_text(raw_pollutant))
    unit = str(normalize_matplotlib_label_text(data.get("unit") or options.get("unit") or "μg/m³"))
    wind_directions = _number_sequence(data.get("wind_directions"))
    wind_speeds = _number_sequence(data.get("wind_speeds"))
    concentrations = _number_sequence(data.get("concentrations"))
    records = _records_from_data(data)
    if not wind_directions and records:
        extracted = _extract_wind_rose_arrays(records, data, options, pollutant_name)
        wind_directions = extracted["wind_directions"]
        wind_speeds = extracted["wind_speeds"]
        concentrations = extracted["concentrations"]

    if not (wind_directions and wind_speeds and concentrations):
        raise ChartDataError("generic_pollutant_wind_rose 需要 wind_directions、wind_speeds、concentrations 或 records。")
    if not (len(wind_directions) == len(wind_speeds) == len(concentrations)):
        raise ChartDataError("generic_pollutant_wind_rose 的风向、风速、浓度长度必须一致。")
    direction_bins = int(options.get("direction_bins") or data.get("direction_bins") or 16)
    direction_bins = min(max(direction_bins, 4), 36)
    radial_metric = str(
        options.get("radial_metric") or data.get("radial_metric") or "mean_concentration"
    ).strip()
    if radial_metric not in {"mean_concentration", "level_frequency"}:
        raise ChartDataError(
            "generic_pollutant_wind_rose 的 radial_metric 仅支持 "
            "mean_concentration（方位浓度均值）或 level_frequency（按 HJ 633 等级的频次堆叠）。"
        )

    average_time = str(data.get("average_time") or options.get("average_time") or "").strip() or None
    try:
        scale = get_six_level_scale(pollutant=raw_pollutant, average_time=average_time)
    except ValueError as exc:
        raise ChartDataError(
            f"generic_pollutant_wind_rose 无法按 HJ 633-2026 六级着色：{exc}"
        ) from exc
    if scale["pollutant"] == "AQI":
        unit = ""
    else:
        expected_unit = "mg/m³" if scale["pollutant"] == "CO" else "μg/m³"
        if _normalized_unit_text(unit) != _normalized_unit_text(expected_unit):
            raise ChartDataError(
                f"generic_pollutant_wind_rose 的 {scale['pollutant']} 分级断点以 {expected_unit} 计；"
                f"请先把浓度换算为 {expected_unit} 并以该单位传入。"
            )

    image_base64, valid_count, metric_metadata = _render_generic_wind_rose_image(
        title=title,
        pollutant_name=pollutant_name,
        unit=unit,
        wind_directions=wind_directions,
        wind_speeds=wind_speeds,
        concentrations=concentrations,
        direction_bins=direction_bins,
        scale=scale,
        radial_metric=radial_metric,
    )
    visual = _cache_base64_image(image_base64, chart_id or f"generic_pollutant_wind_rose_{pollutant_name}", title)
    return {
        "chart_id": visual["image_id"],
        "title": title,
        "visuals": [visual],
        "layout_warnings": [],
        "metadata": {
            "requested_chart_type": "generic_pollutant_wind_rose",
            "applied_chart_type": "generic_pollutant_wind_rose",
            "scope": "generic",
            "output_context": output_context,
            "pollutant_name": pollutant_name,
            "unit": unit,
            "direction_bin_count": direction_bins,
            "radial_metric": radial_metric,
            "valid_point_count": valid_count,
            "average_time": scale["average_time"],
            "level_standard": scale["standard"],
            "level_breaks": list(scale["breaks"]),
            **metric_metadata,
        },
        "summary": f"报告图表已生成：{title}。",
    }


def _render_wind_rose(
    chart_id: str | None,
    title: str,
    data: Dict[str, Any],
    output_context: str,
    options: Dict[str, Any],
) -> Dict[str, Any]:
    """Render a frequency wind rose without pollutant/color concentration data."""
    wind_directions = _number_sequence(data.get("wind_directions"))
    wind_speeds = _number_sequence(data.get("wind_speeds"))
    records = _records_from_data(data)
    if not wind_directions and records:
        extracted = _extract_wind_arrays(records, data, options)
        wind_directions = extracted["wind_directions"]
        wind_speeds = extracted["wind_speeds"]

    if not wind_directions or not wind_speeds:
        raise ChartDataError("wind_rose 需要 wind_directions、wind_speeds 或 records。")
    if len(wind_directions) != len(wind_speeds):
        raise ChartDataError("wind_rose 的风向、风速长度必须一致。")

    direction_bins = int(options.get("direction_bins") or data.get("direction_bins") or 16)
    direction_bins = min(max(direction_bins, 4), 36)
    speed_bins = _speed_bins(options.get("speed_bins") or data.get("speed_bins"))
    image_base64, valid_count, calm_count = _render_wind_rose_image(
        title=title,
        wind_directions=wind_directions,
        wind_speeds=wind_speeds,
        direction_bins=direction_bins,
        speed_bins=speed_bins,
    )
    visual = _cache_base64_image(image_base64, chart_id or "wind_rose", title)
    return {
        "chart_id": visual["image_id"],
        "title": title,
        "visuals": [visual],
        "layout_warnings": [],
        "metadata": {
            "requested_chart_type": "wind_rose",
            "applied_chart_type": "wind_rose",
            "scope": "generic",
            "output_context": output_context,
            "direction_bin_count": direction_bins,
            "speed_bins": [label for label, _, _ in speed_bins],
            "valid_point_count": valid_count,
            "calm_point_count": calm_count,
        },
        "summary": f"报告图表已生成：{title}。",
    }


def _records_from_data(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    records = data.get("records")
    if isinstance(records, list):
        return [record for record in records if isinstance(record, dict)]
    return []


def _normalize_city_data_map(city_data_map: Dict[str, Any]) -> Dict[str, Dict[int, int]]:
    prepared: Dict[str, Dict[int, int]] = {}
    for city, day_map in city_data_map.items():
        if not isinstance(day_map, dict):
            continue
        prepared[str(city)] = {}
        for day, value in day_map.items():
            try:
                prepared[str(city)][int(day)] = int(value)
            except (TypeError, ValueError):
                continue
    return prepared


def _cities_from_records(records: Sequence[Dict[str, Any]]) -> List[str]:
    cities: List[str] = []
    for record in records:
        city = record.get("name") or record.get("city") or record.get("city_name") or record.get("station_name")
        if city and str(city) not in cities:
            cities.append(str(city))
    return cities


def _calendar_statistics(city_data_map: Dict[str, Dict[int, int]], year: int, month: int) -> Dict[str, Any]:
    days_in_month = calendar.monthrange(year, month)[1]
    city_count = len(city_data_map)
    covered_days = sum(len(day_map) for day_map in city_data_map.values())
    total_days = city_count * days_in_month
    values = [value for day_map in city_data_map.values() for value in day_map.values()]
    return {
        "city_count": city_count,
        "days_in_month": days_in_month,
        "covered_days": covered_days,
        "coverage_rate": f"{covered_days / total_days * 100:.1f}%" if total_days else "0.0%",
        "avg_value": f"{sum(values) / len(values):.1f}" if values else "0.0",
        "max_value": max(values) if values else 0,
        "min_value": min(values) if values else 0,
    }


def _extract_calendar_day_values(data: Dict[str, Any], year: int, month: int) -> Dict[int, float]:
    values = data.get("values")
    records = _records_from_data(data)
    items = values if isinstance(values, list) else records
    day_values: Dict[int, float] = {}
    if not isinstance(items, list):
        return day_values
    for item in items:
        if isinstance(item, dict):
            raw_date = item.get("date") or item.get("time") or item.get("timestamp")
            raw_value = item.get("value")
            if raw_value is None:
                raw_value = item.get("concentration") or item.get("aqi") or item.get("AQI")
            parsed_day = _day_from_date(raw_date, year, month)
            try:
                value = float(raw_value)
            except (TypeError, ValueError):
                continue
            if parsed_day is not None:
                day_values[parsed_day] = value
        elif isinstance(item, (int, float)):
            day = len(day_values) + 1
            if 1 <= day <= calendar.monthrange(year, month)[1]:
                day_values[day] = float(item)
    return day_values


def _day_from_date(value: Any, year: int, month: int) -> int | None:
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        parsed = value
    else:
        text = str(value)
        try:
            parsed = datetime.fromisoformat(text[:10])
        except ValueError:
            return None
    if parsed.year != year or parsed.month != month:
        return None
    return int(parsed.day)


def _render_generic_calendar_image(
    title: str,
    year: int,
    month: int,
    pollutant: str,
    unit: str,
    day_values: Dict[int, float],
    scale: Dict[str, Any],
) -> str:
    breaks = [float(item) for item in scale["breaks"]]
    colors = [str(item) for item in scale["colors"]]
    labels = [str(item) for item in scale["labels"]]
    n_levels = len(colors)

    first_weekday, days_in_month = calendar.monthrange(year, month)
    weeks = math.ceil((first_weekday + days_in_month) / 7)

    # 分类网格：-1=月外（不绘制），n_levels=缺测，0..n_levels-1=固定等级。
    missing_category = float(n_levels)
    grid = np.full((weeks, 7), -1.0)
    levels: Dict[int, int | None] = {}
    has_missing_day = False
    for day in range(1, days_in_month + 1):
        index = first_weekday + day - 1
        value = day_values.get(day)
        level = None if value is None else level_index(value, breaks)
        levels[day] = level
        if level is None:
            has_missing_day = True
            grid[index // 7, index % 7] = missing_category
        else:
            grid[index // 7, index % 7] = float(level)

    fig, ax = plt.subplots(figsize=(8.2, max(4.2, weeks * 0.72)), dpi=180)
    cmap = mcolors.ListedColormap([*colors, MISSING_COLOR])
    cmap.set_bad("white")
    norm = mcolors.BoundaryNorm(np.arange(-0.5, n_levels + 1.5, 1.0), cmap.N)
    ax.imshow(np.ma.masked_less(grid, 0.0), cmap=cmap, norm=norm, aspect="auto")
    ax.set_xticks(range(7))
    ax.set_xticklabels(["一", "二", "三", "四", "五", "六", "日"], fontsize=10)
    ax.set_yticks(range(weeks))
    ax.set_yticklabels([f"第{i + 1}周" for i in range(weeks)], fontsize=10)
    normalized_title = str(normalize_matplotlib_label_text(title))
    ax.set_title(normalized_title, fontsize=15, fontweight="bold", pad=12)
    for day in range(1, days_in_month + 1):
        index = first_weekday + day - 1
        row, col = index // 7, index % 7
        level = levels.get(day)
        if level is None:
            text, text_color = f"{day}", "#222"
        else:
            text, text_color = f"{day}\n{day_values[day]:g}", text_color_for(colors[level])
        ax.text(col, row, text, ha="center", va="center", fontsize=9, color=text_color)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.set_xticks(np.arange(-0.5, 7, 1), minor=True)
    ax.set_yticks(np.arange(-0.5, weeks, 1), minor=True)
    ax.grid(which="minor", color="white", linewidth=1.4)
    ax.tick_params(which="minor", bottom=False, left=False)

    handles, legend_labels = _calendar_level_legend(breaks, labels, colors, unit)
    if has_missing_day:
        handles.append(Patch(facecolor=MISSING_COLOR, edgecolor="white", label="无数据"))
        legend_labels.append("无数据")
    legend_below(ax, handles=handles, labels=legend_labels, ncols=min(4, len(handles)))
    fig.tight_layout(pad=1.0)
    return _figure_to_base64(fig)


def _calendar_level_legend(
    breaks: Sequence[float], labels: Sequence[str], colors: Sequence[str], unit: str
) -> tuple[List[Patch], List[str]]:
    handles: List[Patch] = []
    texts: List[str] = []
    suffix = f" ({unit})" if unit else ""
    for index, color in enumerate(colors):
        lower = 0.0 if index == 0 else breaks[index - 1]
        if index < len(breaks):
            text = f"{labels[index]} {lower:g}~{breaks[index]:g}{suffix}"
        else:
            text = f"{labels[index]} >{breaks[-1]:g}{suffix}"
        handles.append(Patch(facecolor=color, edgecolor="white"))
        texts.append(text)
    return handles, texts


def _polar_rlabel_angle(theta_radians: "np.ndarray", heights: "np.ndarray", fallback_deg: float = 135.0) -> float:
    """径向刻度标签放在柱体最矮的方向，避免压在高值扇形上。"""
    try:
        if len(theta_radians) == 0 or len(heights) == 0:
            return fallback_deg
        return float(np.rad2deg(float(theta_radians[int(np.argmin(heights))])))
    except Exception:
        return fallback_deg


def _set_rlabel_background(fig, ax, alpha: float = 0.8) -> None:
    """径向刻度标签保持横排并加白色底框，即使贴到色块上也保持可读。"""
    try:
        fig.canvas.draw()
        for text in ax.yaxis.get_ticklabels():
            text.set_rotation(0)
            text.set_bbox(dict(facecolor="white", edgecolor="none", alpha=alpha, pad=1.0))
    except Exception:
        pass


_WIND_ROSE_COMPASS_LABELS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


def _style_wind_rose_frame(ax) -> None:
    """罗盘方位、浅色网格和深色外圈，与报告中的污染玫瑰图样式一致。"""
    ax.set_theta_zero_location("N")
    ax.set_theta_direction(-1)
    ax.set_thetagrids([0, 45, 90, 135, 180, 225, 270, 315], list(_WIND_ROSE_COMPASS_LABELS))
    ax.tick_params(axis="x", labelsize=11, pad=8)
    for label in ax.get_xticklabels():
        label.set_fontweight("bold")
    ax.grid(color="#d9d9d9", linewidth=0.8)
    ax.spines["polar"].set_color("#555555")
    ax.spines["polar"].set_linewidth(1.2)


def _nice_frequency_axis(max_value: float) -> tuple[float, List[float], List[str]]:
    """频次轴取 0.1/0.2/0.25/0.5/1/2/2.5/5… 的整齐间隔，并留一格余量。"""
    target = max(float(max_value), 1e-9)
    steps = (0.1, 0.2, 0.25, 0.5, 1.0, 2.0, 2.5, 5.0, 10.0, 20.0, 25.0, 50.0, 100.0)
    step = next((item for item in steps if target / item <= 7), 100.0)
    axis_max = (math.floor(target / step + 1e-9) + 1) * step
    tick_count = max(1, int(round(axis_max / step)))
    ticks = [step * index for index in range(1, tick_count + 1)]
    if float(step).is_integer():
        decimals = 0
    elif abs(step * 10 - round(step * 10)) < 1e-9:
        decimals = 1
    else:
        decimals = 2
    labels = [
        f"{value:g}" if decimals == 0 else f"{value:.{decimals}f}"
        for value in ticks
    ]
    return axis_max, ticks, labels


def _direction_bin_index(direction: float, direction_bins: int) -> int:
    """把风向归入以罗盘方位为中心的扇区（N 扇区覆盖 348.75°–11.25°）。"""
    bin_width = 360 / direction_bins
    return int((direction % 360 + bin_width / 2) // bin_width) % direction_bins


def _level_frequency_counts(
    wind_directions: Sequence[float],
    wind_speeds: Sequence[float],
    concentrations: Sequence[float],
    direction_bins: int,
    breaks: Sequence[float],
    level_count: int,
) -> tuple[np.ndarray, int]:
    """按方位分箱统计 HJ 633 各级出现次数；无效浓度不参与分母。"""
    counts = np.zeros((direction_bins, level_count), dtype=float)
    total = 0
    for direction, speed, concentration in zip(wind_directions, wind_speeds, concentrations):
        try:
            direction_value = float(direction)
            speed_value = float(speed)
            concentration_value = float(concentration)
        except (TypeError, ValueError):
            continue
        if not (
            math.isfinite(direction_value)
            and math.isfinite(speed_value)
            and math.isfinite(concentration_value)
        ):
            continue
        if speed_value < 0 or concentration_value < 0:
            continue
        level = level_index(concentration_value, breaks)
        if level is None:
            continue
        bin_index = _direction_bin_index(direction_value, direction_bins)
        counts[bin_index, level] += 1
        total += 1
    return counts, total


def _render_level_frequency_wind_rose_image(
    title: str,
    unit: str,
    wind_directions: Sequence[float],
    wind_speeds: Sequence[float],
    concentrations: Sequence[float],
    direction_bins: int,
    scale: Dict[str, Any],
) -> tuple[str, int, Dict[str, Any]]:
    """按方位堆叠 HJ 633 等级频次，径向为该方位观测占全部有效点位的比例。"""
    colors = [str(item) for item in scale["colors"]]
    labels = [str(item) for item in scale["labels"]]
    counts, total = _level_frequency_counts(
        wind_directions=wind_directions,
        wind_speeds=wind_speeds,
        concentrations=concentrations,
        direction_bins=direction_bins,
        breaks=scale["breaks"],
        level_count=len(colors),
    )
    if total <= 0:
        raise ChartDataError("generic_pollutant_wind_rose 没有可渲染的有效数据点。")

    shares = counts / total * 100.0
    bin_width = 360 / direction_bins
    theta = np.deg2rad(np.arange(direction_bins) * bin_width)
    width = np.deg2rad(bin_width * 0.88)
    fig, ax = plt.subplots(figsize=(6.2, 6.2), dpi=180, subplot_kw={"polar": True})
    bottom = np.zeros(direction_bins)
    for level, (color, label) in enumerate(zip(colors, labels)):
        values = shares[:, level]
        ax.bar(theta, values, bottom=bottom, width=width, color=color,
               edgecolor="white", linewidth=0.6, label=label)
        bottom += values

    _style_wind_rose_frame(ax)
    ax.set_title(str(normalize_matplotlib_label_text(title)), fontsize=14, fontweight="bold", pad=18)
    axis_max, ticks, tick_labels = _nice_frequency_axis(float(bottom.max()))
    ax.set_ylim(0, axis_max)
    ax.set_yticks(ticks)
    ax.set_yticklabels(tick_labels, fontsize=9)
    ax.set_rlabel_position(_polar_rlabel_angle(theta, bottom, fallback_deg=200.0))
    ax.text(
        0.5,
        -0.08,
        f"有效点位: {total}；方向分箱: {direction_bins}；径向: 观测频次占比（%）",
        transform=ax.transAxes,
        ha="center",
        va="top",
        fontsize=9,
    )
    handles, legend_labels = _calendar_level_legend(
        [float(item) for item in scale["breaks"]],
        labels,
        colors,
        unit,
    )
    legend_below(ax, handles=handles, labels=legend_labels, ncols=3)
    _set_rlabel_background(fig, ax)
    fig.tight_layout(pad=1.0)
    level_totals = {
        label: round(float(counts[:, level].sum()) / total * 100.0, 1)
        for level, label in enumerate(labels)
    }
    return _figure_to_base64(fig), total, {
        "radial_unit": "%",
        "level_frequency_totals": level_totals,
    }


def _render_generic_wind_rose_image(
    title: str,
    pollutant_name: str,
    unit: str,
    wind_directions: Sequence[float],
    wind_speeds: Sequence[float],
    concentrations: Sequence[float],
    direction_bins: int,
    scale: Dict[str, Any],
    radial_metric: str = "mean_concentration",
) -> tuple[str, int, Dict[str, Any]]:
    if radial_metric == "level_frequency":
        return _render_level_frequency_wind_rose_image(
            title=title,
            unit=unit,
            wind_directions=wind_directions,
            wind_speeds=wind_speeds,
            concentrations=concentrations,
            direction_bins=direction_bins,
            scale=scale,
        )

    valid = []
    for direction, speed, concentration in zip(wind_directions, wind_speeds, concentrations):
        try:
            direction_value = float(direction)
            speed_value = float(speed)
            concentration_value = float(concentration)
        except (TypeError, ValueError):
            continue
        if not (
            math.isfinite(direction_value)
            and math.isfinite(speed_value)
            and math.isfinite(concentration_value)
        ):
            continue
        if speed_value < 0:
            continue
        valid.append((direction_value % 360, speed_value, concentration_value))
    if not valid:
        raise ChartDataError("generic_pollutant_wind_rose 没有可渲染的有效数据点。")

    bin_width = 360 / direction_bins
    bin_sums = [0.0] * direction_bins
    counts = [0] * direction_bins
    for direction, _, concentration in valid:
        index = _direction_bin_index(direction, direction_bins)
        bin_sums[index] += concentration
        counts[index] += 1
    means = [bin_sums[index] / counts[index] if counts[index] else 0.0
             for index in range(direction_bins)]

    theta = np.deg2rad(np.arange(direction_bins) * bin_width)
    radii = np.array(means)
    width = np.deg2rad(bin_width * 0.88)
    fig, ax = plt.subplots(figsize=(6.2, 6.2), dpi=180, subplot_kw={"polar": True})
    # 等级色用 HJ 633-2026 固定六级断点映射，禁止连续色图按数据极值拉伸。
    bar_colors = [level_color(value, scale) for value in means]
    ax.bar(theta, radii, width=width, color=bar_colors, edgecolor="white", linewidth=0.8)
    _style_wind_rose_frame(ax)
    ax.set_title(str(normalize_matplotlib_label_text(title)), fontsize=14, fontweight="bold", pad=18)
    ax.set_rlabel_position(_polar_rlabel_angle(theta, radii))
    ax.tick_params(axis="y", labelsize=9)
    ax.text(
        0.5,
        -0.08,
        f"有效点位: {len(valid)}；方向分箱: {direction_bins}",
        transform=ax.transAxes,
        ha="center",
        va="top",
        fontsize=9,
    )
    handles, legend_labels = _calendar_level_legend(
        [float(item) for item in scale["breaks"]],
        [str(item) for item in scale["labels"]],
        [str(item) for item in scale["colors"]],
        unit,
    )
    legend_below(ax, handles=handles, labels=legend_labels, ncols=3)
    _set_rlabel_background(fig, ax)
    fig.tight_layout(pad=1.0)
    return _figure_to_base64(fig), len(valid), {}


def _extract_wind_rose_arrays(
    records: Sequence[Dict[str, Any]],
    data: Dict[str, Any],
    options: Dict[str, Any],
    pollutant_name: str,
) -> Dict[str, List[Any]]:
    direction_field = data.get("wind_direction_field") or options.get("wind_direction_field")
    speed_field = data.get("wind_speed_field") or options.get("wind_speed_field")
    concentration_field = data.get("concentration_field") or options.get("concentration_field")

    wind_directions: List[float] = []
    wind_speeds: List[float] = []
    concentrations: List[float] = []
    timestamps: List[str] = []

    for record in records:
        try:
            direction = _field_value(record, [direction_field, "wind_direction_10m", "wind_direction", "WD", "wd", "direction", "风向"])
            speed = _field_value(record, [speed_field, "wind_speed_10m", "wind_speed", "WS", "ws", "speed", "风速"])
            concentration = _field_value(
                record,
                [concentration_field, pollutant_name, pollutant_name.replace(".", ""), "concentration", "conc", "浓度"],
            )
            wind_directions.append(float(direction))
            wind_speeds.append(float(speed))
            concentrations.append(float(concentration))
            timestamp = record.get("timestamp") or record.get("time") or record.get("date")
            if timestamp is not None:
                timestamps.append(str(timestamp))
        except (KeyError, TypeError, ValueError):
            continue

    return {
        "wind_directions": wind_directions,
        "wind_speeds": wind_speeds,
        "concentrations": concentrations,
        "timestamps": timestamps,
    }


def _extract_wind_arrays(
    records: Sequence[Dict[str, Any]], data: Dict[str, Any], options: Dict[str, Any]
) -> Dict[str, List[float]]:
    direction_field = data.get("wind_direction_field") or options.get("wind_direction_field")
    speed_field = data.get("wind_speed_field") or options.get("wind_speed_field")
    wind_directions: List[float] = []
    wind_speeds: List[float] = []
    for record in records:
        try:
            direction = _field_value(record, [direction_field, "wind_direction_10m", "wind_direction", "WD", "wd", "direction", "风向"])
            speed = _field_value(record, [speed_field, "wind_speed_10m", "wind_speed", "WS", "ws", "speed", "风速"])
            wind_directions.append(float(direction))
            wind_speeds.append(float(speed))
        except (KeyError, TypeError, ValueError):
            continue
    return {"wind_directions": wind_directions, "wind_speeds": wind_speeds}


def _speed_bins(value: Any) -> List[tuple[str, float, float]]:
    default = [("<0.5", 0.0, 0.5), ("0.5-1", 0.5, 1.0), ("1-2", 1.0, 2.0),
               ("2-3", 2.0, 3.0), ("3-5", 3.0, 5.0), (">=5", 5.0, float("inf"))]
    if not isinstance(value, list) or not value:
        return default
    result = []
    for item in value:
        if not isinstance(item, (list, tuple)) or len(item) != 3:
            continue
        try:
            result.append((str(item[0]), float(item[1]), float(item[2])))
        except (TypeError, ValueError):
            continue
    return result or default


def _render_wind_rose_image(
    title: str,
    wind_directions: Sequence[float],
    wind_speeds: Sequence[float],
    direction_bins: int,
    speed_bins: Sequence[tuple[str, float, float]],
) -> tuple[str, int, int]:
    valid = [(float(direction) % 360, float(speed)) for direction, speed in zip(wind_directions, wind_speeds)
             if math.isfinite(float(direction)) and math.isfinite(float(speed)) and float(speed) >= 0]
    if not valid:
        raise ChartDataError("wind_rose 没有可渲染的有效数据点。")
    bin_width = 360.0 / direction_bins
    counts = [[0 for _ in range(direction_bins)] for _ in speed_bins]
    calm_count = 0
    for direction, speed in valid:
        matched = False
        for speed_index, (_, lower, upper) in enumerate(speed_bins):
            if lower <= speed < upper:
                direction_index = int((direction + bin_width / 2) // bin_width) % direction_bins
                counts[speed_index][direction_index] += 1
                matched = True
                if speed < 0.5:
                    calm_count += 1
                break
        if not matched:
            continue

    total = len(valid)
    theta = np.deg2rad(np.arange(direction_bins) * bin_width)
    width = np.deg2rad(bin_width * 0.88)
    fig, ax = plt.subplots(figsize=(6.4, 6.4), dpi=180, subplot_kw={"polar": True})
    colors = ["#bdbdbd", "#9ecae1", "#6baed6", "#4292c6", "#2171b5", "#084594"]
    bottom = np.zeros(direction_bins)
    for speed_index, (label, _, _) in enumerate(speed_bins):
        values = np.array(counts[speed_index], dtype=float) / total * 100
        ax.bar(theta, values, width=width, bottom=bottom, color=colors[speed_index % len(colors)],
               edgecolor="white", linewidth=0.5, label=f"{label} m/s")
        bottom += values
    ax.set_theta_zero_location("N")
    ax.set_theta_direction(-1)
    ax.set_title(str(normalize_matplotlib_label_text(title)), fontsize=14, fontweight="bold", pad=18)
    ax.set_rlabel_position(_polar_rlabel_angle(theta, bottom))
    ax.set_ylabel("频率 (%)", labelpad=28)
    ax.tick_params(labelsize=9)
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, -0.18), ncol=3, fontsize=8, frameon=False)
    ax.text(0.5, -0.29, f"有效点位: {total}；静风(<0.5 m/s): {calm_count} ({calm_count / total * 100:.1f}%)；方向分箱: {direction_bins}",
            transform=ax.transAxes, ha="center", va="top", fontsize=8)
    _set_rlabel_background(fig, ax)
    fig.tight_layout(pad=1.0)
    return _figure_to_base64(fig), total, calm_count


def _field_value(record: Dict[str, Any], candidates: Sequence[Any]) -> Any:
    for candidate in candidates:
        if isinstance(candidate, str) and candidate in record:
            return record[candidate]
    raise KeyError("missing field")


def _number_sequence(values: Any) -> List[float]:
    if not isinstance(values, list):
        return []
    numbers: List[float] = []
    for value in values:
        try:
            numbers.append(float(value))
        except (TypeError, ValueError):
            continue
    return numbers


def _int_option(data: Dict[str, Any], options: Dict[str, Any], key: str) -> int | None:
    value = data.get(key, options.get(key))
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _bool_option(data: Dict[str, Any], options: Dict[str, Any], key: str, default: bool = False) -> bool:
    value = data.get(key, options.get(key, default))
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "on"}
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _cache_base64_image(image_base64: str, chart_id: str, title: str) -> Dict[str, Any]:
    cached = get_image_cache().save(image_base64, chart_id=chart_id)
    return {
        "id": cached["image_id"],
        "image_id": cached["image_id"],
        "title": title,
        "type": "image",
        "url": cached["url"],
        "image_url": cached["url"],
        "local_path": cached["local_path"],
        "size_kb": cached["size_kb"],
    }


def _figure_to_base64(fig) -> str:
    buffer = BytesIO()
    apply_font_to_figure(fig, normalize_matplotlib_label_text)
    fig.savefig(buffer, format="png", bbox_inches="tight", dpi=180)
    plt.close(fig)
    return base64.b64encode(buffer.getvalue()).decode("utf-8")
