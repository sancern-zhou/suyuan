"""空气质量单项指数/综合指数固定计算口径测试。"""

from types import SimpleNamespace

import pytest

from app.tools.utility.execute_python_tool import ExecutePythonTool
from app.utils.air_quality_index import (
    ConcentrationPrecisionError,
    calculate_air_quality_index,
    calculate_single_index,
)


CONCENTRATIONS = {
    "PM2_5": 41.78,
    "PM10": 63.4,
    "SO2": 5.9,
    "NO2": 15.69,
    "CO": "0.800",
    "O3_8h": 153.8,
}


def test_fixed_pipeline_rounds_concentration_index_and_composite():
    result = calculate_air_quality_index(
        CONCENTRATIONS, standard="new", data_type="statistical_data"
    )

    assert result["concentrations"] == {
        "PM2_5": 41.8,
        "PM10": 63.4,
        "SO2": 5.9,
        "NO2": 15.7,
        "CO": 0.8,
        "O3_8h": 153.8,
    }
    assert result["single_indices"] == {
        "PM2_5": 1.393,
        "PM10": 1.057,
        "SO2": 0.098,
        "NO2": 0.392,
        "CO": 0.2,
        "O3_8h": 0.961,
    }
    assert result["weighted_indices"] == {
        "PM2_5": 4.179,
        "PM10": 1.057,
        "SO2": 0.098,
        "NO2": 0.784,
        "CO": 0.2,
        "O3_8h": 1.922,
    }
    assert result["composite_index"] == 8.24
    assert result["complete"] is True
    assert result["missing_pollutants"] == []


def test_old_standard_uses_equal_weights_and_old_rounding():
    result = calculate_air_quality_index(CONCENTRATIONS, standard="old")

    assert result["data_type"] == "statistical_data_old"
    assert set(result["weights"].values()) == {1}
    assert result["complete"] is True


def test_concentration_rounding_uses_half_even():
    result = calculate_air_quality_index(
        {"PM2_5": 42.5, "PM10": 41.5}, standard="new", data_type="raw_data"
    )

    assert result["concentrations"]["PM2_5"] == 42.0
    assert result["concentrations"]["PM10"] == 42.0
    assert result["complete"] is False
    assert set(result["missing_pollutants"]) == {"SO2", "NO2", "CO", "O3_8h"}


def test_single_index_accepts_alias_keys():
    assert calculate_single_index(41.78, "PM2.5", data_type="statistical_data") == 1.393
    assert calculate_single_index(153.8, "O3", data_type="statistical_data") == 0.961


def test_unknown_standard_or_pollutant_rejected():
    with pytest.raises(ValueError):
        calculate_air_quality_index(CONCENTRATIONS, standard="future")
    with pytest.raises(ValueError):
        calculate_air_quality_index({"NOx": 10}, standard="new")


@pytest.mark.asyncio
async def test_execute_python_injects_fixed_calculation_helper(tmp_path):
    context = SimpleNamespace(
        data_manager=SimpleNamespace(memory=SimpleNamespace(
            session=SimpleNamespace(data_dir=tmp_path))),
        available_file_paths=[],
        authorized_input_paths=[],
    )
    result = await ExecutePythonTool().execute(
        context=context,
        code="""
result = calculate_air_quality_index(
    {"PM2_5": 41.78, "PM10": 63.4, "SO2": 5.9, "NO2": 15.69, "CO": "0.800", "O3_8h": 153.8},
    standard='new', data_type='statistical_data',
)
print('COMPOSITE', result['composite_index'])
print('PM25_INDEX', result['single_indices']['PM2_5'])
""",
    )

    assert result["success"] is True, result
    assert "COMPOSITE 8.24" in result["data"]["output"]
    assert "PM25_INDEX 1.393" in result["data"]["output"]


def test_insufficient_concentration_precision_rejected():
    with pytest.raises(ConcentrationPrecisionError) as error:
        calculate_air_quality_index(
            {"CO": 0.8}, standard="new", data_type="statistical_data"
        )
    message = str(error.value)
    assert "CO" in message and "2 位" in message and "不要先自行修约" in message

    with pytest.raises(ConcentrationPrecisionError):
        calculate_single_index(42, "PM2_5", data_type="statistical_data")

    assert calculate_single_index(42, "PM2_5", data_type="raw_data") == 1.4
