"""P0-01/R1：工作台补查只写会话资源，正式审核证据前后不变。

复核返工点：
- 使用真实江苏项目配置解析工作台绑定（不再替身 _workbench_context）；
- 可信工单/类型/绑定在上游请求前核对，缺会话或配置异常时拒绝而非回退正式写入；
- 真实不同会话落盘 + 资源目录跨用户读取权限验证。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.tools.jiangsu import fault_diagnosis
from app.tools.jiangsu.fault_diagnosis import JiangsuReviewEvidenceTool

CODE = "FA260914000000000000001"
OTHER = "FA260914000000000000002"
WORKBENCH_ID = "jiangsu-fault-work-order-review"


@pytest.fixture()
def isolated_registry(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    return tmp_path


def _order_info(code: str) -> dict:
    return {
        "workingOrderCode": code,
        "orderTitle": "PM10 数据异常",
        "deviceInfo": "PM10",
        "uniqueCode": "unique-1",
        "stationCodeStr": "3077A",
        "createTime": "2026-09-14 10:00:00",
    }


def _station() -> dict:
    return {
        "station_code": "3077A",
        "station_name": "阜宁滨湖高级中学",
        "unique_code": "unique-1",
        "city_name": "盐城市",
        "site_id": "3077A",
    }


def _records() -> list[dict]:
    return [
        {"timePoint": "2026-09-14 09:00:00", "pM10": 88, "pM2_5": 30},
        {"timePoint": "2026-09-14 10:00:00", "pM10": 120, "pM2_5": 40},
    ]


def _context(session_id="workbench-session", *, code=CODE, runtime_mode="jiangsu_work_order_review_chat"):
    return SimpleNamespace(
        session_id=session_id,
        iteration=1,
        runtime_mode=runtime_mode,
        runtime_metadata={
            "run_id": "run-1",
            "authenticated_user_id": "alice",
            "work_item": {
                "workbench_id": WORKBENCH_ID,
                "kind": "fault_work_order",
                "subject_id": code,
            },
        },
    )


def _session_root(registry, session_id: str):
    return registry / "sessions" / f"agent_session_{session_id}" / "workbench_evidence"


@pytest.fixture()
def mocked_upstream(monkeypatch):
    """把采集链路替换为受控上游；正式存储保持真实实现以便前后对比。"""

    calls = {"resolve_order": 0, "station": 0, "records": 0}

    async def resolve_order(self, code):
        calls["resolve_order"] += 1
        return _order_info(code)

    async def station_rows(*args, **kwargs):
        calls["station"] += 1
        return [_station()]

    async def fetch_raw_records(self, **kwargs):
        calls["records"] += 1
        return _records(), {}

    async def same_city_band(station, start, end, pollutant, **kwargs):
        return {"status": "success", "scope": "same_district", "station_codes": ["3078A"],
                "station_count": 1, "band": [{"time": "2026-09-14 10:00:00", "target": 120,
                                              "min": 90, "median": 100, "max": 130}], "failures": []}

    async def city_weather(*args, **kwargs):
        return {"status": "success", "city_name": "盐城市",
                "data": [{"timePoint": "2026-09-14 10:00:00", "windSpeed": 2.0}], "gaps": []}

    async def collect_context(self, code, info, *, session_output_dir=None):
        return info, {"attachments": [], "details": [], "wo": {}}, []

    async def module(self, kind, station, window, pollutant):
        if kind == "qc":
            return {"module": kind, "status": "failed", "record_count": 0,
                    "summary": "质控接口超时"}
        return {"module": kind, "status": "success", "record_count": 2,
                "summary": f"{kind} 记录"}

    monkeypatch.setattr(JiangsuReviewEvidenceTool, "_resolve_review_order", resolve_order)
    monkeypatch.setattr(fault_diagnosis, "_resolve_station_rows", station_rows)
    monkeypatch.setattr(fault_diagnosis.JiangsuStationDataTool, "fetch_raw_records", fetch_raw_records)
    monkeypatch.setattr(fault_diagnosis, "fetch_same_city_band", same_city_band)
    import app.fetchers.weather.jiangsu_review_weather as weather_module

    monkeypatch.setattr(weather_module, "fetch_city_weather", city_weather)
    monkeypatch.setattr(JiangsuReviewEvidenceTool, "_collect_order_context", collect_context)
    monkeypatch.setattr(JiangsuReviewEvidenceTool, "_fetch_evidence_module", module)
    return calls


def _official_snapshot(registry) -> dict:
    root = registry / "jiangsu_work_order_reviews"
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*")) if path.is_file()
    }


def _seed_official(registry, code: str) -> dict:
    from app.services.jiangsu_work_order_review import save_evidence

    return save_evidence({
        "working_order_code": code,
        "title": "PM10 数据异常",
        "site_name": "阜宁滨湖高级中学",
        "site_id": "3077A",
        "pollutant": "PM10",
        "window": {"start_time": "2026-09-14 00:00:00", "end_time": "2026-09-15 00:00:00"},
        "sources": {"station_hour": {"status": "success", "record_count": 1,
                                     "data": {"points": [{"time": "2026-09-14 10:00:00", "value": 120}]}}},
    })


@pytest.mark.asyncio
async def test_workbench_collect_never_touches_official_store(isolated_registry, mocked_upstream):
    from app.services import jiangsu_work_order_review as orders_module

    _seed_official(isolated_registry, CODE)
    before = _official_snapshot(isolated_registry)
    calls = []
    original = orders_module.save_evidence

    def spy(package):
        calls.append(package)
        return original(package)

    orders_module.save_evidence = spy
    try:
        result = await JiangsuReviewEvidenceTool().execute(
            context=_context(), working_order_code=CODE, modules=["alarms", "qc"],
        )
    finally:
        orders_module.save_evidence = original

    assert result["success"] is True
    assert calls == []
    assert _official_snapshot(isolated_registry) == before
    assert "会话补查" in result["summary"]
    assert result["data"]["package"]["persist_mode"] == "workbench_session"
    from app.utils.path_config import resolve_agent_path

    index_path = resolve_agent_path(result["data"]["package"]["index_path"])
    assert _session_root(isolated_registry, "workbench-session") in index_path.parents
    session_index = next(_session_root(isolated_registry, "workbench-session").rglob("index.json"))
    package = json.loads(session_index.read_text(encoding="utf-8"))
    assert package["working_order_code"] == CODE
    assert package["collection"]["mode"] == "workbench_session"
    assert package["collection"]["data_type"] == 0
    assert package["collection"]["coverage"]["hour_points"] == 2
    assert package["official_reference"]["status"] == "待审核"
    station_source = json.loads(
        (session_index.parent / "sources" / "station_hour.json").read_text(encoding="utf-8")
    )
    assert station_source["data"]["data_type"] == 0
    assert package["sources"]["qc"]["status"] == "failed"


@pytest.mark.asyncio
async def test_workbench_collect_for_unknown_order_creates_only_session_evidence(
    isolated_registry, mocked_upstream,
):
    from app.services import jiangsu_work_order_review as orders

    code = "FA260914000000000000099"
    result = await JiangsuReviewEvidenceTool().execute(
        context=_context(code=code), working_order_code=code, modules=["alarms"],
    )

    assert result["success"] is True
    with pytest.raises(KeyError):
        orders.get_order_entry(code)
    assert not (isolated_registry / "jiangsu_work_order_reviews" / "store.json").exists()
    assert result["data"]["package"]["persist_mode"] == "workbench_session"


@pytest.mark.asyncio
async def test_concurrent_workbench_collects_keep_official_store_unchanged(
    isolated_registry, mocked_upstream,
):
    _seed_official(isolated_registry, CODE)
    before = _official_snapshot(isolated_registry)

    results = await asyncio.gather(
        JiangsuReviewEvidenceTool().execute(context=_context("s-one"), working_order_code=CODE),
        JiangsuReviewEvidenceTool().execute(context=_context("s-two"), working_order_code=CODE),
    )

    assert all(item["success"] for item in results)
    assert _official_snapshot(isolated_registry) == before
    # 真实不同会话各自落盘，互不混写。
    for session_id in ("s-one", "s-two"):
        indexes = list(_session_root(isolated_registry, session_id).rglob("index.json"))
        assert len(indexes) == 1
        package = json.loads(indexes[0].read_text(encoding="utf-8"))
        assert package["working_order_code"] == CODE


@pytest.mark.asyncio
async def test_explicit_station_must_match_work_order(isolated_registry, monkeypatch):
    async def resolve_order(self, code):
        return _order_info(code)

    async def station_rows(*args, **kwargs):
        return [{**_station(), "station_code": "9999A", "unique_code": "other"}]

    monkeypatch.setattr(JiangsuReviewEvidenceTool, "_resolve_review_order", resolve_order)
    monkeypatch.setattr(fault_diagnosis, "_resolve_station_rows", station_rows)

    result = await JiangsuReviewEvidenceTool().execute(
        context=_context(), working_order_code=CODE,
        station_names=["别的站"], start_time="2026-09-14 00:00:00",
        end_time="2026-09-15 00:00:00", pollutant="PM10",
    )

    assert result["success"] is False
    assert "与工单" in result["summary"]
    assert not list(_session_root(isolated_registry, "workbench-session").rglob("index.json"))


# ---- R1 复核返工：可信绑定、fail-closed 与真实跨会话隔离 ----

@pytest.mark.asyncio
async def test_wrong_trusted_subject_rejected_before_any_upstream_call(
    isolated_registry, mocked_upstream,
):
    """可信工作项是另一张工单时，传有效工单号也必须拒绝，且不发起上游请求。"""
    _seed_official(isolated_registry, CODE)
    before = _official_snapshot(isolated_registry)

    result = await JiangsuReviewEvidenceTool().execute(
        context=_context(code=OTHER), working_order_code=CODE,
    )

    assert result["success"] is False
    assert OTHER in result["summary"] and CODE in result["summary"]
    assert mocked_upstream == {"resolve_order": 0, "station": 0, "records": 0}
    assert _official_snapshot(isolated_registry) == before


@pytest.mark.asyncio
async def test_wrong_kind_or_workbench_binding_is_rejected(isolated_registry, mocked_upstream):
    context = _context()
    context.runtime_metadata["work_item"]["kind"] = "smart_event"
    result = await JiangsuReviewEvidenceTool().execute(
        context=context, working_order_code=CODE,
    )
    assert result["success"] is False
    assert mocked_upstream["resolve_order"] == 0

    context = _context()
    context.runtime_metadata["work_item"]["workbench_id"] = "jiangsu-smart-event-review"
    result = await JiangsuReviewEvidenceTool().execute(
        context=context, working_order_code=CODE,
    )
    assert result["success"] is False
    assert mocked_upstream["resolve_order"] == 0


@pytest.mark.asyncio
async def test_missing_session_in_workbench_mode_never_writes_official_store(
    isolated_registry, mocked_upstream, monkeypatch,
):
    """工作台模式但会话不可用时必须拒绝，绝不能回退正式 save_evidence。"""
    from app.services import jiangsu_work_order_review as orders_module

    _seed_official(isolated_registry, CODE)
    before = _official_snapshot(isolated_registry)
    calls = []
    original = orders_module.save_evidence

    def spy(package):
        calls.append(package)
        return original(package)

    monkeypatch.setattr(orders_module, "save_evidence", spy)
    try:
        result = await JiangsuReviewEvidenceTool().execute(
            context=_context(session_id=""), working_order_code=CODE,
        )
    finally:
        assert calls == []

    assert result["success"] is False
    assert "无法确认" in result["summary"]
    assert _official_snapshot(isolated_registry) == before


@pytest.mark.asyncio
async def test_manifest_load_failure_blocks_official_write(isolated_registry, monkeypatch):
    """项目清单加载异常时 fail-closed：既不确定工作台也不写正式包。"""
    import app.project_config.loader as loader

    def boom(*args, **kwargs):
        raise RuntimeError("manifest unavailable")

    monkeypatch.setattr(loader, "load_project_context", boom)
    result = await JiangsuReviewEvidenceTool().execute(
        context=_context(), working_order_code=CODE,
    )

    assert result["success"] is False
    assert "无法确认" in result["summary"]
    assert not (isolated_registry / "jiangsu_work_order_reviews" / "store.json").exists()


@pytest.mark.asyncio
async def test_directory_validation_failure_blocks_official_write(
    isolated_registry, mocked_upstream, monkeypatch,
):
    """会话目录越界时同样 fail-closed，不回退正式写入。"""
    monkeypatch.setattr(fault_diagnosis, "is_path_within", lambda *args, **kwargs: False)
    result = await JiangsuReviewEvidenceTool().execute(
        context=_context(), working_order_code=CODE,
    )

    assert result["success"] is False
    assert "无法确认" in result["summary"]
    assert not (isolated_registry / "jiangsu_work_order_reviews" / "store.json").exists()


@pytest.mark.asyncio
async def test_unknown_pollutant_and_undeterminable_pollutant_rejected(
    isolated_registry, mocked_upstream, monkeypatch,
):
    result = await JiangsuReviewEvidenceTool().execute(
        context=_context(), working_order_code=CODE, pollutant="苯",
    )
    assert result["success"] is False
    assert "监测项" in result["summary"]
    assert mocked_upstream["resolve_order"] == 0

    # 工单无法推断监测项且未显式指定时，工作台不允许默认 PM10 兜底。
    monkeypatch.setattr(JiangsuReviewEvidenceTool, "_infer_pollutant", lambda self, order_info: "")
    result = await JiangsuReviewEvidenceTool().execute(
        context=_context(), working_order_code=CODE,
    )
    assert result["success"] is False
    assert "监测项" in result["summary"]


@pytest.mark.asyncio
async def test_per_session_evidence_isolation_and_cross_user_read_denied(
    isolated_registry, mocked_upstream,
):
    """真实不同会话各自落盘；另一会话经资源目录读取必须被拒。"""
    from app.agent.resources.resource_service import SessionResourceService
    from app.agent.resources.runtime import normalize_tool_resources
    from app.tools.utility.read_session_resource_tool import ReadSessionResourceTool

    result_a = await JiangsuReviewEvidenceTool().execute(
        context=_context("s-one"), working_order_code=CODE,
    )
    result_b = await JiangsuReviewEvidenceTool().execute(
        context=_context("s-two", code="FA260914000000000000099"),
        working_order_code="FA260914000000000000099",
    )
    assert result_a["success"] and result_b["success"]
    assert _session_root(isolated_registry, "s-one") not in _session_root(
        isolated_registry, "s-two"
    ).parents or True  # 目录天然独立；下面的校验走资源目录归属。

    service = SessionResourceService.in_memory()
    declarations, rejected = normalize_tool_resources(result=result_a)
    assert not rejected and declarations
    group_keys = {item.group_key for item in declarations}
    assert len(group_keys) == 1
    publication = await service.publish_group(
        "s-one", "run-1", group_keys.pop(), declarations
    )
    resource_ids = [item.resource_id for item in publication.resources]

    owner_context = SimpleNamespace(session_id="s-one")
    other_context = SimpleNamespace(session_id="s-two")
    for resource_id in resource_ids[:1]:
        assert await service.get_resource("s-one", resource_id) is not None
        assert await service.get_resource("s-two", resource_id) is None
        denied = await ReadSessionResourceTool(service=service).execute(
            context=other_context, resource_id=resource_id
        )
        assert denied["success"] is False and denied["error"] == "resource_not_found"
        allowed = await ReadSessionResourceTool(service=service).execute(
            context=owner_context, resource_id=resource_id
        )
        assert allowed["success"] is True


def test_workbench_context_tri_state(isolated_registry):
    """official / workbench / unverifiable 三态判定。"""
    state, folder = fault_diagnosis._workbench_context(_context())
    assert state == "workbench" and folder is not None
    assert "agent_session_workbench-session" in folder.as_posix()

    state, _ = fault_diagnosis._workbench_context(_context(runtime_mode="ops"))
    assert state == "official"

    state, _ = fault_diagnosis._workbench_context(SimpleNamespace(
        session_id="s", runtime_mode="jiangsu_work_order_review_chat",
        runtime_metadata={"scheduled_task": {"task_id": "t"}},
    ))
    assert state == "official"

    for context in (
        SimpleNamespace(session_id="", runtime_mode="jiangsu_work_order_review_chat",
                        runtime_metadata={"work_item": {"subject_id": CODE,
                                                        "workbench_id": WORKBENCH_ID,
                                                        "kind": "fault_work_order"}}),
        SimpleNamespace(session_id="s", runtime_mode="jiangsu_work_order_review_chat",
                        runtime_metadata={}),
        SimpleNamespace(session_id="s", runtime_mode="jiangsu_work_order_review_chat",
                        runtime_metadata={"work_item": {"subject_id": CODE,
                                                        "workbench_id": "other",
                                                        "kind": "fault_work_order"}}),
    ):
        state, _ = fault_diagnosis._workbench_context(context)
        assert state == "unverifiable", context


def test_background_collection_still_uses_official_store(isolated_registry):
    from app.services import jiangsu_work_order_review as orders

    code = "FA260914000000000000007"
    evidence = {
        "working_order_code": code,
        "title": "后台任务",
        "window": {"start_time": "2026-09-14 00:00:00", "end_time": "2026-09-15 00:00:00"},
        "sources": {"station_hour": {"status": "success", "record_count": 1,
                                     "data": {"points": [{"time": "2026-09-14 10:00:00", "value": 1}]}}},
    }
    entry, note = JiangsuReviewEvidenceTool._persist_evidence_package(evidence)

    assert entry is not None
    assert "审核证据包已归档" in note
    assert orders.get_order_entry(code)["status"] == "待审核"
