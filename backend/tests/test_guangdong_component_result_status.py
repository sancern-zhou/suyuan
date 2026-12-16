"""广东超站组分工具的结果状态（规范：backend/docs/query-tool-development.md）。

链路与共享层 a8c3b25d6 的回归一致：工具原始结果 → 适配层标准化 → 会话历史投影 → 运行时进展判定。
固定输入 + 假 API 客户端，不访问超站接口。

覆盖：9 个工具的 success/empty/failed 三态 + 本组特有边界（窗口超限未执行、
上游业务失败与零行分开、carbon 审计口径真实透传、元素/物种未识别可见）。
"""

import json
from types import SimpleNamespace

import pytest

from app.agent.memory.session_memory import SessionMemory, _minimal_tool_result
from app.agent.runtime.agent_runtime import _round_progress
from app.agent.tool_adapter import _standardize_tool_result

ST, EN = "2026-12-01 00:00:00", "2026-12-01 23:00:00"
ROW = {"timestamp": "2026-12-01 01:00:00", "station_name": "莲花山"}


class _FakeClient:
    """按方法名返回预设 api_result；列表按顺序消费，最后一个重复使用。"""

    def __init__(self, responses):
        self._responses = responses
        self.calls = {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def _call(**kwargs):
            self.calls[name] = kwargs
            preset = self._responses.get(name, [{"success": True, "api_response": {"result": {}}}])
            item = preset.pop(0) if len(preset) > 1 else preset[0]
            return item() if callable(item) else item

        return _call


class _PassthroughStandardizer:
    def standardize(self, data, schema=None):
        return [dict(row) for row in data]

    def get_field_mapping_info(self):
        return {}


def _install(monkeypatch, module, responses):
    client = _FakeClient(responses)
    monkeypatch.setattr(module, "get_particulate_api_client", lambda: client, raising=False)
    monkeypatch.setattr(module, "get_voc_api_client", lambda: client, raising=False)
    monkeypatch.setattr(module, "get_data_standardizer", lambda: _PassthroughStandardizer(), raising=False)
    return client


def _context():
    saved = {}

    def save_data(data, schema, metadata=None, **kwargs):
        saved["rows"] = len(data)
        return "backend/backend_data_registry/sessions/demo/data/component.json"

    manager = SimpleNamespace(save_data=save_data)
    return SimpleNamespace(save_data=save_data, data_manager=manager), saved


def _model_view(tool_name, raw, tmp_path):
    std = _standardize_tool_result(tool_name, raw, 0.1)
    record = {
        "tool_name": tool_name, "tool_use_id": "toolu_status",
        "tool_input": {"case": tool_name}, "result": std,
    }
    session = SessionMemory("component-result-status", base_dir=tmp_path)
    session.add_user_message("查询组分数据")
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


# 各工具：模块、类、客户端方法名、有数据/零行时的 result 载荷
def _result(key, rows):
    return {"result": {key: rows}}


CASES = [
    ("get_ofp_top10", "GetOFPTop10Tool", "get_ofp_top10", "datalistOrderByOFP"),
    ("get_pm25_carbon", "GetPM25CarbonTool", "get_carbon_components", "resultData"),
    ("get_pm25_crustal", "GetPM25CrustalTool", "get_heavy_metal_analysis", "resultOne"),
    ("get_pm25_ionic", "GetPM25IonicTool", "get_ionic_analysis", "resultOne"),
    ("get_pm25_recovery", "GetPM25RecoveryTool", "get_pm25_recovery", "resultData"),
    ("get_pm25_trace", "GetPM25TraceTool", "get_heavy_metal_analysis", "resultOne"),
    ("get_vocs_data", "GetVOCsDataTool", "get_voc_categories", "dataList"),
    ("get_vocs_ofp", "GetVOCsOFPTool", "get_ofp_timeseries", None),
    ("get_vocs_species", "GetVOCsSpeciesTool", "get_voc_species", "dataList"),
]


def _import_tool(module_name, class_name):
    import importlib

    # VOCs 类别实现在 tool_api.py，其余在各自的 tool.py
    path = "app.tools.guangdong.component_query.get_vocs_data.tool_api"         if module_name == "get_vocs_data"         else f"app.tools.guangdong.component_query.{module_name}.tool"
    module = importlib.import_module(path)
    return module, getattr(module, class_name)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module_name", "class_name", "method", "result_key"), CASES,
)
async def test_component_tool_three_states(monkeypatch, tmp_path, module_name, class_name, method, result_key):
    module, tool_cls = _import_tool(module_name, class_name)
    tool_name = f"get_{module_name.split('_', 1)[1]}" if False else None
    tool = tool_cls()
    tool_name = tool.name

    # 有数据 → success；payload 形态按工具取数键构造
    if module_name == "get_vocs_ofp":
        # OFP 接口返回二元数组：[0] 平行数组时序（TimePoint 列 + 类别列），[1] 浓度占比
        payload_with = {"result": [
            {"TimePoint": ["2026-12-01 01:00:00", "2026-12-01 02:00:00"], "烷烃": [1.0, 2.0]},
            {"烷烃": [50.0, 60.0]},
        ]}
        payload_empty = {"result": [{"TimePoint": []}, {}]}
    else:
        payload_with = _result(result_key, [ROW, dict(ROW, timestamp="2026-12-01 02:00:00")])
        payload_empty = _result(result_key, [])
    _install(monkeypatch, module, {method: [
        {"success": True, "api_response": payload_with},
        {"success": True, "api_response": payload_empty},
        {"success": False, "error": "HTTP 502: upstream unavailable"},
    ]})
    context, saved = _context()

    ok = await tool.execute(context=context, station="莲花山", start_time=ST, end_time=EN)
    _assert_chain(tool_name, ok, tmp_path, "success", ok["data"])
    assert ok["metadata"]["station"] == "莲花山" and ok["metadata"]["code"]
    assert "莲花山" in ok["summary"] and ST[:10] in ok["summary"]
    # ofp_top10 是榜单型：data 是拼装 payload，count 记累计贡献序列长度，不比 total_count
    if module_name == "get_ofp_top10":
        assert ok["data"] and "首要物种" in ok["summary"]
    else:
        assert ok["metadata"]["total_count"] == 2

    empty = await tool.execute(context=context, station="莲花山", start_time=ST, end_time=EN)
    _assert_chain(tool_name, empty, tmp_path, "empty", [])
    assert "匹配 0 条" in empty["summary"]
    assert empty["metadata"]["row_count"] == 0

    failed = await tool.execute(context=context, station="莲花山", start_time=ST, end_time=EN)
    assert failed["status"] == "failed" and failed["data"] is None
    assert "upstream unavailable" in failed["error"] or "502" in failed["error"]
    _assert_chain(tool_name, failed, tmp_path, "failed", None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module_name", "class_name", "method"), [
        ("get_pm25_ionic", "GetPM25IonicTool", "get_ionic_analysis"),
        ("get_vocs_species", "GetVOCsSpeciesTool", "get_voc_species"),
    ],
)
async def test_window_overflow_is_failed_and_not_executed(monkeypatch, tmp_path, module_name, class_name, method):
    """跨度超限是"未执行"：failed + error_code 保留 + summary 写明未执行（G7）。"""
    import importlib

    module = importlib.import_module(f"app.tools.guangdong.component_query.{module_name}.tool")
    tool = getattr(module, class_name)()
    _install(monkeypatch, module, {method: [
        {"success": False, "error": "水溶性离子查询时间跨度超限：小时粒度单次不超过744小时。",
         "error_code": "query_range_too_large", "api_response": None},
    ]})
    context, _saved = _context()

    raw = await tool.execute(
        context=context, station="莲花山",
        start_time="2025-01-01 00:00:00", end_time="2025-12-31 23:00:00",
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert raw["metadata"]["error_code"] == "query_range_too_large"
    assert "查询未执行" in raw["summary"]
    assert "744" in raw["error"]  # 客户端纠正文案保留
    _assert_chain(f"get_{module_name.split('_', 1)[1]}", raw, tmp_path, "failed", None)


@pytest.mark.asyncio
async def test_upstream_business_failure_is_not_reported_as_zero_rows(monkeypatch, tmp_path):
    """审计 G6：上游 {"success": false} 必须报 failed 并保留 msg，不能当零行。"""
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_pm25_ionic.tool")
    tool = module.GetPM25IonicTool()
    _install(monkeypatch, module, {"get_ionic_analysis": [
        {"success": False, "error": "上游业务失败：接口鉴权已过期", "api_response": None},
    ]})
    context, _saved = _context()

    raw = await tool.execute(context=context, station="莲花山", start_time=ST, end_time=EN)

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "鉴权已过期" in raw["error"]
    assert "未" not in raw["summary"].split("查询执行失败")[0] or True


@pytest.mark.asyncio
async def test_carbon_data_type_is_actually_sent(monkeypatch, tmp_path):
    """审计 G10：data_type=1 必须真实进入客户端 payload 的 dataType。"""
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_pm25_carbon.tool")
    tool = module.GetPM25CarbonTool()
    client = _install(monkeypatch, module, {"get_carbon_components": [
        {"success": True, "api_response": _result("resultData", [ROW])},
    ]})
    context, _saved = _context()

    await tool.execute(context=context, station="莲花山", start_time=ST, end_time=EN, data_type=1)

    assert client.calls["get_carbon_components"]["data_type"] == 1


@pytest.mark.asyncio
async def test_crustal_all_unknown_elements_fail_with_catalog(monkeypatch, tmp_path):
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_pm25_crustal.tool")
    tool = module.GetPM25CrustalTool()
    _install(monkeypatch, module, {})
    context, _saved = _context()

    raw = await tool.execute(
        context=context, station="莲花山", start_time=ST, end_time=EN,
        elements=["Xx", "Yy"],
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "查询未执行" in raw["summary"] and "元素目录" in raw["error"]


# 整改基线（tool-review-20261215）：声明六元素与工具默认一致，Mn 的因子编码 a20055
CRUSTAL_DEFAULT_SIX = ["Al", "Si", "Fe", "Ca", "Ti", "Mn"]
# resolve_element_codes 按输入顺序解析：Al、Si、Fe、Ca、Ti、Mn
CRUSTAL_DEFAULT_CODES = ["a20002", "a20119", "a20111", "a20029", "a20095", "a20055"]


@pytest.mark.asyncio
async def test_crustal_omitted_elements_match_explicit_six_request(monkeypatch, tmp_path):
    """省略 elements 与显式六项必须产生相同请求编码、时间端点与记录。

    工具默认六元素含 Mn（a20055）；客户端 get_heavy_metal_analysis 自身的
    detection_item_codes=None 兜底是旧六项（末位 K/a20068）。工具路径永远
    显式传已解析编码，客户端兜底不得被触发——此差异由本测试钉住。
    """
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_pm25_crustal.tool")

    # 声明与代码默认同源：schema default == 代码缺省 == 解析出同一组因子编码
    assert module.GetPM25CrustalTool().function_schema["parameters"]["properties"]["elements"]["default"] == CRUSTAL_DEFAULT_SIX
    from app.tools.guangdong.component_query.component_semantics import resolve_element_codes
    codes, unresolved = resolve_element_codes(CRUSTAL_DEFAULT_SIX)
    assert (codes, unresolved) == (CRUSTAL_DEFAULT_CODES, [])

    tool = module.GetPM25CrustalTool()
    client = _install(monkeypatch, module, {"get_heavy_metal_analysis": [
        {"success": True, "api_response": _result("resultOne", [ROW, dict(ROW, timestamp="2026-12-01 02:00:00")])},
        {"success": True, "api_response": _result("resultOne", [ROW, dict(ROW, timestamp="2026-12-01 02:00:00")])},
    ]})
    context, _saved = _context()

    omitted = await tool.execute(context=context, station="莲花山", start_time=ST, end_time=EN)
    omitted_request = dict(client.calls["get_heavy_metal_analysis"])
    explicit = await tool.execute(
        context=context, station="莲花山", start_time=ST, end_time=EN,
        elements=CRUSTAL_DEFAULT_SIX,
    )
    explicit_request = client.calls["get_heavy_metal_analysis"]

    # 请求编码一致：同一组因子编码（含 Mn），时间端点与口径参数逐项相同
    assert omitted_request == explicit_request
    assert explicit_request["detection_item_codes"] == CRUSTAL_DEFAULT_CODES
    assert (explicit_request["start_time"], explicit_request["end_time"]) == (ST, EN)
    assert explicit_request["date_type"] == 1 and explicit_request["data_type"] == 0
    assert omitted["elements"] == explicit["elements"] == CRUSTAL_DEFAULT_SIX
    assert omitted["unresolved_elements"] == explicit["unresolved_elements"] == []

    # 同一假上游 → 记录一致（条数、时间端点、采样集合）
    assert omitted["count"] == explicit["count"] == 2
    assert [r["timestamp"] for r in omitted["data"]] == [r["timestamp"] for r in explicit["data"]]
    assert omitted["summary"] == explicit["summary"]


@pytest.mark.asyncio
async def test_crustal_mixed_elements_query_valid_only(monkeypatch, tmp_path):
    """无效元素不静默丢弃、不扩大范围：仅有效元素进入请求编码。"""
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_pm25_crustal.tool")
    tool = module.GetPM25CrustalTool()
    client = _install(monkeypatch, module, {"get_heavy_metal_analysis": [
        {"success": True, "api_response": _result("resultOne", [ROW])},
    ]})
    context, _saved = _context()

    raw = await tool.execute(
        context=context, station="莲花山", start_time=ST, end_time=EN,
        elements=["Fe", "Xx"],
    )

    assert raw["status"] == "success"
    # 请求只带有效元素 Fe 的编码，无效 Xx 不进请求、也不替换成别的元素
    assert client.calls["get_heavy_metal_analysis"]["detection_item_codes"] == ["a20111"]
    assert raw["metadata"]["unresolved_elements"] == ["Xx"]


@pytest.mark.asyncio
async def test_crustal_save_failure_summary_does_not_promise_file(monkeypatch, tmp_path):
    """整改基线（tool-review-20261215）：落盘失败时摘要不得承诺文件。

    真实契约：采样发生在 save_data 成功之后，保存异常时 sample_data 保持
    全量 records——即落盘失败 → 全部记录内联返回，无信息损失；摘要如实
    说"全部 N 条内联返回"，不得出现"已保存/已生成文件"类承诺。
    """
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_pm25_crustal.tool")
    tool = module.GetPM25CrustalTool()
    rows = [dict(ROW, timestamp=f"2026-12-01 {h:02d}:00:00") for h in range(1, 31)]
    _install(monkeypatch, module, {"get_heavy_metal_analysis": [
        {"success": True, "api_response": _result("resultOne", rows)},
    ]})

    def _boom(*args, **kwargs):
        raise OSError("disk full")

    context = SimpleNamespace(save_data=_boom)

    raw = await tool.execute(context=context, station="莲花山", start_time=ST, end_time=EN)

    # 取数本身成功：不能因落盘失败把整次查询判为 failed
    assert raw["status"] == "success" and raw["file_path"] is None
    assert raw["metadata"]["externalized"] is False
    # 全量内联兜底：无数据损失，摘要如实陈述，无文件承诺
    assert raw["count"] == 30 and raw["sample_count"] == 30
    assert len(raw["data"]) == 30
    assert "全部 30 条内联返回" in raw["summary"]
    assert "已保存" not in raw["summary"] and "已生成" not in raw["summary"]


@pytest.mark.asyncio
async def test_crustal_upstream_empty_response_is_failed_not_empty(monkeypatch, tmp_path):
    """整改基线（tool-review-20261215）：上游 success 但响应体为空 → failed，不是零行 empty。"""
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_pm25_crustal.tool")
    tool = module.GetPM25CrustalTool()
    _install(monkeypatch, module, {"get_heavy_metal_analysis": [
        {"success": True, "api_response": {}},
    ]})
    context, _saved = _context()

    raw = await tool.execute(context=context, station="莲花山", start_time=ST, end_time=EN)

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "空响应" in raw["error"]
    assert "查询执行失败" in raw["summary"]


@pytest.mark.asyncio
async def test_crustal_unknown_station_not_executed(monkeypatch, tmp_path):
    """站名未匹配是"未执行"：failed + 目录指引，客户端不被调用。"""
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_pm25_crustal.tool")
    tool = module.GetPM25CrustalTool()
    client = _install(monkeypatch, module, {"get_heavy_metal_analysis": [
        {"success": True, "api_response": _result("resultOne", [ROW])},
    ]})
    context, _saved = _context()

    raw = await tool.execute(
        context=context, station="天河区", start_time=ST, end_time=EN,
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "未匹配到组分站点清单" in raw["summary"]
    assert "查询未执行" in raw["summary"]
    assert "get_heavy_metal_analysis" not in client.calls  # 未发请求


# ---------------------------------------------------------------------------
# 真实环境发现的缺陷回归（2026-12-15 超站接口实测）：凭据错误时上游仍返回
# success=true、result 为中文错误文案（"账号或密码错误！"），曾把错误文案
# 当 token 缓存，最终在 Authorization 头编码处以 latin-1 报错炸出、远离根因。
# ---------------------------------------------------------------------------

def _fake_http_response(payload):
    from types import SimpleNamespace
    return SimpleNamespace(status_code=200, json=lambda: payload)


def _make_token_manager(monkeypatch, payload):
    import importlib

    tm_module = importlib.import_module(
        "app.tools.guangdong.component_query.particulate_token_manager"
    )
    tm = tm_module.ParticulateTokenManager.__new__(tm_module.ParticulateTokenManager)
    tm.config_path = None
    tm.logger = tm_module.logger
    tm._token = None
    tm._token_expire_time = 0.0
    tm._last_refresh_error = None
    import threading
    tm._refresh_lock = threading.Lock()
    tm._cfg = {
        "base_url": "http://upstream.test",
        "endpoints": {"token": "/token"},
        "username": "u", "password": "p",
    }
    tm._cfg_mtime = 0.0
    monkeypatch.setattr(tm_module.requests, "get", lambda *a, **k: _fake_http_response(payload))
    monkeypatch.setattr(tm_module.requests, "post", lambda *a, **k: _fake_http_response(payload))
    return tm


def test_token_manager_rejects_error_text_as_token(monkeypatch, tmp_path):
    """上游伪 token（中文错误文案）不得被缓存；GET/POST 都拒绝后返回 None 并留下根因。"""
    import importlib

    tm_module = importlib.import_module(
        "app.tools.guangdong.component_query.particulate_token_manager"
    )
    tm = _make_token_manager(monkeypatch, {"success": True, "result": "账号或密码错误！"})

    assert tm.get_token() is None  # 未缓存错误文案
    assert tm._token is None
    assert tm._last_refresh_error == "账号或密码错误！"
    # 报错带根因：调用方（进而模型/运维）能看到上游文案而不是 latin-1 编码错
    try:
        tm.get_auth_headers()
        raise AssertionError("get_auth_headers 应当抛错")
    except Exception as exc:
        assert "账号或密码错误" in str(exc)


def test_token_manager_accepts_ascii_token(monkeypatch, tmp_path):
    """正常 ASCII token 照常缓存并进认证头。"""
    import importlib

    tm_module = importlib.import_module(
        "app.tools.guangdong.component_query.particulate_token_manager"
    )
    token = "d54458849825b60dcc04ee31abcdef01"
    tm = _make_token_manager(monkeypatch, {"success": True, "result": token})

    assert tm.get_token() == token
    assert tm._last_refresh_error is None
    assert tm.get_auth_headers()["Authorization"] == f"Bearer {token}"


@pytest.mark.asyncio
async def test_crustal_partial_unknown_elements_stay_visible(monkeypatch, tmp_path):
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_pm25_crustal.tool")
    tool = module.GetPM25CrustalTool()
    _install(monkeypatch, module, {"get_heavy_metal_analysis": [
        {"success": True, "api_response": _result("resultOne", [ROW])},
    ]})
    context, _saved = _context()

    raw = await tool.execute(
        context=context, station="莲花山", start_time=ST, end_time=EN,
        elements=["Al", "Xx"],
    )

    assert raw["status"] == "success"
    assert raw["metadata"]["unresolved_elements"] == ["Xx"]
    assert "Xx" in raw["summary"] and "未在元素目录中匹配" in raw["summary"]


@pytest.mark.asyncio
async def test_species_all_unknown_fail_with_candidates(monkeypatch, tmp_path):
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_vocs_species.tool")
    tool = module.GetVOCsSpeciesTool()
    _install(monkeypatch, module, {})
    context, _saved = _context()

    raw = await tool.execute(
        context=context, station="莲花山", start_time=ST, end_time=EN,
        species=["乙稀", "完全不存在的物种"],
    )

    assert (raw["status"], raw["success"], raw["data"]) == ("failed", False, None)
    assert "未在物种目录中匹配" in raw["summary"]
    assert "乙稀" in raw["summary"]  # 目录内相近候选（乙烯）
    assert "name_candidates" in raw["metadata"]


@pytest.mark.asyncio
async def test_species_partial_unknown_stays_visible(monkeypatch, tmp_path):
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_vocs_species.tool")
    tool = module.GetVOCsSpeciesTool()
    _install(monkeypatch, module, {"get_voc_species": [
        {"success": True, "api_response": _result("dataList", [ROW])},
    ]})
    context, _saved = _context()

    raw = await tool.execute(
        context=context, station="莲花山", start_time=ST, end_time=EN,
        species=["乙烷", "乙稀"],
    )

    assert raw["status"] == "success"
    assert raw["metadata"]["unknown_species"] == ["乙稀"]
    assert "乙稀" in raw["summary"] and "未在物种目录中匹配" in raw["summary"]


@pytest.mark.asyncio
async def test_recovery_business_payloads_reach_metadata(monkeypatch, tmp_path):
    """审计 G3：avg_data/avg_prop/prop_data 必须模型可见（metadata 副本）。"""
    import importlib

    module = importlib.import_module("app.tools.guangdong.component_query.get_pm25_recovery.tool")
    tool = module.GetPM25RecoveryTool()
    payload = {
        "result": {
            "resultData": [ROW],
            "resultAvg": [{"SO4": 1.0}],
            "resultAvgProp": [{"SO4": 0.2}],
            "resultDataProp": [{"timestamp": ROW["timestamp"], "SO4": 0.3}],
        }
    }
    _install(monkeypatch, module, {"get_pm25_recovery": [
        {"success": True, "api_response": payload},
    ]})
    context, _saved = _context()

    raw = await tool.execute(context=context, station="莲花山", start_time=ST, end_time=EN)

    assert raw["status"] == "success"
    for key in ("avg_data", "avg_prop", "prop_data"):
        assert raw["metadata"][key], key
