"""城市/站点标准报表工具的结果状态（规范：backend/docs/query-tool-development.md）。

链路与共享层 a8c3b25d6 的回归一致：工具原始结果 → 适配层标准化 → 会话历史投影 → 运行时进展判定。
固定输入 + 假省级平台客户端，不访问报表接口。

覆盖：success / empty / failed（API 失败，data=None）、城市或站点编码全部未解析（failed+候选）、
部分未解析（partial 点名未查询对象）、跨标准分段一成一败（partial）、yoy PM2.5 补算失败（partial）、
站点报表 5 行预览的总量/样本量声明。
"""

import json
from types import SimpleNamespace

import pytest

from app.agent.memory.session_memory import SessionMemory, _minimal_tool_result
from app.agent.runtime.agent_runtime import _round_progress
from app.agent.tool_adapter import _standardize_tool_result

CITY_ROW = {"city": "广州市", "AQI": 50, "PM2_5": 25}
STATION_ROW = {"station_code": "1010A", "station_name": "麓湖", "AQI": 50}


class _FakeClient:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def _make_request(self, endpoint, payload, method="POST", timeout=None):
        self.calls.append((endpoint, payload))
        return self.response() if callable(self.response) else self.response


def _install(monkeypatch, module, response):
    client = _FakeClient(response)
    monkeypatch.setattr(module, "get_gd_suncere_api_client", lambda: client)
    return client


def _model_view(tool_name, raw, tmp_path):
    std = _standardize_tool_result(tool_name, raw, 0.1)
    record = {
        "tool_name": tool_name, "tool_use_id": "toolu_status",
        "tool_input": {"case": tool_name}, "result": std,
    }
    session = SessionMemory("report-result-status", base_dir=tmp_path)
    session.add_user_message("查统计报表")
    session.add_streaming_tool_results([record])
    view = json.loads(session.get_messages_for_llm()[-1]["content"][0]["content"])
    progress, _ = _round_progress([record], None)
    return std, view, _minimal_tool_result(std), progress


def _assert_chain(tool_name, raw, tmp_path, status, data=None):
    assert raw["status"] == status and raw["success"] is (status != "failed")
    std, view, minimal, progress = _model_view(tool_name, raw, tmp_path)
    assert (std["status"], std["success"]) == (status, status != "failed")
    assert view["summary"] == raw["summary"]
    assert minimal["summary"] == raw["summary"]
    assert progress is (status in ("success", "partial"))


# ---------------------------------------------------------------- query_city_standard_report

@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "status"),
    [
        ({"success": True, "result": [CITY_ROW, dict(CITY_ROW, city="深圳市")]}, "success"),
        ({"success": True, "result": []}, "empty"),
        ({"success": False, "msg": "报表接口内部错误"}, "failed"),
    ],
)
async def test_city_report_three_states(monkeypatch, tmp_path, response, status):
    from app.tools.guangdong.city_standard_report import tool as city

    _install(monkeypatch, city, response)
    raw = await city.execute_query_city_standard_report(
        cities=["广州"], start_time="2026-12-01", end_time="2026-12-07", ns_type=2,
    )

    _assert_chain("query_city_standard_report", raw, tmp_path, status)
    if status == "failed":
        assert raw["data"] is None and "报表接口内部错误" in raw["summary"]
    else:
        assert "2026-12-01" in raw["summary"] and raw["metadata"]["total_records"] >= 0
        assert ("返回 2 条" in raw["summary"]) is (status == "success")


@pytest.mark.asyncio
async def test_city_report_all_unresolved_is_failed_with_candidates(tmp_path):
    from app.tools.guangdong.city_standard_report import tool as city

    raw = await city.execute_query_city_standard_report(
        cities=["广洲"], start_time="2026-12-01", end_time="2026-12-07", ns_type=2,
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "查询未执行" in raw["summary"] and "广州" in raw["summary"]
    assert raw["metadata"]["name_candidates"]


@pytest.mark.asyncio
async def test_city_report_one_unresolved_city_is_partial(monkeypatch, tmp_path):
    from app.tools.guangdong.city_standard_report import tool as city

    _install(monkeypatch, city, {"success": True, "result": [CITY_ROW]})
    raw = await city.execute_query_city_standard_report(
        cities=["广州", "广洲"], start_time="2026-12-01", end_time="2026-12-07", ns_type=2,
    )

    _assert_chain("query_city_standard_report", raw, tmp_path, "partial")
    assert raw["metadata"]["unresolved_cities"] == ["广洲"]
    assert "广洲 未匹配到编码" in raw["summary"]


@pytest.mark.asyncio
async def test_city_report_split_with_one_failed_segment_is_partial(monkeypatch, tmp_path):
    """审计 P1：跨标准拆分一段成功一段失败 → partial，成功段数据保留并点名失败段。"""
    from app.tools.guangdong.city_standard_report import tool as city

    async def fake_segment(**kwargs):
        if kwargs["ns_type"] == 1:
            return {
                "status": "success", "success": True, "data": [dict(CITY_ROW, 标准="旧国标")],
                "metadata": {}, "summary": "旧国标分段完成",
            }
        return {
            "status": "failed", "success": False, "data": None,
            "metadata": {}, "summary": "新国标分段：接口超时",
        }

    monkeypatch.setattr(city, "execute_query_city_standard_report", fake_segment)

    raw = await city._execute_split_query_city_standard_report(
        segments=[
            {"standard": "旧国标", "ns_type": 1, "start_time": "2024-12-01", "end_time": "2024-12-31"},
            {"standard": "新国标", "ns_type": 2, "start_time": "2025-01-01", "end_time": "2025-01-31"},
        ],
        cities=["广州"], pollutant_codes=None, plan_type=0, data_source=1,
        sand_type=1, revise_type=0, skip_count=0, max_result_count=200, context=None,
    )

    _assert_chain("query_city_standard_report", raw, tmp_path, "partial")
    assert raw["data"] and raw["data"][0]["标准"] == "旧国标"
    assert "失败分段" in raw["summary"] and "接口超时" in raw["summary"]
    assert raw["metadata"]["data_is_complete_for_requested_scope"] is False


@pytest.mark.asyncio
async def test_city_yoy_pm25_backfill_failure_is_partial(monkeypatch, tmp_path):
    """审计 P5：PM2.5 阶段均值同比补算失败 → partial，summary 写明该列不可用。"""
    from app.tools.guangdong.city_standard_report import tool as city

    _install(monkeypatch, city, {"success": True, "result": [CITY_ROW]})

    def broken_backfill(*args, **kwargs):
        raise RuntimeError("对比期 pM2_5_Decimal 缺失")

    monkeypatch.setattr(city, "_attach_pm25_decimal_increase", broken_backfill)

    raw = await city.execute_query_city_standard_yoy_report(
        cities=["广州"],
        time_point=["2026-11-01", "2026-11-30"],
        contrast_time=["2025-11-01", "2025-11-30"],
        ns_type=2,
    )

    _assert_chain("query_city_standard_yoy_report", raw, tmp_path, "partial")
    assert "PM2.5 阶段均值同比补算失败" in raw["summary"]
    assert "pM2_5_Decimal 缺失" in raw["summary"]


# ---------------------------------------------------------------- query_station_standard_report

@pytest.mark.asyncio
async def test_station_report_success_declares_saved_preview(monkeypatch, tmp_path):
    """审计 P6：全量落盘只回 5 行预览时，总量/样本量/引用三要素齐备。"""
    from app.tools.guangdong.station_standard_report import tool as station

    rows = [dict(STATION_ROW, station_code=f"100{i}A") for i in range(1, 9)]
    _install(monkeypatch, station, {"success": True, "result": rows})

    saved = {}

    def save_data(data, schema, metadata=None, **kwargs):
        saved["rows"] = len(data)
        return "backend/backend_data_registry/sessions/demo/data/report.json"

    raw = station.execute_query_station_standard_report(
        stations=["麓湖"], start_time="2026-12-01", end_time="2026-12-07", ns_type=2,
        context=SimpleNamespace(session_id="report-status", save_data=save_data),
    )

    assert raw["status"] == "success"
    assert raw["metadata"]["reporting_row_count"] >= 1
    assert raw["metadata"]["sample_count"] == len(raw["data"])
    assert "report_file_path" in raw["summary"] and "预览" in raw["summary"]
    _assert_chain("query_station_standard_report", raw, tmp_path, "success")


@pytest.mark.asyncio
async def test_station_report_one_unresolved_station_is_partial(monkeypatch, tmp_path):
    from app.tools.guangdong.station_standard_report import tool as station

    _install(monkeypatch, station, {"success": True, "result": [STATION_ROW]})
    raw = station.execute_query_station_standard_report(
        stations=["麓湖", "不存在站xyz"], start_time="2026-12-01", end_time="2026-12-07", ns_type=2,
    )

    _assert_chain("query_station_standard_report", raw, tmp_path, "partial")
    assert "不存在站xyz" in raw["summary"] and "未查询" in raw["summary"]
    assert raw["metadata"]["unresolved_stations_or_cities"]


@pytest.mark.asyncio
async def test_station_report_all_unresolved_is_failed_with_candidates(tmp_path):
    from app.tools.guangdong.station_standard_report import tool as station

    raw = station.execute_query_station_standard_report(
        stations=["不存在站xyz"], cities=["广洲"],
        start_time="2026-12-01", end_time="2026-12-07", ns_type=2,
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "查询未执行" in raw["summary"]
    assert raw["metadata"]["name_candidates"]
