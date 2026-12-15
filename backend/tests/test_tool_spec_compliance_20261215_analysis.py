"""2026-12-15 工具合规整改·分析组回归（规范：backend/docs/query-tool-development.md）。

覆盖 A1-A8 遗留项：PMF partial/empty/截断声明、VOCs PMF 异常捕获、水溶性离子
partial/零离子列/落盘清单、地壳元素缺测不填零、微量元素 Taylor partial、气象轨迹
时间解析/空端点/完整性、轨迹源清单 partial/真实窗口/落盘声明/重试统计、ML 预测
时间基准与 failed 信封。固定输入 + 假上游，不访问网络。
"""

import math
from datetime import datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest


# ---------------------------------------------------------------------------
# 公共假上下文
# ---------------------------------------------------------------------------

class _FakeHandle:
    schema = "particulate_unified"
    record_count = 12
    file_path = "particulate_unified:fake"

    def is_compatible_with(self, schema):
        return schema in ("particulate", "particulate_unified", "particulate_analysis")

    def validate_for_pmf(self):
        return True, None


class _FakeVocsHandle(_FakeHandle):
    schema = "vocs_unified"
    file_path = "vocs_unified:v1"

    def is_compatible_with(self, schema):
        return schema in ("vocs", "vocs_unified")


def _ion_samples(count=12):
    return [
        {
            "timestamp": f"2026-12-24 {h % 24:02d}:00:00",
            "components": {
                "SO4": 8.0 + (i % 4),
                "NO3": 5.0 + (i % 3),
                "NH4": 12.0 + (i % 5),
                "Ca": 0.16 + (i % 2) * 0.01,
                "Mg": 0.02,
                "K": 0.5,
                "Na": 0.6,
                "Cl": 0.3,
            },
            "PM2.5": 40.0 + (i % 6),
        }
        for i, h in enumerate(range(1, count + 1))
    ]


class _PMFContext:
    """calculate_pm_pmf / calculate_vocs_pmf 的假 ExecutionContext。"""

    def __init__(self, store, handles=None, gas_error=None):
        self._store = store
        self._handles = handles or {}
        self.gas_error = gas_error
        self.session_id = "test-session"

    def get_handle(self, file_path):
        if file_path not in self._store:
            raise KeyError(file_path)
        return self._handles.get(file_path, _FakeHandle())

    def get_data(self, file_path, expected_schema=None):
        if file_path not in self._store:
            raise KeyError(file_path)
        if self.gas_error and file_path.endswith("gas"):
            raise RuntimeError(self.gas_error)
        return self._store[file_path]

    def save_data(self, data, schema, metadata):
        return f"{schema}:saved1"


def _fake_pmf_result(sources_count, timeseries_rows=12):
    contributions = {
        f"因子{i + 1}": pct
        for i, pct in enumerate([50.0, 30.0, 20.0][:sources_count])
    }
    return {
        "success": True,
        "sources": [{"name": f"因子{i + 1}"} for i in range(sources_count)],
        "source_contributions": contributions,
        "source_concentrations": {k: 1.0 for k in contributions},
        "factor_loadings": {f"因子{i + 1}": {"SO4": 0.9} for i in range(sources_count)},
        "performance": {"R2": 0.95, "q_value": 1.0, "convergence_iterations": 10},
        "timeseries": [
            {"timestamp": f"2026-12-01 {h % 24:02d}:00:00", "因子1": 1.0 + h * 0.01}
            for h in range(timeseries_rows)
        ],
    }


class _FakePMFCalculator:
    """替身 PMF 计算器：只提供 tool.py 用到的接口。"""

    def __init__(self, pollutant_type="PM", sources_count=2, timeseries_rows=12):
        self.sources_count = sources_count
        self.timeseries_rows = timeseries_rows

    def _merge_gas_data(self, component_data, gas_records):
        return component_data

    def calculate(self, component_data, pollutant, run_quality_control, rank):
        return _fake_pmf_result(self.sources_count, self.timeseries_rows)


# ---------------------------------------------------------------------------
# A1 calculate_pm_pmf
# ---------------------------------------------------------------------------

async def _run_pm_pmf(monkeypatch, gas_file_path, gas_store=None, gas_error=None,
                      sources_count=2, timeseries_rows=12):
    import app.tools.analysis.calculate_pm_pmf.tool as pmf_tool

    monkeypatch.setattr(
        pmf_tool, "PMFCalculator",
        lambda pollutant_type="PM": _FakePMFCalculator(
            sources_count=sources_count, timeseries_rows=timeseries_rows),
    )
    store = {"particulate_unified:ions": _ion_samples()}
    if gas_store is not None:
        store["particulate_unified:gas"] = gas_store
    context = _PMFContext(store, gas_error=gas_error)
    return await pmf_tool.CalculatePMFTool().execute(
        context=context,
        station_name="测试超级站",
        file_path="particulate_unified:ions",
        gas_file_path=gas_file_path,
        nimfa_rank=5,
    )


async def test_pm_pmf_gas_load_failure_is_partial(monkeypatch):
    raw = await _run_pm_pmf(
        monkeypatch,
        gas_file_path="particulate_unified:gas",
        gas_error="connect to http://10.0.0.5:8080/api failed",
    )

    assert (raw["status"], raw["success"]) == ("partial", True)
    assert raw["data"] is not None
    assert "碳组分数据加载失败" in raw["summary"]
    assert "OC/EC" in raw["summary"]  # 点名哪些结果不可用
    assert "10.0.0.5" not in raw["summary"]  # 连接信息已脱敏
    assert raw["metadata"]["gas_data_missing"]


async def test_pm_pmf_gas_empty_is_partial(monkeypatch):
    raw = await _run_pm_pmf(
        monkeypatch,
        gas_file_path="particulate_unified:gas",
        gas_store=[],
    )

    assert raw["status"] == "partial"
    assert raw["success"] is True
    assert "内容为空" in raw["summary"]
    assert "OC/EC" in raw["summary"]


async def test_pm_pmf_zero_sources_is_empty(monkeypatch):
    raw = await _run_pm_pmf(
        monkeypatch,
        gas_file_path=None,
        sources_count=0,
    )

    assert (raw["status"], raw["success"]) == ("empty", True)
    assert raw["data"] is not None
    assert "识别 0 个源" in raw["summary"]
    assert raw["metadata"]["sources_count"] == 0


async def test_pm_pmf_truncation_declared(monkeypatch):
    raw = await _run_pm_pmf(
        monkeypatch,
        gas_file_path=None,
        timeseries_rows=1500,  # 远超 20000 token 预算，必然截断
    )

    # 未提供碳组分数据 → partial；截断声明与状态无关，都要在摘要里。
    # 事实口径：truncate_data_for_llm 只打标记、报告原始条数，不裁剪时间序列
    # （裁剪在会话投影层），所以断言按实际契约写。
    assert raw["status"] in ("success", "partial")
    assert raw["metadata"]["result_truncated"] is True
    assert raw["metadata"]["timeseries_original_count"] == 1500
    assert "超出上下文预算" in raw["summary"]
    assert "完整结果已保存至" in raw["summary"]


async def test_pm_pmf_success_path_unchanged(monkeypatch):
    raw = await _run_pm_pmf(
        monkeypatch,
        gas_file_path="particulate_unified:gas",
        gas_store=_ion_samples(count=3),
    )

    assert (raw["status"], raw["success"]) == ("success", True)
    assert raw["summary"].startswith("[OK]")
    assert "result_truncated" not in raw["metadata"]


# ---------------------------------------------------------------------------
# A2 calculate_vocs_pmf：calculate 异常 → failed 五字段
# ---------------------------------------------------------------------------

async def test_vocs_pmf_calculate_exception_is_failed(monkeypatch):
    import app.tools.analysis.calculate_vocs_pmf.tool as vocs_tool

    class _BoomCalculator:
        def __init__(self, pollutant_type="VOCs"):
            pass

        def calculate(self, *args, **kwargs):
            raise RuntimeError("connect to http://10.0.0.5:8080/pmf failed")

    monkeypatch.setattr(vocs_tool, "PMFCalculator", _BoomCalculator)

    vocs_records = [
        {
            "timestamp": f"2026-12-24 {h % 24:02d}:00:00",
            "tvoc": 170.0 + i,
            "alkanes": 43.0 + i * 0.1,
            "alkenes": 13.0 + i * 0.1,
            "aromatics": 35.0 + i * 0.1,
        }
        for i, h in enumerate(range(1, 13))
    ]
    context = _PMFContext(
        {"vocs_unified:v1": vocs_records},
        handles={"vocs_unified:v1": _FakeVocsHandle()},
    )

    raw = await vocs_tool.CalculateVOCSPMFTool().execute(
        context=context,
        station_name="测试超级站",
        file_path="vocs_unified:v1",
        nimfa_rank=5,
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert raw["metadata"]["error_type"] == "calculation_exception"
    assert "VOCs PMF计算异常" in raw["summary"]
    assert "10.0.0.5" not in raw["summary"]


# ---------------------------------------------------------------------------
# A3 calculate_soluble
# ---------------------------------------------------------------------------

async def test_soluble_zero_ion_columns_is_failed_with_available_columns():
    from app.tools.analysis.calculate_soluble.calculate_soluble import calculate_soluble

    raw = calculate_soluble(data=pd.DataFrame({"humidity": [40.0, 50.0], "wind": [1.0, 2.0]}))

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "humidity" in raw["summary"] and "wind" in raw["summary"]
    assert raw["metadata"]["error_type"] == "no_ion_columns"


class _SolubleContext:
    def __init__(self, ion_records, gas_records=None, gas_error=None):
        self.ion_records = ion_records
        self.gas_records = gas_records
        self.gas_error = gas_error
        self.session_id = "test-session"
        self.saved = None

    def get_handle(self, file_path):
        return SimpleNamespace()

    def get_data(self, file_path):
        if self.gas_error and file_path.endswith("gas"):
            raise RuntimeError(self.gas_error)
        return self.gas_records if file_path.endswith("gas") else self.ion_records

    def save_data(self, data, schema, metadata):
        self.saved = {"data": data, "schema": schema, "metadata": metadata}
        return f"{schema}:saved1"


async def _run_soluble(gas_records=None, gas_error=None):
    from app.tools.analysis.calculate_soluble.calculate_soluble import CalculateSolubleTool

    context = _SolubleContext(
        _ion_samples(),
        gas_records=gas_records,
        gas_error=gas_error,
    )
    raw = await CalculateSolubleTool().execute(
        context=context,
        file_path="particulate_unified:ions",
        gas_file_path="particulate_unified:gas" if (gas_records or gas_error) else None,
    )
    return raw, context


async def test_soluble_gas_load_failure_is_partial_with_reason():
    raw, _ = await _run_soluble(gas_error="get http://10.0.0.9:8080/api timeout")

    assert raw["status"] == "partial"
    assert raw["success"] is True
    assert "气体数据加载失败" in raw["summary"]
    assert "SOR" in raw["summary"] and "NOR" in raw["summary"]
    assert raw["metadata"]["gas_data_missing"]
    assert "10.0.0.9" not in raw["summary"]


async def test_soluble_success_with_gas_reports_sor_and_saves_ion_list():
    ts_list = [f"2026-12-24 {h % 24:02d}:00:00" for h in range(1, 13)]
    gas_records = [
        {"timestamp": ts, "NO2": 20.0 + i, "SO2": 10.0 + i}
        for i, ts in enumerate(ts_list)
    ]
    raw, context = await _run_soluble(gas_records=gas_records)

    assert raw["status"] == "success"  # 气体齐备时不得误报 partial
    assert "SOR均值: None" not in raw["summary"]
    # 落盘摘要使用实际离子列清单（此前引用不存在的 data.series，恒为空）
    assert context.saved is not None
    saved_summary = context.saved["data"][0]
    assert "SO4" in saved_summary["available_ions"]
    assert "NH4" in saved_summary["available_ions"]


# ---------------------------------------------------------------------------
# A4 calculate_crustal
# ---------------------------------------------------------------------------

def test_crustal_missing_values_not_counted_as_zero():
    from app.tools.analysis.calculate_crustal.calculate_crustal import calculate_crustal

    df = pd.DataFrame({"Al": [10.0, np.nan], "Si": [5.0, np.nan]})
    raw = calculate_crustal(data=df)

    assert raw["status"] == "success" and raw["success"] is True
    # 行1 总量 = 10*1.889 + 5*2.139 = 29.585；行2 整行缺测 → NaN，不按 0 摊低均值
    assert raw["statistics"]["crustal_mean"] == pytest.approx(29.585, abs=1e-3)
    assert raw["statistics"]["crustal_max"] == pytest.approx(29.585, abs=1e-3)
    assert "缺测" in raw["summary"]
    assert "Si" in raw["summary"] and "Al" in raw["summary"]
    # 上一轮修复不回退：success 返回带 summary、statistics 复制进 metadata
    assert "summary" in raw
    assert raw["metadata"]["statistics"]["element_count"] == 2


def test_crustal_no_valid_elements_is_failed_with_components():
    from app.tools.analysis.calculate_crustal.calculate_crustal import calculate_crustal

    raw = calculate_crustal(data=pd.DataFrame({"Zn": [1.0, 2.0], "Pb": [3.0, 4.0]}))

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert raw["metadata"]["error_type"] == "no_valid_crustal_elements"
    assert "Zn" in raw["summary"] and "Pb" in raw["summary"]


# ---------------------------------------------------------------------------
# A5 calculate_trace
# ---------------------------------------------------------------------------

def test_trace_taylor_no_overlap_is_partial():
    from app.tools.analysis.calculate_trace.calculate_trace import calculate_trace

    df = pd.DataFrame({"Al": [10.0, 12.0], "Xx": [1.0, 2.0]})
    raw = calculate_trace(data=df, al_column="Al")

    assert (raw["status"], raw["success"]) == ("partial", True)
    assert "Taylor" in raw["summary"]
    assert "Xx" in raw["summary"]
    assert raw["data"]["enrichment_factors"] == []
    assert raw["metadata"]["taylor_failure_reason"]


def test_trace_normalization_failure_is_partial():
    from app.tools.analysis.calculate_trace.calculate_trace import calculate_trace

    df = pd.DataFrame({"Al": [0.0, 0.0], "Fe": [1.0, 2.0]})
    raw = calculate_trace(data=df, al_column="Al")

    assert raw["status"] == "partial"
    assert "归一化" in raw["summary"]
    assert raw["data"]["divided_by_taylor"] == []


def test_trace_success_path_unchanged():
    from app.tools.analysis.calculate_trace.calculate_trace import calculate_trace

    df = pd.DataFrame({"Al": [10.0, 12.0], "Fe": [5.0, 6.0]})
    raw = calculate_trace(data=df, al_column="Al")

    assert raw["status"] == "success"
    assert raw["data"]["enrichment_factors"]


# ---------------------------------------------------------------------------
# A6 meteorological_trajectory_analysis
# ---------------------------------------------------------------------------

def _trajectory_endpoints(trajectory_ids, points=25):
    endpoints = []
    for traj_id in trajectory_ids:
        for age in range(points):
            endpoints.append({
                "trajectory_id": traj_id,
                "age_hours": age,
                "lat": 30.0 + age * 0.01,
                "lon": 110.0 + age * 0.01,
                "height": 10.0 + age,
                "pressure": 1000.0 - age,
            })
    return endpoints


class _FakeNoaaClient:
    def __init__(self, result):
        self.result = result
        self.calls = 0

    async def run_trajectory(self, **kwargs):
        self.calls += 1
        return self.result

    def generate_trajectory_chart_config(self, result, station_name):
        return {"visuals": []}


def _make_meteo_tool(result):
    from app.tools.analysis.meteorological_trajectory_analysis.tool import (
        MeteorologicalTrajectoryAnalysisTool,
    )

    tool = MeteorologicalTrajectoryAnalysisTool.__new__(MeteorologicalTrajectoryAnalysisTool)
    # __new__ 绕过 __init__，补齐 LLMTool 基类在工具内部用到的属性
    tool.name = "meteorological_trajectory_analysis"
    tool.noaa_client = _FakeNoaaClient(result)
    return tool


_TRAJ_CONTEXT = SimpleNamespace(
    session_id="test-session",
    data_manager=SimpleNamespace(
        save_data=lambda data, schema, metadata: "trajectory_endpoints:saved1"
    ),
)


async def test_meteo_invalid_start_time_is_failed_without_noaa_call():
    tool = _make_meteo_tool({"success": True, "endpoints_data": _trajectory_endpoints([0])})

    raw = await tool.execute(
        context=_TRAJ_CONTEXT, lat=30.0, lon=110.0, start_time="2026年13月99日 不合法"
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert raw["metadata"]["error_type"] == "invalid_start_time"
    assert "ISO 8601" in raw["summary"]
    assert tool.noaa_client.calls == 0  # 未执行 NOAA 请求


async def test_meteo_empty_endpoints_is_failed():
    tool = _make_meteo_tool({"success": True, "job_id": "j1", "endpoints_data": []})

    raw = await tool.execute(
        context=_TRAJ_CONTEXT, lat=30.0, lon=110.0,
        start_time="2026-01-01T00:00:00+08:00",
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert raw["metadata"]["error_type"] == "empty_endpoints"
    assert "端点数据为空" in raw["summary"]


async def test_meteo_incomplete_layers_disclosed():
    result = {"success": True, "job_id": "j1", "endpoints_data": _trajectory_endpoints([0])}
    tool = _make_meteo_tool(result)

    raw = await tool.execute(
        context=_TRAJ_CONTEXT, lat=30.0, lon=110.0,
        start_time="2026-01-01T00:00:00+08:00",
    )

    assert raw["status"] == "success"
    assert "不完整" in raw["summary"]
    assert "缺失高度层" in raw["summary"] and "500" in raw["summary"] and "1000" in raw["summary"]


async def test_meteo_complete_layers_reported_and_default_time_disclosed():
    result = {
        "success": True,
        "job_id": "j1",
        "endpoints_data": _trajectory_endpoints([0, 1, 2]),
    }
    tool = _make_meteo_tool(result)

    raw = await tool.execute(context=_TRAJ_CONTEXT, lat=30.0, lon=110.0, start_time=None)

    assert raw["status"] == "success"
    assert "✓ 完整 (3/3层)" in raw["summary"]
    assert "默认取当前时间" in raw["summary"]


# ---------------------------------------------------------------------------
# A7 trajectory_runner + analyze_trajectory_sources
# ---------------------------------------------------------------------------

def _two_backward_configs():
    from app.tools.analysis.trajectory_source_analysis.trajectory_runner import TrajectoryRunner

    runner = TrajectoryRunner(max_concurrent=2)
    configs = runner.generate_trajectory_configs(
        lat=23.1, lon=113.2, mode="backward", days=1,
        heights=[100], time_interval_hours=12,
    )
    return runner, configs


async def test_runner_retry_stats_and_real_time_window(monkeypatch):
    runner, configs = _two_backward_configs()
    assert len(configs) == 2

    calls = []

    async def fake_run_trajectory(**kwargs):
        start = kwargs["start_time"]
        calls.append(start)
        # 第二条轨迹首次失败、重试成功（传输层单次重取）
        if start == configs[1]["start_time"] and calls.count(start) == 1:
            return {"success": False, "error": "request timeout", "endpoints_data": []}
        return {
            "success": True, "job_id": "j",
            "endpoints_data": [{"lat": 1.0, "lon": 1.0, "height": 100, "age_hours": 0}],
        }

    monkeypatch.setattr(runner.noaa_client, "run_trajectory", fake_run_trajectory)

    result = await runner.run_batch_trajectories(configs)

    assert result["success"] is True
    assert result["failed_jobs"] == []
    assert result["retry_stats"] == {"attempted": 1, "recovered": 1, "still_failed": 0}
    # backward 窗口 = [最早起点 - 回溯小时, 最晚起点]
    expected_start = (min(c["start_time"] for c in configs) - timedelta(hours=24)).isoformat() + "Z"
    expected_end = max(c["start_time"] for c in configs).isoformat() + "Z"
    assert result["time_window_utc"]["start"] == expected_start
    assert result["time_window_utc"]["end"] == expected_end


async def test_runner_reports_still_failed_after_retry(monkeypatch):
    runner, configs = _two_backward_configs()

    async def fake_run_trajectory(**kwargs):
        if kwargs["start_time"] == configs[1]["start_time"]:
            return {"success": False, "error": "NOAA HTTP 503", "endpoints_data": []}
        return {
            "success": True, "job_id": "j",
            "endpoints_data": [{"lat": 1.0, "lon": 1.0, "height": 100, "age_hours": 0}],
        }

    monkeypatch.setattr(runner.noaa_client, "run_trajectory", fake_run_trajectory)

    result = await runner.run_batch_trajectories(configs)

    assert result["success"] is True  # ≥1 条成功仍是 success
    assert [f["index"] for f in result["failed_jobs"]] == [1]
    assert result["retry_stats"] == {"attempted": 1, "recovered": 0, "still_failed": 1}


def _trajectory_source_tool(monkeypatch, trajectory_result):
    from app.tools.analysis.trajectory_source_analysis.tool import TrajectorySourceAnalysisTool

    tool = TrajectorySourceAnalysisTool()

    async def fake_run(**kwargs):
        return trajectory_result

    async def fake_match(**kwargs):
        return []

    monkeypatch.setattr(tool.trajectory_runner, "run_analysis_trajectories", fake_run)
    monkeypatch.setattr(tool.enterprise_matcher, "match_trajectories_to_enterprises", fake_match)
    monkeypatch.setattr(tool.visualization_generator, "generate_all_visuals", lambda **k: [])
    monkeypatch.setattr(tool.visualization_generator, "generate_recommendations", lambda **k: [])
    return tool


_PARTIAL_TRAJECTORY_RESULT = {
    "success": True,
    "endpoints": [
        {"lat": 23.1 + 0.01 * i, "lon": 113.2 + 0.01 * i, "height": 100.0, "age_hours": i}
        for i in range(10)
    ],
    "summary": {"total_configs": 8, "successful": 7, "failed": 1, "total_endpoints": 10},
    "successful_jobs": [{"index": 0, "job_id": "j1", "endpoints_count": 10}],
    "failed_jobs": [{"index": 5, "error": "NOAA request failed: HTTP 500"}],
    "retry_stats": {"attempted": 1, "recovered": 0, "still_failed": 1},
    "time_window_utc": {
        "start": "2026-12-10T03:00:00Z", "end": "2026-12-12T03:00:00Z",
        "direction": "backward",
    },
    "metadata": {},
}


class _SaveFailContext:
    session_id = "test-session"

    def save_data(self, *args, **kwargs):
        raise RuntimeError("write failed: http://10.0.0.9:9000/api/v1/files")


class _SaveOkContext:
    session_id = "test-session"

    def save_data(self, data, schema, metadata):
        return f"{schema}:ok1"


async def test_trajectory_sources_partial_failures_save_failure_and_window(monkeypatch):
    tool = _trajectory_source_tool(monkeypatch, _PARTIAL_TRAJECTORY_RESULT)

    raw = await tool.execute(
        context=_SaveFailContext(), lat=23.13, lon=113.26,
        city_name="广州", mode="backward", days=2,
    )

    assert (raw["status"], raw["success"]) == ("partial", True)
    assert raw["data"] is not None
    assert "结果落盘失败" in raw["summary"] and "仅内联返回" in raw["summary"]
    assert "10.0.0.9" not in raw["summary"]
    assert "轨迹#5" in raw["summary"]
    assert "1/8" in raw["summary"]  # 点名失败轨迹数量
    assert "自动重试 1 条后仍失败 1 条" in raw["summary"]
    assert raw["metadata"]["retry_stats"]["still_failed"] == 1
    assert raw["metadata"]["trajectory_failures"][0]["index"] == 5
    # 分析窗口来自 runner 实际覆盖窗口，不是按当前时间拼凑
    assert raw["analysis_period"]["start"] == "2026-12-10T03:00:00Z"
    assert raw["analysis_period"]["end"] == "2026-12-12T03:00:00Z"


async def test_trajectory_sources_all_success_saved(monkeypatch):
    all_success = dict(_PARTIAL_TRAJECTORY_RESULT)
    all_success["failed_jobs"] = []
    all_success["retry_stats"] = {"attempted": 0, "recovered": 0, "still_failed": 0}
    all_success["summary"] = {"total_configs": 8, "successful": 8, "failed": 0, "total_endpoints": 10}
    tool = _trajectory_source_tool(monkeypatch, all_success)

    raw = await tool.execute(
        context=_SaveOkContext(), lat=23.13, lon=113.26,
        city_name="广州", mode="backward", days=2,
    )

    assert (raw["status"], raw["success"]) == ("success", True)
    assert "已保存为 trajectory_analysis_result:ok1" in raw["summary"]
    assert "2026-12-10T03:00:00Z" in raw["summary"]


# ---------------------------------------------------------------------------
# A8 ml_predictor
# ---------------------------------------------------------------------------

def _ml_history(hours=40, with_time=True):
    end = datetime(2026, 12, 14, 10, 0, 0)
    records = []
    for i in range(hours):
        record = {"NO2": 20.0 + (i % 7) * 0.5, "PM2_5": 50.0 + (i % 10)}
        if with_time:
            record["timestamp"] = (end - timedelta(hours=hours - 1 - i)).isoformat()
        records.append(record)
    return records


async def test_ml_prediction_timestamps_follow_input_end():
    from app.tools.analysis.ml_predictor.tool import MLPredictorTool

    raw = await MLPredictorTool().execute(
        historical_data=_ml_history(), target="PM2_5",
        prediction_hours=3, model_type="random_forest",
    )

    assert raw["status"] == "success"
    predictions = raw["data"]["predictions"]
    # 历史序列止于 2026-12-14T10:00，预测必须从 11:00 顺推，而不是从当前墙钟起报
    assert predictions[0]["timestamp"].startswith("2026-12-14T11:00")
    assert predictions[2]["timestamp"].startswith("2026-12-14T13:00")
    assert "2026-12-14T10:00" in raw["summary"]  # 时间基准披露
    assert "误差随步数累积" in raw["summary"]
    assert raw["metadata"]["multi_step_uses_previous_predictions"] is True


async def test_ml_prediction_without_time_column_uses_offset():
    from app.tools.analysis.ml_predictor.tool import MLPredictorTool

    raw = await MLPredictorTool().execute(
        historical_data=_ml_history(with_time=False), target="PM2_5",
        prediction_hours=2, model_type="random_forest",
    )

    assert raw["status"] == "success"
    assert raw["data"]["predictions"][0]["timestamp"] == "t+1"
    assert "按序号偏移" in raw["summary"]


async def test_ml_missing_target_is_failed_with_available_columns():
    from app.tools.analysis.ml_predictor.tool import MLPredictorTool

    raw = await MLPredictorTool().execute(
        historical_data=_ml_history(), target="SO2", prediction_hours=1,
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert raw["metadata"]["error_type"] == "target_column_missing"
    assert "SO2" in raw["summary"] and "NO2" in raw["summary"]  # 可用列纠错候选


async def test_ml_empty_history_is_failed():
    from app.tools.analysis.ml_predictor.tool import MLPredictorTool

    raw = await MLPredictorTool().execute(historical_data=[], target="PM2_5")

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "历史数据不能为空" in raw["summary"]


def test_ml_description_does_not_promise_confidence_interval():
    from app.tools.analysis.ml_predictor.tool import MLPredictorTool

    description = MLPredictorTool().get_function_schema()["description"]
    assert "置信区间" not in description


async def test_ml_lstm_fallback_disclosed(monkeypatch):
    import app.tools.analysis.ml_predictor.tool as ml_mod
    from app.tools.analysis.ml_predictor.tool import MLPredictorTool

    monkeypatch.setattr(ml_mod, "HAS_TENSORFLOW", False)

    raw = await MLPredictorTool().execute(
        historical_data=_ml_history(), target="PM2_5",
        prediction_hours=1, model_type="lstm",
    )

    assert raw["status"] == "success"
    assert "已回退为 random_forest" in raw["summary"]
    assert raw["metadata"]["model_type"] == "random_forest"
    assert "tensorflow" in raw["metadata"]["model_fallback_note"]
    assert math.isfinite(raw["data"]["metrics"]["r2"])
