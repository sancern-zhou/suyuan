"""Deterministic matplotlib charts for Jiangxi noise evidence packages.

The platform exposes no dedicated noise renderer, so the evidence package draws
its own figures with the governed report theme. Charts never invent values:
missing series are skipped and the gap is reported back to the caller.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt
import numpy as np
from app.utils.font_utils import configure_chinese_font, get_font_manager
from app.utils.chart_theme import SERIES_COLORS

DPI = 240
FIG_WIDTH = 5.8

COLORS = {
    "primary": "#1F5C99",
    "secondary": "#9FB6CC",
    "muted": "#C8CFD8",
    "warning": "#D35400",
    "danger": "#C0392B",
    "positive": "#1E8449",
    "grid": "#E6EAEE",
    "title": "#1E2A36",
    "body": "#2C2C2A",
    "axis": "#5F5E5A",
    "tick": "#888780",
    "note": "#B4B2A9",
}
FONT_SIZES = {"title": 14.0, "axis": 11.0, "data_label": 10.5, "tick": 9.8, "note": 8.5}


_PREFERRED_FONTS = (
    "NotoSansCJK-Regular.ttc",
    "GB_XBS_GB18030.TTF",
    "GB_XBS_GBT2312.TTF",
    "NotoSansCJKsc-Regular.otf",
    "DroidSansFallbackFull.ttf",
    "uming.ttc",
)
_STYLE_APPLIED = False


def apply_style() -> None:
    """Register every available CJK font and order them by glyph coverage.

    The bundled display font (FZ 小标宋) lacks rare place-name glyphs such as
    “堎”, so station and city labels must fall back to a full-coverage CJK font
    instead of rendering tofu boxes.
    """
    global _STYLE_APPLIED
    if _STYLE_APPLIED:
        return
    from matplotlib import font_manager as fm

    try:
        configure_chinese_font()
    except Exception:  # noqa: BLE001
        pass
    paths = [path for path in get_font_manager().FONT_FILE_PATHS if path.exists()]
    paths.sort(key=lambda path: next(
        (index for index, name in enumerate(_PREFERRED_FONTS) if path.name == name),
        len(_PREFERRED_FONTS),
    ))
    family: list[str] = []
    for font_path in paths:
        try:
            fm.fontManager.addfont(str(font_path))
            name = fm.FontProperties(fname=str(font_path)).get_name()
        except Exception:  # noqa: BLE001 - unusable font file, keep trying
            continue
        if name not in family:
            family.append(name)
    if family:
        plt.rcParams["font.family"] = "sans-serif"
        plt.rcParams["font.sans-serif"] = family
    plt.rcParams["axes.unicode_minus"] = False
    _STYLE_APPLIED = True


def _style(ax: Any, *, title: str, xlabel: str = "", ylabel: str = "") -> None:
    ax.set_title(title, color=COLORS["title"], fontsize=FONT_SIZES["title"], pad=10)
    if xlabel:
        ax.set_xlabel(xlabel, color=COLORS["axis"], fontsize=FONT_SIZES["axis"])
    if ylabel:
        ax.set_ylabel(ylabel, color=COLORS["axis"], fontsize=FONT_SIZES["axis"])
    ax.tick_params(colors=COLORS["tick"], labelsize=FONT_SIZES["tick"])
    ax.grid(True, axis="y", color=COLORS["grid"], linewidth=0.6)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(COLORS["muted"])


def _save(fig: Any, path: Path) -> str:
    fig.savefig(path, dpi=DPI, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path.name


def _finite(values: list[Any]) -> list[float | None]:
    result: list[float | None] = []
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            result.append(None)
            continue
        result.append(number if np.isfinite(number) else None)
    return result


def render_rate_trend(
    path: Path,
    *,
    labels: list[str],
    day_rates: list[Any],
    night_rates: list[Any],
    title: str,
    xlabel: str,
) -> dict[str, Any]:
    day, night = _finite(day_rates), _finite(night_rates)
    if not labels or (all(v is None for v in day) and all(v is None for v in night)):
        return {"rendered": False, "reason": "达标率序列全部缺测"}
    apply_style()
    fig, ax = plt.subplots(figsize=(FIG_WIDTH, 3.2))
    x = np.arange(len(labels))
    for series, color, name, marker in (
        (day, COLORS["primary"], "昼间达标率", "o"),
        (night, COLORS["warning"], "夜间达标率", "s"),
    ):
        ys = np.array([np.nan if v is None else v for v in series], dtype=float)
        ax.plot(x, ys, color=color, linewidth=1.6, marker=marker, markersize=4, label=name)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=FONT_SIZES["tick"])
    ax.set_ylim(0, 105)
    _style(ax, title=title, xlabel=xlabel, ylabel="达标率（%）")
    ax.legend(frameon=False, fontsize=FONT_SIZES["tick"], loc="lower left", ncol=2)
    return {"rendered": True, "name": _save(fig, path),
            "point_count": int(sum(v is not None for v in day + night))}


def render_level_trend(
    path: Path,
    *,
    labels: list[str],
    day_levels: list[Any],
    night_levels: list[Any],
    title: str,
    xlabel: str,
) -> dict[str, Any]:
    day, night = _finite(day_levels), _finite(night_levels)
    if not labels or (all(v is None for v in day) and all(v is None for v in night)):
        return {"rendered": False, "reason": "声级序列全部缺测"}
    apply_style()
    fig, ax = plt.subplots(figsize=(FIG_WIDTH, 3.2))
    x = np.arange(len(labels))
    for series, color, name, marker in (
        (day, COLORS["primary"], "昼间 Ld", "o"),
        (night, COLORS["secondary"], "夜间 Ln", "s"),
    ):
        ys = np.array([np.nan if v is None else v for v in series], dtype=float)
        ax.plot(x, ys, color=color, linewidth=1.6, marker=marker, markersize=4, label=name)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, fontsize=FONT_SIZES["tick"])
    _style(ax, title=title, xlabel=xlabel, ylabel="等效声级（dB(A)）")
    ax.legend(frameon=False, fontsize=FONT_SIZES["tick"], loc="lower left", ncol=2)
    return {"rendered": True, "name": _save(fig, path),
            "point_count": int(sum(v is not None for v in day + night))}


def render_city_ranking(
    path: Path,
    *,
    cities: list[str],
    day_rates: list[Any],
    night_rates: list[Any],
    title: str,
) -> dict[str, Any]:
    if not cities:
        return {"rendered": False, "reason": "无地市数据"}
    day, night = _finite(day_rates), _finite(night_rates)
    order = sorted(range(len(cities)), key=lambda i: (-1 if day[i] is None else day[i]))
    height = max(2.6, 0.28 * len(cities) + 1.2)
    apply_style()
    fig, ax = plt.subplots(figsize=(FIG_WIDTH, height))
    y = np.arange(len(order))
    values_day = [np.nan if day[i] is None else day[i] for i in order]
    values_night = [np.nan if night[i] is None else night[i] for i in order]
    height_bar = 0.38
    ax.barh(y + height_bar / 2, values_day, height_bar, color=COLORS["primary"], label="昼间达标率")
    ax.barh(y - height_bar / 2, values_night, height_bar, color=COLORS["secondary"], label="夜间达标率")
    ax.set_yticks(y)
    ax.set_yticklabels([cities[i] for i in order], fontsize=FONT_SIZES["tick"])
    ax.invert_yaxis()
    ax.set_xlim(0, 105)
    _style(ax, title=title, xlabel="达标率（%）")
    ax.grid(True, axis="x", color=COLORS["grid"], linewidth=0.6)
    ax.grid(False, axis="y")
    ax.legend(frameon=False, fontsize=FONT_SIZES["tick"], loc="lower right", ncol=2)
    return {"rendered": True, "name": _save(fig, path), "city_count": len(order)}


def render_function_area(
    path: Path,
    *,
    areas: list[str],
    day_rates: list[Any],
    night_rates: list[Any],
    titles: dict[str, str],
    title: str,
) -> dict[str, Any]:
    if not areas:
        return {"rendered": False, "reason": "无功能区数据"}
    day, night = _finite(day_rates), _finite(night_rates)
    apply_style()
    fig, ax = plt.subplots(figsize=(FIG_WIDTH, 3.2))
    x = np.arange(len(areas))
    width = 0.36
    day_plot = [np.nan if v is None else v for v in day]
    night_plot = [np.nan if v is None else v for v in night]
    bars_day = ax.bar(x - width / 2, day_plot, width, color=COLORS["primary"], label="昼间达标率")
    bars_night = ax.bar(x + width / 2, night_plot, width, color=COLORS["secondary"], label="夜间达标率")
    for bars, values in ((bars_day, day_plot), (bars_night, night_plot)):
        for bar, value in zip(bars, values):
            if value is None or not np.isfinite(value):
                continue
            ax.annotate(f"{value:.1f}", (bar.get_x() + bar.get_width() / 2, value),
                        ha="center", va="bottom", fontsize=FONT_SIZES["note"], color=COLORS["body"])
    ax.set_xticks(x)
    ax.set_xticklabels([titles.get(area, area) for area in areas], fontsize=FONT_SIZES["tick"])
    ax.set_ylim(0, 110)
    _style(ax, title=title, ylabel="达标率（%）")
    ax.legend(frameon=False, fontsize=FONT_SIZES["tick"], loc="lower right", ncol=2)
    return {"rendered": True, "name": _save(fig, path), "area_count": len(areas)}


def render_source_structure(
    path: Path,
    *,
    labels: list[str],
    counts: list[Any],
    title: str,
) -> dict[str, Any]:
    pairs = [(label, value) for label, value in zip(labels, _finite(counts))
             if value is not None and value > 0]
    if not pairs:
        return {"rendered": False, "reason": "声源结构计数全为缺测或零"}
    names = [item[0] for item in pairs]
    values = [item[1] for item in pairs]
    apply_style()
    fig, ax = plt.subplots(figsize=(FIG_WIDTH, 3.4))
    colors = [SERIES_COLORS[index % len(SERIES_COLORS)] for index in range(len(values))]
    wedges, _ = ax.pie(values, colors=colors, startangle=90, counterclock=False,
                       wedgeprops={"linewidth": 0.8, "edgecolor": "white"})
    total = sum(values)
    ax.legend(wedges, [f"{name} {value:.0f}次（{value / total * 100:.1f}%）"
                       for name, value in pairs],
              frameon=False, fontsize=FONT_SIZES["tick"], loc="center left",
              bbox_to_anchor=(1.0, 0.5))
    ax.set_title(title, color=COLORS["title"], fontsize=FONT_SIZES["title"], pad=10)
    return {"rendered": True, "name": _save(fig, path), "category_count": len(pairs),
            "total_count": total}


def render_exceedance_ranking(
    path: Path,
    *,
    stations: list[str],
    values: list[Any],
    title: str,
    unit: str = "dB",
) -> dict[str, Any]:
    pairs = [(name, value) for name, value in zip(stations, _finite(values))
             if value is not None and value > 0]
    if not pairs:
        return {"rendered": False, "reason": "无超标记录"}
    pairs.sort(key=lambda item: item[1])
    height = max(2.4, 0.3 * len(pairs) + 1.0)
    apply_style()
    fig, ax = plt.subplots(figsize=(FIG_WIDTH, height))
    y = np.arange(len(pairs))
    ax.barh(y, [item[1] for item in pairs], 0.55, color=COLORS["danger"])
    ax.set_yticks(y)
    ax.set_yticklabels([item[0] for item in pairs], fontsize=FONT_SIZES["tick"])
    _style(ax, title=title, xlabel=f"超出功能区限值（{unit}）")
    ax.grid(True, axis="x", color=COLORS["grid"], linewidth=0.6)
    ax.grid(False, axis="y")
    return {"rendered": True, "name": _save(fig, path), "station_count": len(pairs)}
