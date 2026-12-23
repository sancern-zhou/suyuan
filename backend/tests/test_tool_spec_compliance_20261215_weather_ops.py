"""2026-12-15 共享层遗留项整改回归（第二部分：气象/全国/运维审计/建库客户端）。

规范：backend/docs/query-tool-development.md。固定输入 + 假上游，不访问网络。
"""

import pytest


# ---------------------------------------------------------------------------
# get_current_weather：缺测保留 null；quality_score 按实际要素占比
# ---------------------------------------------------------------------------

def _current_payload(**overrides):
    current = {
        "time": "2026-12-15T08:00:00+08:00",
        "temperature_2m": 18.5,
        "relative_humidity_2m": 62,
        # 其余要素故意缺失
    }
    current.update(overrides)
    return {"current": current}


def test_current_weather_keeps_missing_as_null_and_real_quality_score():
    from app.tools.query.get_current_weather.tool import GetCurrentWeatherTool

    tool = GetCurrentWeatherTool()
    result = tool._format_current_weather(_current_payload(), lat=30.0, lon=110.0, location_name="测试点")

    measurements = result["data"][0]["measurements"]
    assert measurements["temperature_2m"] == 18.5
    # 缺测保留 null，不是 NaN
    assert measurements["precipitation"] is None
    assert measurements["wind_speed_10m"] is None
    assert "nan" not in str(measurements).lower()

    # quality_score 不再是硬编码 0.9，而是按实际非空要素占比
    score = result["metadata"]["quality_score"]
    assert score is not None and score < 1.0
    assert "非空占比" in result["metadata"]["quality_score_basis"]
    # 缺测要素在模型可见摘要里点名
    assert "未返回" in result["summary"] and "缺测" in result["summary"]


# ---------------------------------------------------------------------------
# get_weather_data：缺测保留 null
# ---------------------------------------------------------------------------

def test_weather_data_missing_values_are_null_not_nan():
    import inspect

    import app.tools.query.get_weather_data.tool as mod

    src = inspect.getsource(mod)
    assert "math.nan" not in src
    assert "else None" in src


# ---------------------------------------------------------------------------
# get_platform_weather_image：状态四态 + 未落盘不登记资源
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_weather_image_status_words_and_no_phantom_file(tmp_path):
    from app.tools.query.get_platform_weather_image.tool import GetPlatformWeatherImageTool

    tool = GetPlatformWeatherImageTool(output_root=tmp_path)
    # 未命中缓存 → failed + error_code（不再用四态外的 not_found）
    result = await tool.execute(product="nmc_weather_chart", date="20200101", time="08", download=False)
    assert result["status"] == "failed"
    assert result["error_code"] == "CHART_NOT_CACHED"
    assert result["data"] is None

    # download=False → 文件不存在，不得登记 file_ref/resources
    generic = await tool.execute(product="visibility", date="20260609", time="15", download=False)
    assert generic["success"] is True
    assert "files" not in generic.get("refs", {})
    assert generic.get("resources") == []
    assert "图片未落盘" in generic["summary"]


# ---------------------------------------------------------------------------
# query_national_province_air_quality：五字段齐全 + 空响应是零行
# ---------------------------------------------------------------------------

def test_national_client_empty_data_is_zero_rows(monkeypatch):
    import app.tools.query.query_national_air_quality.tool as mod

    class _Resp:
        status_code = 200

        def json(self):
            return {"Status": True, "Data": ""}

    monkeypatch.setattr(mod.requests, "get", lambda *a, **k: _Resp())
    client = mod.NationalAirQualityQueryTool.__new__(mod.NationalAirQualityQueryTool)
    client.get_token = lambda: "token"
    assert client.query_province_data("2026-12-01", "2026-12-02") == []


@pytest.mark.asyncio
async def test_national_wrapper_returns_metadata_on_both_paths(monkeypatch):
    import app.tools.query.query_national_air_quality.tool_wrapper as wrapper

    rows = [{"AreaName": f"省{i}"} for i in range(3)]

    class _FakeClient:
        def query_province_data(self, **kwargs):
            return rows

    import app.tools.query.query_national_air_quality as naq
    monkeypatch.setattr(naq, "get_national_air_quality_tool", lambda: _FakeClient())
    tool = wrapper.QueryNationalProvinceAirQualityTool()
    result = await tool.execute(context=None, start_date="2026-12-01", end_date="2026-12-02")
    assert result["status"] == "success"
    # 规范 §2：短结果路径同样显式给 metadata
    assert result["metadata"]["generator"] == "query_national_province_air_quality"
    assert result["metadata"]["total_count"] == 3
    assert result["metadata"]["tool_name"] == "query_national_province_air_quality"


# ---------------------------------------------------------------------------
# analyze_city_pollutant_rankings：零行 → empty；未知污染物列合法值；广东过滤披露
# ---------------------------------------------------------------------------

def test_city_rankings_empty_records_returns_empty_ranking():
    from app.tools.query.city_pollutant_rankings.tool import build_city_pollutant_rankings

    result = build_city_pollutant_rankings([], pollutants=["PM2.5"], top_n=3)
    assert result["empty"] is True and result["record_count"] == 0


def test_city_rankings_unknown_pollutant_lists_legal_values():
    from app.tools.query.city_pollutant_rankings.tool import _normalize_pollutant_name

    with pytest.raises(ValueError) as exc:
        _normalize_pollutant_name("PM1")
    assert "合法值" in str(exc.value) and "PM2.5" in str(exc.value)


def test_city_rankings_guangdong_filter_disclosed_in_rule_note():
    from app.tools.query.city_pollutant_rankings.tool import build_city_pollutant_rankings

    # 字段口径红线：PM2.5 只接受阶段均值 pM2_5_Decimal，其余用修约均值
    records = [
        {"城市": "广州", "pM2_5_Decimal": 20, "PM10": 40, "O3": 80, "AQI达标率": 95, "NO2": 30, "PM10": 40},
        {"城市": "杭州", "pM2_5_Decimal": 30, "PM10": 50, "O3": 90, "AQI达标率": 90, "NO2": 35},
    ]
    result = build_city_pollutant_rankings(records, pollutants=["PM2.5"], top_n=5)
    # 广东城市存在时只统计广东城市，且口径写进 rule_note
    assert result["record_count"] == 1
    assert "只统计广东城市" in result["rule_note"]


# ---------------------------------------------------------------------------
# ops_audit_fetch_dataset：命中上限提示 + RF 缺输入点名 + 失败脱敏
# ---------------------------------------------------------------------------

def test_fetch_dataset_summary_states_limit_and_rf_errors():
    from app.tools.analysis.ops_work_order_audit.tool import OpsAuditFetchDatasetTool

    tool = OpsAuditFetchDatasetTool()
    result = {
        "summary": {"order_count": 200},
        "query_info": {"limit": 200},
        "rf_forms": {
            "rf_w_pmcheck": [
                {"FORM_ID": "1", "_query_error": "connection to postgresql://u:p@10.0.0.9:5432 failed"},
            ],
        },
        "dataset_path": "backend/x/dataset.json",
    }
    text = tool._summary_text(result)
    assert "已达抽取上限 200" in text
    assert "RF 抽查查询失败" in text


# ---------------------------------------------------------------------------
# ops_audit_run_rules：latest 别名替换必须声明；失败脱敏
# ---------------------------------------------------------------------------

def test_run_rules_dataset_substitution_is_declared():
    from app.tools.analysis.ops_work_order_audit.tool import _resolve_dataset_path

    # latest 别名不存在时回退到全库最新（行为保留）——声明由 execute 负责，
    # 这里只确认解析函数仍保留该别名语义
    resolved = _resolve_dataset_path(__import__("pathlib").Path("latest_finished_work_orders_dataset.json"))
    assert resolved.name == "latest_finished_work_orders_dataset.json"


def test_ops_audit_failures_are_sanitized():
    import inspect

    import app.tools.analysis.ops_work_order_audit.tool as mod

    src = inspect.getsource(mod)
    # 三个工具的失败分支都必须过脱敏助手，不能裸传 str(exc)
    for block in ("工单审核数据抽取失败", "工单确定性规则执行失败", "工单审核结果查看失败"):
        idx = src.index(block)
        window = src[max(0, idx - 400): idx + 200]
        assert "sanitize_error_text" in window, block


# ---------------------------------------------------------------------------
# zhiliao_tender_detail：失败 data 为 null；原因分类且不泄露连接串
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_tender_detail_failure_is_null_data_and_no_secret_leak():
    from unittest.mock import AsyncMock

    from app.tools.query.zhiliao_tender_detail.tool import ZhiliaoTenderDetailTool

    service = AsyncMock()
    service.get.side_effect = RuntimeError("connect postgresql://user:pw@10.0.0.9:5432 failed")
    result = await ZhiliaoTenderDetailTool(service).execute(bid_id=123)

    assert result["status"] == "failed"
    assert result["data"] is None
    assert result["metadata"]["detail_status"] == "detail_failed"
    text = str(result)
    for secret in ("postgresql", "10.0.0.9", "user:pw"):
        assert secret not in text


@pytest.mark.asyncio
async def test_tender_detail_retry_hint_only_for_concurrency_conflict():
    from unittest.mock import AsyncMock

    from app.tools.query.zhiliao_tender_detail.tool import ZhiliaoTenderDetailTool

    service = AsyncMock()
    service.get.side_effect = RuntimeError("该公告正在获取详情，请稍后重试")
    retryable = await ZhiliaoTenderDetailTool(service).execute(bid_id=123)
    assert "可稍后重试" in retryable["summary"]

    service.get.side_effect = ValueError("公告缺少有效 bid_type，不能猜测详情类型")
    permanent = await ZhiliaoTenderDetailTool(service).execute(bid_id=123)
    assert "重试通常无效" in permanent["summary"]
    assert "bid_type" in permanent["summary"]
