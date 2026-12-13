"""
污染物色阶配置 - 统一复用 HJ 633-2026 六级标准（单一来源）

六级断点与配色统一派生自 app.utils.environment_charts
（标准配置 backend/config/environment_chart_standards.json 的
iaqi_2026 / aqi_colors），本模块不再维护本地阈值表，避免与城市边界地图、
generic_pollutant_wind_rose 等图表的六级配色漂移。

支持6色阶模式：
1. 绿色 (0,228,0) - 优
2. 黄色 (255,255,0) - 良
3. 橙色 (255,126,0) - 轻度污染
4. 红色 (255,0,0) - 中度污染
5. 紫色 (153,0,76) - 重度污染
6. 褐红色 (126,0,35) - 严重污染
"""

from typing import Dict, List
import matplotlib.colors as mcolors
import structlog

from app.utils.environment_charts import AQI_COLORS, AQI_LABELS, get_six_level_scale

logger = structlog.get_logger()


# 6色阶颜色定义（RGB 0-1 浮点；appendix-A 调色板，与 AQI 渲染同源）
SIX_LEVEL_COLORS = [mcolors.to_rgb(color) for color in AQI_COLORS]

# 内置六级分级的标准污染物（日平均口径；O3 为日最大8小时平均；CO 单位 mg/m³）
_STANDARD_POLLUTANTS = ("PM2.5", "PM10", "O3", "SO2", "NO2", "CO")

# 等级对应的中文颜色名（展示用，非标准数据）
_COLOR_NAMES = ('绿色', '黄色', '橙色', '红色', '紫色', '褐红色')


def _six_level_bounds(pollutant_name: str) -> List[float]:
    """
    取统一标准的六级界限（含 0 下界，共 6 个界限，对应：优-良-轻度-中度-重度-严重）。

    Raises:
        ValueError: 未内置该指标的 HJ 633-2026 六级分级。
    """
    scale = get_six_level_scale(pollutant=pollutant_name)
    return [0.0] + [float(bound) for bound in scale["breaks"]]


# 污染物六级浓度界限（μg/m³，CO 为 mg/m³），派生自统一标准配置，勿在本地改数
POLLUTANT_THRESHOLDS: Dict[str, List[float]] = {
    name: _six_level_bounds(name) for name in _STANDARD_POLLUTANTS
}


def get_six_level_colormap():
    """
    创建6色阶的LinearSegmentedColormap

    Returns:
        matplotlib colormap对象
    """
    return mcolors.LinearSegmentedColormap.from_list(
        'pollution_six_level',
        SIX_LEVEL_COLORS,
        N=256  # 插值到256个颜色级别
    )


def get_pollutant_thresholds(pollutant_name: str) -> List[float]:
    """
    获取污染物的6级阈值（统一标准派生，勿在本地维护副本）

    Args:
        pollutant_name: 污染物名称（如'PM2.5'、'PM2_5'、'O3'、'AQI'）

    Returns:
        6个界限值列表 [0, 良界, 轻度界, 中度界, 重度界, 严重界]

    Raises:
        ValueError: 未内置该指标的六级分级；错误信息列明支持的指标，便于一步纠正。
    """
    try:
        return _six_level_bounds(pollutant_name)
    except ValueError as exc:
        logger.warning(
            "pollutant_thresholds_not_found",
            pollutant=pollutant_name,
            supported=list(POLLUTANT_THRESHOLDS),
        )
        raise ValueError(
            f"六级着色未内置该指标的 HJ 633-2026 分级：{str(exc).rstrip('。')}。"
            f"支持的指标：{'、'.join(_STANDARD_POLLUTANTS)}（或 AQI）；"
            "浓度单位为 μg/m³（CO 为 mg/m³，O3 按 8 小时平均口径）"
        ) from exc


def get_six_level_norm(pollutant_name: str, data_min: float, data_max: float):
    """
    创建6级归一化对象（用于matplotlib的contourf）

    设计原则：色阶始终显示完整的6级阈值范围，不受数据范围影响。
    即使数据只覆盖部分浓度区间，颜色条仍显示完整的标准限值。

    Args:
        pollutant_name: 污染物名称
        data_min: 数据最小值（仅用于验证，不修改bounds）
        data_max: 数据最大值（仅用于验证，不修改bounds）

    Returns:
        matplotlib.colors.BoundaryNorm对象
    """
    thresholds = get_pollutant_thresholds(pollutant_name)

    # 使用完整的阈值范围，不根据数据范围截断
    # 这样即使数据只覆盖"优"和"良"，颜色条仍显示全部6个等级
    bounds = thresholds[:]

    return mcolors.BoundaryNorm(bounds, ncolors=256)


def get_color_level_info(pollutant_name: str, concentration: float) -> Dict:
    """
    获取特定浓度值对应的等级信息

    Args:
        pollutant_name: 污染物名称
        concentration: 浓度值

    Returns:
        包含等级、颜色、描述的字典
    """
    thresholds = get_pollutant_thresholds(pollutant_name)

    # 确定等级
    level = 0
    for i, threshold in enumerate(thresholds[1:], 1):
        if concentration <= threshold:
            level = i - 1
            break
    else:
        level = 5

    rgb = SIX_LEVEL_COLORS[level]
    return {
        'level': level,
        'level_name': AQI_LABELS[level],
        'color_name': _COLOR_NAMES[level],
        'rgb': tuple(int(round(channel * 255)) for channel in rgb),
        'thresholds': thresholds
    }


def create_custom_colormap(pollutant_name: str, data_min: float, data_max: float):
    """
    创建针对特定污染物的自定义色阶映射

    Args:
        pollutant_name: 污染物名称
        data_min: 数据最小值
        data_max: 数据最大值

    Returns:
        (colormap, norm) 元组
    """
    cmap = get_six_level_colormap()
    norm = get_six_level_norm(pollutant_name, data_min, data_max)

    logger.info(
        "custom_colormap_created",
        pollutant=pollutant_name,
        data_range=(data_min, data_max),
        thresholds=get_pollutant_thresholds(pollutant_name)
    )

    return cmap, norm


# 为了兼容性，导出一些别名
POLLUTANT_SIX_LEVEL_COLORS = SIX_LEVEL_COLORS
POLLUTANT_SIX_LEVEL_THRESHOLDS = POLLUTANT_THRESHOLDS
