"""PM 与 VOCs 共用计算流程时仍须遵守各自的数据契约。"""

from types import SimpleNamespace

import numpy as np
import pytest

from app.tools.analysis.calculate_pm_pmf import calculator, quality_control
from app.tools.analysis.calculate_vocs_pmf.calculator import PMFCalculator as VOCsCalculator


@pytest.fixture
def samples(monkeypatch):
    # 单独验证计算器收到标准化数据之后的行为。
    identity = SimpleNamespace(standardize=lambda data: data)
    monkeypatch.setattr(calculator, "get_data_standardizer", lambda: identity)
    return [
        {
            "time": f"2026-06-01 {hour:02d}:00:00",
            "components": {"A": 1, "B": -1, "C": None},
            "species_data": {"X": 2, "Y": 3, "Z": 0},
        }
        for hour in range(10)
    ]


@pytest.mark.parametrize("vocs", [False, True])
def test_pmf_input_priority_and_result_fields(samples, vocs, monkeypatch):
    model = VOCsCalculator() if vocs else calculator.PMFCalculator()
    report = {
        "kmo": {"kmo": 0.75}, "bartlett": {"passed": True},
        "overall_quality": {"grade": "A"}, "preprocessing": {"score": 90},
    }

    def fit(matrix, rank, max_iter):
        assert (rank, max_iter) == (1, 20)
        np.testing.assert_array_equal(matrix, [[2, 3, 0] if vocs else [1, 0.01, 0.01]] * 10)
        return {"success": True, "W_matrix": [[1]] * 10, "H_matrix": [[1, 2, 3]]}

    monkeypatch.setattr(quality_control, "NIMFAWrapper",
                        lambda: SimpleNamespace(available=True, run_nimfa_pmf=fit))
    monkeypatch.setattr(quality_control, "PMFQualityController",
                        lambda: SimpleNamespace(run_quality_control=lambda *_: report))
    result = model.calculate(samples, rank=1, max_iter=20)
    assert result["success"], result
    assert result["pollutant"] == ("VOCs" if vocs else "PM2.5")
    assert list(result["factor_loadings"]["因子1"]) == list("XYZ" if vocs else "ABC")
    if vocs:
        assert "timeseries" not in result
        assert "H_matrix" not in result["nimfa_details"]
        assert result["quality_control"] == {
            "kmo": 0.75, "bartlett_passed": True, "overall_quality": "A", "preprocessing_score": 90,
        }
    else:
        assert len(result["timeseries"]) == 10
        assert result["nimfa_details"]["H_matrix"] == [[1, 2, 3]]
        assert result["quality_control"] == report


@pytest.mark.parametrize("model", [calculator.PMFCalculator, VOCsCalculator])
def test_pmf_flat_rows_and_minimum_samples(samples, model):
    calc = model()
    assert not calc._validate_data(samples[:9])["valid"]
    assert calc._validate_data(samples)["valid"]
    matrix, names, times = calc._preprocess_data([
        {"timestamp": "first", "station_name": "S", "X": 1},
        {"time": "second", "station_code": "10", "Y": 3},
    ])
    assert names == ["X", "Y"]
    assert times == ["first", "second"]
    np.testing.assert_array_equal(matrix, [[1, 0], [0, 3]])
