"""共享路径查询工具的结果状态回归（规范：backend/docs/query-tool-development.md）。

覆盖 main 侧此前把"查询未执行/上游异常响应"伪装成 empty 的三个工具：
- get_5min_data：表不存在（invalid object name）必须 failed，不得吞成空列表报 empty；
- get_5min_data：数据截断（>288 条）必须声明总量与样本量；
- get_current_weather：上游 200 但缺 current 数据必须 failed，不得用 NaN 填充后宣称成功。
"""

import json
from types import SimpleNamespace

import pyodbc
import pytest

from app.agent.memory.session_memory import SessionMemory, _minimal_tool_result
from app.agent.runtime.agent_runtime import _round_progress
from app.agent.tool_adapter import _standardize_tool_result
from app.tools.query.get_5min_data.tool import Get5MinDataTool
from app.tools.query.get_current_weather.tool import GetCurrentWeatherTool

ST, EN = "2026-01-01T00:00:00", "2026-01-02T00:00:00"


def _model_view(tool_name, raw, tmp_path):
    std = _standardize_tool_result(tool_name, raw, 0.1)
    record = {
        "tool_name": tool_name, "tool_use_id": "toolu_status",
        "tool_input": {"case": tool_name}, "result": std,
    }
    session = SessionMemory("shared-query-status", base_dir=tmp_path)
    session.add_user_message("查询数据")
    session.add_streaming_tool_results([record])
    view = json.loads(session.get_messages_for_llm()[-1]["content"][0]["content"])
    progress, _ = _round_progress([record], None)
    return std, view, _minimal_tool_result(std), progress


def _assert_chain(tool_name, raw, tmp_path, status):
    assert raw["status"] == status and raw["success"] is (status != "failed")
    std, view, minimal, progress = _model_view(tool_name, raw, tmp_path)
    assert (std["status"], std["success"]) == (status, status != "failed")
    assert view["summary"] == raw["summary"]
    assert minimal["summary"] == raw["summary"]
    assert progress is (status in ("success", "partial"))


def _long_table(n_records: int) -> list[dict]:
    return [
        {"TimePoint": f"2026-01-01 00:{minute // 60:02d}:{minute % 60:02d}", "PollutantCode": "PM2.5", "MonValue": 10}
        for minute in range(n_records)
    ]


# ---------------------------------------------------------------- get_5min_data

@pytest.mark.asyncio
async def test_5min_table_not_found_is_failed_not_empty(monkeypatch, tmp_path):
    """表不存在＝查询未执行：必须 failed，此前被吞成 [] 后报 empty+误导建议。"""
    tool = Get5MinDataTool()

    def raise_missing(*args, **kwargs):
        raise pyodbc.ProgrammingError(
            "42S02", "[42S02] [ODBC] Invalid object name 'Air_5m_2026_1001A_Src'. (208)"
        )

    monkeypatch.setattr(tool, "_query_5min_data", raise_missing)

    raw = await tool.execute(None, station="1001A", start_time=ST, end_time=EN)

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "不存在" in raw["summary"] and "查询未执行" in raw["summary"]
    assert raw["metadata"]["table_name"] and raw["metadata"]["error"] == "table_not_found"
    # 不得再把问题归到时间范围/站点代码上
    assert "请检查时间范围" not in raw["summary"]
    _assert_chain("get_5min_data", raw, tmp_path, "failed")


@pytest.mark.asyncio
async def test_5min_zero_rows_is_empty_with_scope(monkeypatch, tmp_path):
    tool = Get5MinDataTool()
    monkeypatch.setattr(tool, "_query_5min_data", lambda *a, **k: [])

    raw = await tool.execute(None, station="1001A", start_time=ST, end_time=EN)

    _assert_chain("get_5min_data", raw, tmp_path, "empty")
    assert raw["data"] == [] and raw["metadata"]["row_count"] == 0
    assert "匹配 0 条" in raw["summary"]
    assert "请检查时间范围" not in raw["summary"] and "站点代码" not in raw["summary"]


@pytest.mark.asyncio
async def test_5min_success_declares_sample_when_truncated(monkeypatch, tmp_path):
    tool = Get5MinDataTool()
    monkeypatch.setattr(tool, "_query_5min_data", lambda *a, **k: _long_table(289))
    # 被测对象是截断声明而非数据加工：pivot/标准化替身输出 289 条宽表记录
    wide_rows = [{"TimePoint": f"2026-01-01 00:{i // 60:02d}:{i % 60:02d}", "PM2_5": 10.0} for i in range(289)]
    monkeypatch.setattr(tool, "_pivot_data", lambda records: wide_rows)
    monkeypatch.setattr(tool, "_standardize_data", lambda records, station_code: records)
    context = SimpleNamespace(
        save_data=lambda data, schema, metadata=None, **kwargs: "sessions/demo/data/5min.json",
    )

    raw = await tool.execute(context, station="1001A", start_time=ST, end_time=EN)

    assert raw["status"] == "success"
    assert raw["metadata"]["record_count"] >= 289
    assert raw["metadata"]["sample_count"] == 288
    assert "前 288 条" in raw["summary"] and "file_path" in raw["summary"]
    _assert_chain("get_5min_data", raw, tmp_path, "success")


@pytest.mark.asyncio
async def test_5min_unresolved_station_is_failed_with_metadata(tmp_path):
    tool = Get5MinDataTool()
    raw = await tool.execute(None, station="__不存在站__", start_time=ST, end_time=EN)

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "查询未执行" in raw["summary"]
    _assert_chain("get_5min_data", raw, tmp_path, "failed")


# ---------------------------------------------------------------- get_current_weather

@pytest.mark.asyncio
async def test_current_weather_missing_current_is_failed_not_nan_success(monkeypatch, tmp_path):
    """上游 200 但缺 current 数据＝响应无法解释：failed，此前用 NaN 填满记录并宣称成功。"""
    tool = GetCurrentWeatherTool()

    async def fake_fetch(lat, lon):
        return {"latitude": lat, "longitude": lon}

    monkeypatch.setattr(tool.client, "fetch_current_weather", fake_fetch)

    raw = await tool.execute(lat=23.13, lon=113.26, location_name="广州")

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "current" in raw["summary"] and "无法" in raw["summary"]
    assert raw["metadata"]["record_count"] == 0
    _assert_chain("get_current_weather", raw, tmp_path, "failed")


@pytest.mark.asyncio
async def test_current_weather_empty_response_is_failed(monkeypatch, tmp_path):
    tool = GetCurrentWeatherTool()

    async def fake_fetch(lat, lon):
        return {}

    monkeypatch.setattr(tool.client, "fetch_current_weather", fake_fetch)

    raw = await tool.execute(lat=23.13, lon=113.26)

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    _assert_chain("get_current_weather", raw, tmp_path, "failed")
