"""风玫瑰六级色阶阈值与统一 HJ 633-2026 标准的一致性守门。

pollutant_color_scales 曾本地维护阈值表并与统一标准漂移
（PM2.5 良界 75、PM10 良界 150 为旧标准值），现统一派生自
app.utils.environment_charts；本测试同时用硬编码值与派生关系双保险。
"""

import matplotlib.colors as mcolors
import pytest

from app.tools.visualization.pollutant_color_scales import (
    POLLUTANT_THRESHOLDS,
    SIX_LEVEL_COLORS,
    get_color_level_info,
    get_pollutant_thresholds,
)
from app.utils.environment_charts import AQI_COLORS, get_six_level_scale


def test_six_level_thresholds_match_hj633_2026_breakpoints():
    assert POLLUTANT_THRESHOLDS["PM2.5"] == [0, 35, 60, 115, 150, 250]
    assert POLLUTANT_THRESHOLDS["PM10"] == [0, 50, 120, 250, 350, 420]


def test_six_level_thresholds_derive_from_shared_standard():
    """全部界限必须等于共享标准六级断点补 0 下界，防止本地副本再度漂移。"""
    for pollutant, thresholds in POLLUTANT_THRESHOLDS.items():
        scale = get_six_level_scale(pollutant=pollutant)
        assert thresholds == [0.0] + [float(bound) for bound in scale["breaks"]]


def test_o3_uses_eight_hour_breakpoints():
    assert get_pollutant_thresholds("O3") == [0, 100, 160, 215, 265, 800]


def test_subscripted_alias_resolves_like_wind_rose_tool_input():
    assert get_pollutant_thresholds("PM2_5") == POLLUTANT_THRESHOLDS["PM2.5"]


def test_unknown_pollutant_fails_with_supported_list():
    with pytest.raises(ValueError) as exc_info:
        get_pollutant_thresholds("苯并[a]芘")
    message = str(exc_info.value)
    assert "PM2.5、PM10" in message
    assert "μg/m³" in message


def test_six_level_colors_match_appendix_a_palette():
    assert SIX_LEVEL_COLORS == [mcolors.to_rgb(color) for color in AQI_COLORS]


@pytest.mark.parametrize(
    "pollutant,concentration,level_name",
    [
        ("PM2.5", 60, "良"),          # 新标准收严：60 归良（旧标准 75 界内）
        ("PM2.5", 61, "轻度污染"),
        ("PM10", 120, "良"),
        ("PM10", 121, "轻度污染"),
        ("PM2.5", 500, "严重污染"),
    ],
)
def test_level_info_uses_unified_boundaries(pollutant, concentration, level_name):
    info = get_color_level_info(pollutant, concentration)
    assert info["level_name"] == level_name
    assert info["thresholds"] == POLLUTANT_THRESHOLDS[pollutant]
