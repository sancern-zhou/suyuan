"""P0-01：工作台补查只写会话资源，正式审核证据前后不变。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.tools.jiangsu import fault_diagnosis
from app.tools.jiangsu.fault_diagnosis import JiangsuReviewEvidenceTool


@pytest.fixture()
def isolated_registry(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    return tmp_path


def _order_info(code: str) -> dict:
    return {
        "workingOrderCode": code,
        "orderTitle": "PM10 数据异常",
        "uniqueCode": "unique-1",
        "stationCodeStr": "3077A",
        "createTime": "2026-09-14 10:00:00",
        "deviceInfo": "PM10",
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


def _context(session_id: str = "workbench-session") -> SimpleNamespace:
    return SimpleNamespace(
        session_id=session_id,
        iteration=1,
        runtime_mode="jiangsu_work_order_review_chat",
        runtime_metadata={
            "run_id": "run-1",
            "authenticated_user_id": "alice",
            "work_item": {
                "workbench_id": "jiangsu-fault-work-order-review",
                "kind": "fault_work_order",
                "subject_id": "FA260914000000000000001",
            },
        },
    )


@pytest.fixture()
def mocked_upstream(monkeypatch, tmp_path):
    """把采集链路替换为受控上游；正式存储保持真实实现以便前后对比。"""

    async def resolve_order(self, code):
        return _order_info(code)

    async def station_rows(*args, **kwargs):
        return [_station()]

    async def fetch_raw_records(self, **kwargs):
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

    session_dir = (tmp_path / "sessions" / "agent_session_workbench-session" / "workbench_evidence")
    session_dir.mkdir(parents=True)

    async def workbench_context(context):
        return True, session_dir

    monkeypatch.setattr(fault_diagnosis, "_workbench_context", lambda context: (True, session_dir))
    return session_dir


def _official_snapshot(registry) -> dict:
    root = registry / "jiangsu_work_order_reviews"
    if not root.exists():
        return {}
    snapshot = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            snapshot[path.relative_to(root).as_posix()] = path.read_bytes()
    return snapshot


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
    from app.services import jiangsu_work_order_review as orders

    code = "FA260914000000000000001"
    _seed_official(isolated_registry, code)
    before = _official_snapshot(isolated_registry)
    before_entry = json.loads(json.dumps(orders.get_order_entry(code), ensure_ascii=False, default=str))
    calls = []
    original = orders.save_evidence

    def spy(package):
        calls.append(package)
        return original(package)

    from app.services import jiangsu_work_order_review as orders_module

    orders_module.save_evidence = spy
    try:
        result = await JiangsuReviewEvidenceTool().execute(
            context=_context(), working_order_code=code, modules=["alarms", "qc"],
        )
    finally:
        orders_module.save_evidence = original

    assert result["success"] is True
    assert calls == []
    assert _official_snapshot(isolated_registry) == before
    assert json.loads(json.dumps(orders.get_order_entry(code), ensure_ascii=False, default=str)) == before_entry
    # 官方包状态、版本与索引路径都没被补查改写。
    assert "会话补查" in result["summary"]
    entry = result["data"]["package"]
    assert entry["persist_mode"] == "workbench_session"
    from app.utils.path_config import resolve_agent_path

    index_path = resolve_agent_path(entry["index_path"])
    assert mocked_upstream in index_path.parents
    # 会话证据登记工单、来源版本、采集时刻、口径、时间窗与覆盖。
    assert result["metadata"]["evidence_package"]["persist_mode"] == "workbench_session"
    session_index = next(mocked_upstream.rglob("index.json"))
    package = json.loads(session_index.read_text(encoding="utf-8"))
    assert package["working_order_code"] == code
    assert package["collection"]["mode"] == "workbench_session"
    assert package["collection"]["data_type"] == 0
    assert package["collection"]["caliber"] == "raw_hour"
    assert package["collection"]["coverage"]["hour_points"] == 2
    assert package["official_reference"]["status"] == "待审核"
    station_source = json.loads(
        (session_index.parent / "sources" / "station_hour.json").read_text(encoding="utf-8")
    )
    assert station_source["data"]["data_type"] == 0
    assert station_source["data"]["caliber"] == "raw_hour"
    # 部分失败在证据索引中如实保留。
    assert package["sources"]["qc"]["status"] == "failed"


@pytest.mark.asyncio
async def test_workbench_collect_for_unknown_order_creates_only_session_evidence(
    isolated_registry, mocked_upstream,
):
    from app.services import jiangsu_work_order_review as orders

    code = "FA260914000000000000099"
    result = await JiangsuReviewEvidenceTool().execute(
        context=_context(), working_order_code=code, modules=["alarms"],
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
    code = "FA260914000000000000001"
    _seed_official(isolated_registry, code)
    before = _official_snapshot(isolated_registry)

    results = await asyncio.gather(
        JiangsuReviewEvidenceTool().execute(context=_context("s-one"), working_order_code=code),
        JiangsuReviewEvidenceTool().execute(context=_context("s-two"), working_order_code=code),
    )

    assert all(item["success"] for item in results)
    assert _official_snapshot(isolated_registry) == before


@pytest.mark.asyncio
async def test_explicit_station_must_match_work_order(isolated_registry, monkeypatch, tmp_path):
    async def resolve_order(self, code):
        return _order_info(code)

    async def station_rows(*args, **kwargs):
        return [{**_station(), "station_code": "9999A", "unique_code": "other"}]

    monkeypatch.setattr(JiangsuReviewEvidenceTool, "_resolve_review_order", resolve_order)
    monkeypatch.setattr(fault_diagnosis, "_resolve_station_rows", station_rows)
    session_dir = tmp_path / "sessions" / "agent_session_workbench-session" / "workbench_evidence"
    session_dir.mkdir(parents=True)
    monkeypatch.setattr(
        fault_diagnosis, "_workbench_context", lambda context: (True, session_dir)
    )

    result = await JiangsuReviewEvidenceTool().execute(
        context=_context(), working_order_code="FA260914000000000000001",
        station_names=["别的站"], start_time="2026-09-14 00:00:00",
        end_time="2026-09-15 00:00:00", pollutant="PM10",
    )

    assert result["success"] is False
    assert "与工单" in result["summary"]
    assert not list(session_dir.rglob("index.json"))


def test_workbench_context_requires_declared_mode_and_user_session(isolated_registry, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")
    on, folder = fault_diagnosis._workbench_context(_context())
    assert on is True
    assert folder is not None
    assert "agent_session_workbench-session" in folder.as_posix()
    # 不同用户/会话得到不同目录，不能互相读取补查结果。
    _, other = fault_diagnosis._workbench_context(_context("another-user-session"))
    assert other is not None and other != folder
    assert "agent_session_another-user-session" in other.as_posix()

    off, _ = fault_diagnosis._workbench_context(
        SimpleNamespace(session_id="s", runtime_mode="ops", runtime_metadata={})
    )
    assert off is False

    scheduled, _ = fault_diagnosis._workbench_context(SimpleNamespace(
        session_id="s", runtime_mode="jiangsu_work_order_review_chat",
        runtime_metadata={"scheduled_task": {"task_id": "t"}},
    ))
    assert scheduled is False

    no_session, _ = fault_diagnosis._workbench_context(SimpleNamespace(
        session_id="", runtime_mode="jiangsu_work_order_review_chat", runtime_metadata={},
    ))
    assert no_session is False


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
