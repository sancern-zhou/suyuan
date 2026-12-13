"""gd_suncere 包装层返回契约链路测试（零网络、零数据库）。

覆盖《查询类工具开发规范》在包装层的落地：
- wrapper 参数校验失败：显式 status=failed、success=False、data=None；
- ``_apply_externalization_if_needed`` 后处理：保留底层 success/empty/partial/failed，
  缺 status 的历史路径按 success 推断补齐；
- 外部化采样：summary/metadata 声明总量、样本量与 file_path；
- 工具原始结果 → tool_adapter._standardize_tool_result → SessionMemory 历史投影
  → agent_runtime._round_progress 的完整链路（对齐共享层 a8c3b25d6 的写法）。

不依赖工具注册表与部署项目；数据源一律 monkeypatch 假函数。
"""

import json
from types import SimpleNamespace

import pytest

import app.tools.query.query_gd_suncere as gd_pkg
from app.tools.query.query_gd_suncere import tool_wrapper


STUB_FILE_PATH = "sessions/s1/resources/suncere_wrapper_rows.json"


def make_rows(count: int):
    return [{"city": "广州", "PM2_5": i} for i in range(count)]


class StubContext:
    """只提供 save_data 的最小上下文，代替 ExecutionContext（不触网络/数据库）。"""

    def __init__(self, path: str = STUB_FILE_PATH):
        self.saved_payloads = []
        self._path = path

    def save_data(self, data, schema=None, metadata=None):
        self.saved_payloads.append(data)
        return self._path


def make_stub_data_manager(path="sessions/s1/resources/old_standard_rows.json"):
    """旧标准模块使用 context.data_manager.save_data，这里给同等最小桩。"""
    return SimpleNamespace(save_data=lambda **kwargs: path)


WRAPPER_VALIDATION_CASES = [
    (
        tool_wrapper.QueryGDSuncereStationHourTool,
        "query_gd_suncere_station_hour_new",
        {"start_time": "2026-12-01 00:00:00", "end_time": "2026-12-01 23:00:00"},
    ),
    (
        tool_wrapper.QueryGDSuncereStationDayTool,
        "query_gd_suncere_station_day_new",
        {"start_date": "2026-12-01", "end_date": "2026-12-02"},
    ),
    (
        tool_wrapper.QueryGDSuncereDistrictDayTool,
        "query_gd_suncere_district_day",
        {"start_time": "2026-12-01 00:00:00", "end_time": "2026-12-02 23:59:59"},
    ),
    (
        tool_wrapper.QueryGDSuncereDistrictReportTool,
        "query_gd_suncere_district_report",
        {"start_time": "2026-12-01 00:00:00", "end_time": "2026-12-31 23:59:59"},
    ),
]


# ---------------------------------------------------------------------------
# 1. wrapper 参数校验失败：显式 failed、data=None
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_cls,tool_name,kwargs",
    WRAPPER_VALIDATION_CASES,
    ids=[case[1] for case in WRAPPER_VALIDATION_CASES],
)
async def test_wrapper_param_validation_failure_is_failed_with_null_data(
    tool_cls, tool_name, kwargs
):
    tool = tool_cls()
    result = await tool.execute(context=None, **kwargs)

    assert result["status"] == "failed"
    assert result["success"] is False
    assert result["data"] is None
    # 校验失败保留可执行的纠正信息
    assert result["metadata"].get("suggestion")


@pytest.mark.asyncio
async def test_station_hour_validation_failure_reaches_model_and_progress(tmp_path):
    from app.agent.memory.session_memory import SessionMemory
    from app.agent.runtime.agent_runtime import _round_progress
    from app.agent.tool_adapter import _standardize_tool_result

    tool = tool_wrapper.QueryGDSuncereStationHourTool()
    raw = await tool.execute(
        context=None,
        start_time="2026-12-01 00:00:00",
        end_time="2026-12-01 23:00:00",
    )
    result = _standardize_tool_result("query_gd_suncere_station_hour_new", raw, 0.1)
    record = {
        "tool_name": "query_gd_suncere_station_hour_new",
        "tool_use_id": "toolu_validation",
        "tool_input": {"start_time": "2026-12-01 00:00:00"},
        "result": result,
    }
    session = SessionMemory("suncere-wrapper-validation", base_dir=tmp_path)
    session.add_user_message("查站点小时数据")
    session.add_streaming_tool_results([record])
    content = json.loads(session.get_messages_for_llm()[-1]["content"][0]["content"])

    assert (content["status"], content["success"], content["data"]) == ("failed", False, None)
    assert "必须提供cities或stations参数" in content["summary"]
    progress, _ = _round_progress([record], None)
    assert progress is False


# ---------------------------------------------------------------------------
# 2. 外部化后处理：保留底层状态、补齐缺失 status
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "success", "data", "expected_data_len"),
    [
        ("success", True, make_rows(30), 24),
        ("partial", True, make_rows(30), 24),
        ("success", True, make_rows(5), 5),
        ("partial", True, make_rows(10), 10),
        ("empty", True, [], 0),
        ("failed", False, None, None),
    ],
)
def test_externalization_preserves_bottom_status(status, success, data, expected_data_len):
    result = {
        "status": status,
        "success": success,
        "data": data,
        "metadata": {},
        "summary": "底层结果",
    }
    out = tool_wrapper._apply_externalization_if_needed(
        result, StubContext(), "query_gd_suncere_city_hour"
    )

    assert out["status"] == status
    assert out["success"] is success
    if expected_data_len is None:
        assert out["data"] is None
    else:
        assert len(out["data"]) == expected_data_len
    if data is None or len(data) <= 24:
        assert "externalized" not in out


@pytest.mark.parametrize(
    ("success", "expected_status"),
    [(True, "success"), (False, "failed")],
)
def test_missing_status_is_inferred_from_success(success, expected_status):
    result = {"success": success, "data": [], "metadata": {}, "summary": "历史路径"}
    out = tool_wrapper._apply_externalization_if_needed(
        result, StubContext(), "query_gd_suncere_city_hour"
    )
    assert out["status"] == expected_status


def test_externalization_declares_total_sample_and_file_path():
    ctx = StubContext()
    rows = make_rows(50)
    result = {
        "status": "success",
        "success": True,
        "data": list(rows),
        "metadata": {},
        "summary": "成功获取区县日报数据共 50 条",
    }
    out = tool_wrapper._apply_externalization_if_needed(
        result, ctx, "query_gd_suncere_district_day"
    )

    assert len(out["data"]) == 24
    assert out["externalized"] is True
    assert out["original_count"] == 50
    assert out["sample_count"] == 24
    assert out["file_path"] == STUB_FILE_PATH
    assert out["metadata"]["externalized"] is True
    assert out["metadata"]["sample_count"] == 24
    assert out["metadata"]["original_count"] == 50
    assert out["metadata"]["file_path"] == STUB_FILE_PATH
    # summary 同时声明总量、样本量与资源引用
    assert "50" in out["summary"]
    assert "24" in out["summary"]
    assert STUB_FILE_PATH in out["summary"]
    assert len(ctx.saved_payloads) == 1


def test_externalization_keeps_existing_file_path_result():
    rows = make_rows(40)
    result = {
        "status": "partial",
        "success": True,
        "data": list(rows),
        "file_path": "sessions/s1/resources/already_saved.json",
        "metadata": {},
        "summary": "部分结果",
    }
    out = tool_wrapper._apply_externalization_if_needed(
        result, StubContext(), "query_gd_suncere_city_day"
    )

    assert out["status"] == "partial"
    assert out["data"] == rows[:24]
    assert "already_saved.json" in out["summary"]
    assert out["metadata"]["externalized"] is True


# ---------------------------------------------------------------------------
# 3. 完整链路：wrapper → 适配层标准化 → 历史投影 → 进展判定
# ---------------------------------------------------------------------------


def _run_memory_projection(tmp_path, tool_name, standardized, tool_input):
    from app.agent.memory.session_memory import SessionMemory

    record = {
        "tool_name": tool_name,
        "tool_use_id": "toolu_1",
        "tool_input": tool_input,
        "result": standardized,
    }
    session = SessionMemory("suncere-wrapper-chain", base_dir=tmp_path)
    session.add_user_message("查数据")
    session.add_streaming_tool_results([record])
    content = json.loads(session.get_messages_for_llm()[-1]["content"][0]["content"])
    return record, content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "success", "expect_progress"),
    [
        ("success", True, True),
        ("partial", True, True),
        ("empty", True, False),
        ("failed", False, False),
    ],
)
async def test_bottom_status_flows_through_wrapper_to_model_and_progress(
    tmp_path, monkeypatch, status, success, expect_progress
):
    from app.agent.runtime.agent_runtime import _round_progress
    from app.agent.tool_adapter import _standardize_tool_result

    data_by_status = {
        "success": make_rows(30),
        "partial": make_rows(10),
        "empty": [],
        "failed": None,
    }

    def fake_execute(**kwargs):
        return {
            "status": status,
            "success": success,
            "data": data_by_status[status],
            "metadata": {"tool_name": "query_gd_suncere_station_day"},
            "summary": f"底层{status}结果",
        }

    monkeypatch.setattr(gd_pkg, "execute_query_gd_suncere_station_day", fake_execute)

    tool = tool_wrapper.QueryGDSuncereStationDayTool()
    raw = await tool.execute(
        context=StubContext(),
        start_date="2026-12-01",
        end_date="2026-12-02",
        cities=["广州"],
    )

    # 后处理不改写底层状态
    assert (raw["status"], raw["success"]) == (status, success)

    standardized = _standardize_tool_result("query_gd_suncere_station_day", raw, 0.1)
    assert (standardized["status"], standardized["success"]) == (status, success)

    record, content = _run_memory_projection(
        tmp_path,
        "query_gd_suncere_station_day",
        standardized,
        {"cities": ["广州"]},
    )
    # 历史投影后 status / success / summary 仍可区分；success>24 条会被外部化并追加采样说明
    assert (content["status"], content["success"]) == (status, success)
    if status == "success" and len(data_by_status[status]) > 24:
        assert content["summary"].startswith(f"底层{status}结果")
        assert "24 条样例" in content["summary"]
    else:
        assert content["summary"] == f"底层{status}结果"
    if status == "failed":
        assert content["data"] is None
    elif status == "empty":
        assert content["data"] == []

    progress, _ = _round_progress([record], None)
    assert progress is expect_progress


@pytest.mark.asyncio
async def test_district_day_externalized_success_reaches_model_and_progress(
    tmp_path, monkeypatch
):
    from app.agent.runtime.agent_runtime import _round_progress
    from app.agent.tool_adapter import _standardize_tool_result

    rows = make_rows(30)

    def fake_execute(**kwargs):
        return {
            "status": "success",
            "success": True,
            "data": list(rows),
            "metadata": {"tool_name": "query_gd_suncere_district_day"},
            "summary": "成功获取区县日报数据共 30 条，已保存为 data_x",
        }

    monkeypatch.setattr(gd_pkg, "execute_query_gd_suncere_district_day", fake_execute)

    tool = tool_wrapper.QueryGDSuncereDistrictDayTool()
    ctx = StubContext()
    raw = await tool.execute(
        context=ctx,
        start_time="2026-12-01 00:00:00",
        end_time="2026-12-02 23:59:59",
        districts=["清城区"],
    )

    assert raw["status"] == "success"
    assert raw["success"] is True
    assert len(raw["data"]) == 24
    assert raw["metadata"]["externalized"] is True

    standardized = _standardize_tool_result("query_gd_suncere_district_day", raw, 0.1)
    record, content = _run_memory_projection(
        tmp_path,
        "query_gd_suncere_district_day",
        standardized,
        {"districts": ["清城区"]},
    )

    assert (content["status"], content["success"]) == ("success", True)
    assert len(content["data"]) == 24
    # 模型可见 summary 必须同时写总量、样本量与 file_path
    assert "30" in content["summary"]
    assert "24" in content["summary"]
    assert STUB_FILE_PATH in content["summary"]

    progress, _ = _round_progress([record], None)
    assert progress is True


@pytest.mark.asyncio
async def test_statusless_success_result_gets_status_from_wrapper(tmp_path, monkeypatch):
    from app.agent.tool_adapter import _standardize_tool_result

    def fake_execute(**kwargs):
        # 历史路径：不带 status 的成功结果
        return {
            "success": True,
            "data": make_rows(30),
            "metadata": {"tool_name": "query_gd_suncere_station_day"},
            "summary": "成功获取站点日报数据共 30 条",
        }

    monkeypatch.setattr(gd_pkg, "execute_query_gd_suncere_station_day", fake_execute)

    tool = tool_wrapper.QueryGDSuncereStationDayTool()
    raw = await tool.execute(
        context=StubContext(),
        start_date="2026-12-01",
        end_date="2026-12-02",
        cities=["广州"],
    )

    assert raw["status"] == "success"
    standardized = _standardize_tool_result("query_gd_suncere_station_day", raw, 0.1)
    # 补齐后四核心字段 + data 齐全，适配层应原样透传
    assert standardized["status"] == "success"
    assert standardized["success"] is True


@pytest.mark.asyncio
async def test_statusless_failed_result_gets_failed_status(tmp_path, monkeypatch):
    from app.agent.runtime.agent_runtime import _round_progress
    from app.agent.tool_adapter import _standardize_tool_result

    def fake_execute(**kwargs):
        return {
            "success": False,
            "error": "API 查询失败: 上游错误",
            "data": None,
            "metadata": {"tool_name": "query_gd_suncere_station_day"},
            "summary": "查询失败: 上游错误",
        }

    monkeypatch.setattr(gd_pkg, "execute_query_gd_suncere_station_day", fake_execute)

    tool = tool_wrapper.QueryGDSuncereStationDayTool()
    raw = await tool.execute(
        context=StubContext(),
        start_date="2026-12-01",
        end_date="2026-12-02",
        cities=["广州"],
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)

    standardized = _standardize_tool_result("query_gd_suncere_station_day", raw, 0.1)
    record, content = _run_memory_projection(
        tmp_path,
        "query_gd_suncere_station_day",
        standardized,
        {"cities": ["广州"]},
    )
    assert (content["status"], content["success"], content["data"]) == ("failed", False, None)
    progress, _ = _round_progress([record], None)
    assert progress is False


# ---------------------------------------------------------------------------
# 4. 休眠工具 query_gd_suncere_city_day_old_standard 的解析失败 / 采样声明
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_city_day_old_standard_unresolved_city_returns_structured_failed(
    monkeypatch,
):
    from app.tools.query.query_gd_suncere import tool_city_day_old_standard as mod

    class FakeResolver:
        CITY_CODE_MAP = {"广州": "440100", "深圳": "440300"}

        def resolve_city_codes(self, names):
            return []

    monkeypatch.setattr(mod, "GeoMappingResolver", FakeResolver)

    result = await mod.execute_query_city_day_old_standard(
        cities=["不存在的城市"],
        start_date="2026-12-01",
        end_date="2026-12-02",
        context=None,
    )

    # 不再裸抛异常：结构化 failed，data=None
    assert (result["status"], result["success"], result["data"]) == ("failed", False, None)
    assert "无法识别城市名称" in result["summary"]
    assert "查询未执行" in result["summary"]
    assert result["metadata"]["candidates"] == []


@pytest.mark.asyncio
async def test_city_day_old_standard_success_declares_sample(tmp_path, monkeypatch):
    from app.tools.query.query_gd_suncere import tool_city_day_old_standard as mod

    def make_item(idx):
        return {
            "measurements": {
                "PM2_5": str(10 + idx % 20),
                "PM10": str(20 + idx % 30),
                "SO2": "5",
                "NO2": "8",
                "CO": "0.6",
                "O3_8h": "50",
            }
        }

    class FakeClient:
        def query_city_day_old_standard(self, **kwargs):
            items = [make_item(i) for i in range(40)]
            return {"success": True, "result": {"items": items, "totalCount": 40}}

    fake_standardizer = SimpleNamespace(standardize=lambda records, schema=None: list(records))

    monkeypatch.setattr(mod, "get_gd_suncere_api_client", lambda: FakeClient())
    monkeypatch.setattr(mod, "get_data_standardizer", lambda: fake_standardizer)

    result = await mod.execute_query_city_day_old_standard(
        cities=["广州"],
        start_date="2026-12-01",
        end_date="2026-12-20",
        context=SimpleNamespace(data_manager=make_stub_data_manager()),
    )

    assert (result["status"], result["success"]) == ("success", True)
    assert result["metadata"]["total_records"] == 40
    assert result["metadata"]["sample_count"] == 24
    assert result["metadata"]["externalized"] is True
    assert len(result["data"]) == 24
    # 成功 summary 不得只说「成功获取…」而不说采样与引用
    assert "40" in result["summary"]
    assert "24" in result["summary"]
    assert "old_standard_rows.json" in result["summary"]
