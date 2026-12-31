"""gd_suncere 取数工具的结果状态（规范：backend/docs/query-tool-development.md）。

链路与共享层 a8c3b25d6 的回归一致：工具原始结果 → 适配层标准化 → 会话历史投影 → 运行时进展判定。
固定输入 + 假 API 客户端，不访问省级平台。两个实 bug 的回归用例：
- query_regional_comparison 零行曾因取不存在的 total_records 抛 KeyError 被伪装成 failed；
- 站点小时查询只传 stations 时，零行路径曾对 None 做 join 抛 TypeError 被伪装成 failed。
"""

import json
from types import SimpleNamespace

import pytest

from app.agent.memory.session_memory import SessionMemory, _minimal_tool_result
from app.agent.runtime.agent_runtime import _round_progress
from app.agent.tool_adapter import _standardize_tool_result

import app.tools.query.query_gd_suncere.tool as gd

DAY = ("2026-12-01", "2026-12-07")
HOUR = ("2026-12-10 00:00:00", "2026-12-10 23:00:00")
ROW = {"NO2": "12", "stationCode": "1001A", "cityName": "广州市", "timePoint": "2026-12-10 10:00:00"}


def _expected_observation(row, **identity):
    expected = dict(row, **identity)
    expected["measurements"] = {"NO2": float(expected.pop("NO2"))}
    return expected


class _FakeClient:
    """按方法名返回预设响应；列表按顺序消费，最后一个重复使用。"""

    def __init__(self, responses):
        self._responses = responses

    def _respond(self, name, kwargs):
        preset = self._responses.get(name, [{"success": True, "result": []}])
        item = preset.pop(0) if len(preset) > 1 else preset[0]
        return item() if callable(item) else item

    def query_city_day_data(self, **kwargs):
        return self._respond("query_city_day_data", kwargs)

    def query_district_day_data(self, **kwargs):
        return self._respond("query_district_day_data", kwargs)

    def query_city_hour_data(self, **kwargs):
        return self._respond("query_city_hour_data", kwargs)

    def query_station_hour_data(self, **kwargs):
        return self._respond("query_station_hour_data", kwargs)

    def query_station_day_data(self, **kwargs):
        return self._respond("query_station_day_data", kwargs)

    def _make_request(self, endpoint, payload, method="POST", timeout=None):
        return self._respond("_make_request", payload)

    def _to_indexed_query_params(self, params):
        return params


class _PassthroughStandardizer:
    def standardize(self, data):
        return [dict(row) for row in data]

    def get_field_mapping_info(self):
        return {}


def _install(monkeypatch, responses):
    # 固定目录，避免依赖部署机配置。
    monkeypatch.setattr(gd.GeoMappingResolver, "_geo_mappings_loaded", True)
    monkeypatch.setattr(gd.GeoMappingResolver, "_district_code_map_from_geo", {"白云区": "440111"})
    monkeypatch.setattr(gd.GeoMappingResolver, "_district_name_by_code_from_geo", {"440111": "白云区"})
    client = _FakeClient(responses)
    monkeypatch.setattr(gd, "get_gd_suncere_api_client", lambda: client)
    monkeypatch.setattr(gd, "get_data_standardizer", lambda: _PassthroughStandardizer())
    return client


def _context(tmp_path):
    saved = {}

    def save_data(data, schema, metadata=None, **kwargs):
        saved["rows"] = len(data)
        return "backend/backend_data_registry/sessions/demo/data/out.json"

    manager = SimpleNamespace(save_data=save_data)
    return SimpleNamespace(save_data=save_data, data_manager=manager), saved


def _model_view(tool_name, raw, tmp_path):
    std = _standardize_tool_result(tool_name, raw, 0.1)
    record = {
        "tool_name": tool_name, "tool_use_id": "toolu_status",
        "tool_input": {"case": tool_name}, "result": std,
    }
    session = SessionMemory("suncere-result-status", base_dir=tmp_path)
    session.add_user_message("查询空气质量数据")
    session.add_streaming_tool_results([record])
    view = json.loads(session.get_messages_for_llm()[-1]["content"][0]["content"])
    progress, _ = _round_progress([record], None)
    return std, view, _minimal_tool_result(std), progress


def _assert_chain(tool_name, raw, tmp_path, status, data):
    assert (raw["status"], raw["success"], raw["data"]) == (status, status != "failed", data)
    std, view, minimal, progress = _model_view(tool_name, raw, tmp_path)
    assert (std["status"], std["success"], std["data"]) == (status, status != "failed", data)
    assert (view["status"], view["success"], view["summary"]) == (
        std["status"], std["success"], raw["summary"],
    )
    assert minimal["summary"] == raw["summary"]
    assert progress is (status in ("success", "partial"))


# ---------------------------------------------------------------- query_gd_suncere_city_day

@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rows", "status"),
    [([ROW, dict(ROW, timePoint="2026-12-11 10:00:00")], "success"), ([], "empty")],
)
async def test_city_day_success_and_empty_state(monkeypatch, tmp_path, rows, status):
    rows = [dict(r, Code="440100", timePoint=f"2026-12-0{i + 1}") for i, r in enumerate(rows)]
    _install(monkeypatch, {"query_city_day_data": [{"success": True, "result": rows}]})

    raw = gd.QueryGDSuncereDataTool.query_city_day_data(
        cities=["广州"], start_date=DAY[0], end_date="2026-12-02", context=_context(tmp_path)[0],
    )

    _assert_chain("query_gd_suncere_city_day", raw, tmp_path, status, [
        _expected_observation(r, name=r["cityName"], city=r["cityName"], city_code="440100")
        for r in rows
    ])
    assert "自动判定" in raw["summary"] and "广州" in raw["summary"]
    assert raw["metadata"]["data_type_note"]


@pytest.mark.asyncio
async def test_city_day_all_unresolved_is_failed_with_candidates(monkeypatch, tmp_path):
    _install(monkeypatch, {})

    raw = gd.QueryGDSuncereDataTool.query_city_day_data(
        cities=["广洲"], start_date=DAY[0], end_date=DAY[1], context=_context(tmp_path)[0],
    )

    assert raw["status"] == "failed" and "查询未执行" in raw["summary"]
    assert "广州" in raw["summary"]  # 目录内相近候选
    assert raw["metadata"]["unresolved_cities"] == ["广洲"]
    _assert_chain("query_gd_suncere_city_day", raw, tmp_path, "failed", None)


@pytest.mark.asyncio
async def test_city_day_one_unresolved_city_is_partial(monkeypatch, tmp_path):
    rows = [ROW, dict(ROW, timePoint="2026-12-11 10:00:00")]
    _install(monkeypatch, {"query_city_day_data": [{"success": True, "result": rows}]})
    context, _saved = _context(tmp_path)

    raw = gd.QueryGDSuncereDataTool.query_city_day_data(
        cities=["广州", "广洲"], start_date=DAY[0], end_date=DAY[1], context=context,
    )

    assert raw["status"] == "partial" and raw["success"] is True
    assert raw["metadata"]["unresolved_cities"] == ["广洲"]
    assert "广洲 未在目录中匹配" in raw["summary"]
    assert "广州" in raw["summary"] and "广洲" not in raw["summary"].split("成功获取")[1].split("在")[0]
    _assert_chain("query_gd_suncere_city_day", raw, tmp_path, "partial", [
        _expected_observation(r, name=r["cityName"], city=r["cityName"]) for r in rows
    ])


@pytest.mark.asyncio
async def test_city_day_api_failure_is_failed_and_sanitized(monkeypatch, tmp_path):
    _install(monkeypatch, {"query_city_day_data": [
        {"success": False, "msg": "connect to 10.10.10.137:8080 failed (token abc123)"},
    ]})

    raw = gd.QueryGDSuncereDataTool.query_city_day_data(
        cities=["广州"], start_date=DAY[0], end_date=DAY[1], context=_context(tmp_path)[0],
    )

    assert raw["status"] == "failed" and raw["data"] is None
    for leaked in ("10.10.10.137", "8080", "abc123"):
        assert leaked not in raw["summary"]
    _assert_chain("query_gd_suncere_city_day", raw, tmp_path, "failed", None)


# ---------------------------------------------------------------- query_gd_suncere_district_day

@pytest.mark.asyncio
async def test_district_day_success_reports_known_total(monkeypatch, tmp_path):
    from datetime import datetime, timedelta
    base_day = datetime(2026, 12, 10)
    items = [
        dict(ROW, districtCode="440111",
             timePoint=(base_day + timedelta(hours=i)).strftime("%Y-%m-%d %H:%M:%S"))
        for i in range(45)
    ]
    _install(monkeypatch, {"_make_request": [
        {"success": True, "result": {"totalCount": 45, "items": items[:20]}},
        {"success": True, "result": {"totalCount": 45, "items": items[20:]}},
    ]})

    raw = gd.QueryGDSuncereDataTool.query_district_day_data(
        start_time=HOUR[0], end_time=HOUR[1], districts=["白云区"], context=_context(tmp_path)[0],
    )

    assert raw["status"] == "success" and raw["metadata"]["api_total_count"] == 45
    assert raw["metadata"]["total_records"] == 45 and raw["metadata"]["externalized"] is True
    assert "共 45 条" in raw["summary"]
    assert "白云区" in raw["summary"]
    expected_all = [
        _expected_observation(r, district_code=r["districtCode"], Code=r["districtCode"],
                              DistrictCode=r["districtCode"]) for r in items
    ]
    _assert_chain("query_gd_suncere_district_day", raw, tmp_path, "success", expected_all[:24])


@pytest.mark.asyncio
async def test_district_day_zero_rows_is_empty(monkeypatch, tmp_path):
    _install(monkeypatch, {"_make_request": [
        {"success": True, "result": {"items": [], "totalCount": 0}},
    ]})

    raw = gd.QueryGDSuncereDataTool.query_district_day_data(
        start_time=HOUR[0], end_time=HOUR[1], districts=["白云区"], context=_context(tmp_path)[0],
    )

    _assert_chain("query_gd_suncere_district_day", raw, tmp_path, "empty", [])
    assert "匹配 0 条" in raw["summary"]


# ---------------------------------------------------------------- query_gd_suncere_station_hour_new

@pytest.mark.asyncio
async def test_station_hour_stations_only_zero_rows_regression(monkeypatch, tmp_path):
    """回归：只传 stations 时零行路径曾对 cities=None 做 join 抛 TypeError 被伪装成 failed。"""
    _install(monkeypatch, {"query_station_hour_data": [{"success": True, "result": []}]})

    raw = gd.execute_query_gd_suncere_station_hour_real(
        start_time=HOUR[0], end_time=HOUR[1], stations=["麓湖"], context=_context(tmp_path)[0],
    )

    assert (raw["status"], raw["success"]) == ("empty", True)
    assert "麓湖" in raw["summary"] and "匹配 0 条" in raw["summary"]
    _assert_chain("query_gd_suncere_station_hour_new", raw, tmp_path, "empty", [])


@pytest.mark.asyncio
async def test_station_hour_city_without_type_is_failed_not_empty(monkeypatch, tmp_path):
    """目录已确认该城市没有此类型站点、接口未调用：未执行 → failed，不是零行。"""
    _install(monkeypatch, {})

    raw = gd.execute_query_gd_suncere_station_hour_real(
        start_time=HOUR[0], end_time=HOUR[1], cities=["广州"], station_type="3.0",
        context=_context(tmp_path)[0],
    )

    assert raw["status"] == "failed" and raw["data"] is None
    assert "查询未执行" in raw["summary"] and "市控" in raw["summary"]
    _assert_chain("query_gd_suncere_station_hour_new", raw, tmp_path, "failed", None)


@pytest.mark.asyncio
async def test_station_hour_one_unresolved_city_is_partial(monkeypatch, tmp_path):
    rows = [ROW, dict(ROW, timePoint="2026-12-10 11:00:00")]
    _install(monkeypatch, {"query_station_hour_data": [{"success": True, "result": rows}]})
    _ = rows  # data 期望改用工具实际返回（含派生字段）

    raw = gd.execute_query_gd_suncere_station_hour_real(
        start_time=HOUR[0], end_time=HOUR[1], cities=["广州", "广洲"], context=_context(tmp_path)[0],
    )

    assert raw["status"] == "partial"
    assert raw["metadata"]["unresolved_cities"] == ["广洲"]
    assert "广洲 未在目录中匹配" in raw["summary"]
    assert raw["data"][0].get("station_name") is not None  # 工具补的派生字段
    _assert_chain("query_gd_suncere_station_hour_new", raw, tmp_path, "partial", raw["data"])


# ---------------------------------------------------------------- query_gd_suncere_regional_comparison

@pytest.mark.asyncio
async def test_regional_comparison_zero_rows_regression(monkeypatch, tmp_path):
    """回归：零行结果曾因取不存在的 metadata.total_records 抛 KeyError 被伪装成 failed。"""
    _install(monkeypatch, {"query_city_hour_data": [{"success": True, "result": []}]})

    raw = gd.QueryGDSuncereDataTool.query_regional_comparison(
        target_city="广州", nearby_cities=["佛山"],
        start_time=HOUR[0], end_time=HOUR[1], context=_context(tmp_path)[0],
    )

    assert (raw["status"], raw["success"]) == ("empty", True)
    assert "区域对比" in raw["summary"] and "匹配 0 条" in raw["summary"]
    assert raw["metadata"]["query_type"] == "regional_comparison"
    _assert_chain("query_gd_suncere_regional_comparison", raw, tmp_path, "empty", [])


# ---------------------------------------------------------------- query_gd_suncere_district_report

@pytest.mark.asyncio
async def test_district_filter_full_list_is_requested_once(monkeypatch, tmp_path):
    rows = [{"districtName": f"区{index}"} for index in range(500)]
    client = _install(monkeypatch, {})
    calls = []
    def request(endpoint, payload, **kwargs):
        calls.append(payload)
        assert len(calls) == 1
        return {"success": True, "result": rows}
    monkeypatch.setattr(client, "_make_request", request)
    raw = gd.execute_query_gd_suncere_district_report(
        start_time=DAY[0], end_time=DAY[1], districts=["白云区"],
        return_all=True, context=_context(tmp_path)[0],
    )
    assert len(calls) == 1 and not {"skipCount", "maxResultCount"}.intersection(calls[0])
    assert raw["metadata"]["participants"]["unidentified_count"] == 500
    _assert_chain("query_gd_suncere_district_report", raw, tmp_path, "partial", rows)


@pytest.mark.asyncio
async def test_district_report_unexpected_result_shape_is_failed(monkeypatch, tmp_path):
    _install(monkeypatch, {"_make_request": [{"success": True, "result": "unexpected-string"}]})

    raw = gd.execute_query_gd_suncere_district_report(
        start_time=DAY[0], end_time=DAY[1], districts=["白云区"], context=_context(tmp_path)[0],
    )

    assert raw["status"] == "failed" and raw["data"] is None
    assert "无法解释" in raw["summary"] and "本次无法确认" in raw["summary"]
    _assert_chain("query_gd_suncere_district_report", raw, tmp_path, "failed", None)


# ---------------------------------------------------------------- query_gd_suncere_station_day_new

@pytest.mark.asyncio
async def test_station_day_sampling_is_stated(monkeypatch, tmp_path):
    rows = [dict(ROW, stationCode=f"100{i}A") for i in range(30)]
    _install(monkeypatch, {"query_station_day_data": [{"success": True, "result": rows}]})
    context, saved = _context(tmp_path)

    raw = gd.QueryGDSuncereDataTool.query_station_day_data(
        cities=["广州"], start_date=DAY[0], end_date=DAY[1], context=context,
    )

    assert raw["metadata"]["quality"]["missing_codes"] and "未返回编码" in raw["summary"]
    assert raw["status"] == "partial" and raw["metadata"]["sample_count"] == 24
    assert raw["metadata"]["total_records"] == 30 and saved["rows"] == 30
    assert "首中尾采样的 24 条样本" in raw["summary"]
    _assert_chain("query_gd_suncere_station_day_new", raw, tmp_path, "partial", raw["data"])


@pytest.mark.asyncio
async def test_station_day_all_unresolved_is_failed_with_candidates(monkeypatch, tmp_path):
    _install(monkeypatch, {})

    raw = gd.QueryGDSuncereDataTool.query_station_day_data(
        stations=["不存在站xyz"], start_date=DAY[0], end_date=DAY[1], context=_context(tmp_path)[0],
    )

    assert raw["status"] == "failed" and "未匹配到站点编码" in raw["summary"]
    assert "查询未执行" in raw["summary"]
    assert "unresolved_stations" in raw["metadata"]
    _assert_chain("query_gd_suncere_station_day_new", raw, tmp_path, "failed", None)

@pytest.mark.asyncio
async def test_city_day_parameters_and_quality_reach_model(monkeypatch, tmp_path):
    client = _install(monkeypatch, {})
    sent = {}
    def fetch(**kwargs):
        sent.update(kwargs)
        return {"success": True, "result": [
            {"Code": "440100", "Name": "广州", "TimePoint": DAY[0], "NO2": "0(A)", "DataType": 0},
            {"Code": "440100", "Name": "广州", "TimePoint": DAY[1], "NO2": "—", "DataType": 0},
        ]}
    monkeypatch.setattr(client, "query_city_day_data", fetch)
    raw = gd.QueryGDSuncereDataTool.query_city_day_data(
        cities=["广州"], start_date=DAY[0], end_date=DAY[1], ns_type=1,
        cal_area_type=3, data_type=0, context=_context(tmp_path)[0],
    )
    assert (sent["ns_type"], sent["cal_area_type"], sent["data_type"]) == (1, 3, 0)
    assert raw["metadata"]["quality"]["missing_days_by_code"] == {"440100": 5}
    assert raw["data"][0]["measurements"]["NO2"] == 0
    assert raw["data"][1]["measurements"]["NO2"] is None
    assert "5个城市日" in raw["summary"] and "NO2 缺测1" in raw["summary"]
    _assert_chain("query_gd_suncere_city_day", raw, tmp_path, "partial", raw["data"])


@pytest.mark.asyncio
async def test_structured_hour_gap_survives_session_projection(monkeypatch, tmp_path):
    row = dict(Code="440100", Name="广州", TimePoint="2026-12-10 00:00:00", DataType=1,
               PM2_5=0, PM10=15, SO2=3, NO2=8, CO=0.5, O3=12)
    _install(monkeypatch, {"query_city_hour_data": [{"success": True, "result": [row]}]})
    raw = gd.QueryGDSuncereDataTool.query_city_hour_data(
        cities=["广州"], start_time="2026-12-10 00:00:00", end_time="2026-12-10 02:00:00",
        response_format="structured", data_type=1, context=_context(tmp_path)[0],
    )
    assert "2个城市小时" in raw["summary"] and "审核实况" in raw["summary"]
    assert raw["metadata"]["quality"]["coverage"]["observed_slots"] == 1
    _assert_chain("query_gd_suncere_city_hour", raw, tmp_path, "partial", raw["data"])


@pytest.mark.asyncio
async def test_optional_missing_value_keeps_usable_hour_and_warning(monkeypatch, tmp_path):
    stamp = "2026-12-10 01:00:00"
    row = dict(Code="440100", Name="广州", TimePoint=stamp, DataType=1,
               PM2_5=0, PM10=15, SO2=-99, NO2=8, CO=0.5, O3=12)
    _install(monkeypatch, {"query_city_hour_data": [{"success": True, "result": [row]}]})
    raw = gd.QueryGDSuncereDataTool.query_city_hour_data(
        cities=["广州"], start_time=stamp, end_time=stamp,
        response_format="structured", data_type=1, context=_context(tmp_path)[0],
    )
    assert raw["status"] == "success", raw["summary"]
    assert "SO2 缺测1" in raw["summary"]
    assert raw["data"][0]["measurements"]["SO2"] is None
    assert raw["data"][0]["measurements"]["PM2_5"] == 0
    _assert_chain("query_gd_suncere_city_hour", raw, tmp_path, "success", raw["data"])
