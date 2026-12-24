"""江苏站点建议责任人推导与派单预填：众数口径、缓存降级、预填优先级与派单兜底。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.services import jiangsu_station_assignee as assignee_mod


def test_format_suggested_assignee():
    assert assignee_mod.format_suggested_assignee("姜述铖") == "姜述铖（建议）"
    assert assignee_mod.format_suggested_assignee("  姜述铖 ") == "姜述铖（建议）"
    assert assignee_mod.format_suggested_assignee("") is None
    assert assignee_mod.format_suggested_assignee(None) is None
    assert assignee_mod.format_suggested_assignee("   ") is None


def test_pick_handler_prefers_mode_and_breaks_ties_by_recency():
    assert assignee_mod.pick_handler([
        ("吴文涛", 16, "2026-04-28 17:42:26"),
        ("姜述铖", 35, "2026-12-15 09:20:33"),
        ("", 99, "2026-12-31 00:00:00"),
    ]) == "姜述铖"
    assert assignee_mod.pick_handler([
        ("甲", 5, "2026-01-01 00:00:00"),
        ("乙", 5, "2026-12-01 00:00:00"),
    ]) == "乙"
    assert assignee_mod.pick_handler([]) is None
    assert assignee_mod.pick_handler([("   ", 3, "2026-12-01")]) is None


def test_load_suggested_assignees_caches_and_degrades(monkeypatch):
    assignee_mod.clear_cache()
    calls: list[list[str]] = []

    async def fake_query(codes):
        calls.append(list(codes))
        return {"3078A": "姜述铖"}

    monkeypatch.setattr(assignee_mod, "_query_handlers", fake_query)
    first = asyncio.run(assignee_mod.load_suggested_assignees(["3078A", "9999X"]))
    assert first == {"3078A": "姜述铖"}
    # 第二次命中缓存（含无记录的 9999X 的负缓存），不再查库
    second = asyncio.run(assignee_mod.load_suggested_assignees(["3078A", "9999X"]))
    assert second == {"3078A": "姜述铖"}
    assert len(calls) == 1

    # 查询失败：只记 warning、返回已有缓存，不写负缓存
    assignee_mod.clear_cache()
    attempts = {"n": 0}

    async def failing_query(codes):
        attempts["n"] += 1
        raise RuntimeError("OPS_MART_DATABASE_URL 未配置")

    monkeypatch.setattr(assignee_mod, "_query_handlers", failing_query)
    assert asyncio.run(assignee_mod.load_suggested_assignees(["3078A"])) == {}
    assert asyncio.run(assignee_mod.load_suggested_assignees(["3078A"])) == {}
    assert attempts["n"] == 2
    assignee_mod.clear_cache()


def test_suggested_assignee_for_formats_name(monkeypatch):
    assignee_mod.clear_cache()

    async def fake_query(codes):
        return {"3078A": "姜述铖"}

    monkeypatch.setattr(assignee_mod, "_query_handlers", fake_query)
    assert asyncio.run(assignee_mod.suggested_assignee_for("3078A")) == "姜述铖（建议）"
    assert asyncio.run(assignee_mod.suggested_assignee_for("0000X")) is None
    assert asyncio.run(assignee_mod.suggested_assignee_for("")) is None
    assignee_mod.clear_cache()


def test_dispatch_draft_uses_suggested_assignee_and_override_wins():
    from app.services.jiangsu_smart_event_workbench import DEFAULT_ASSIGNEE, dispatch_draft

    event = {"site_name": "宝应环保局", "ai_event_type": "疑似仪器故障",
             "ai_structured_judgment": {"work_order_content": "现场核查采样流量。"}}
    plain = dispatch_draft(event, None)
    assert plain["assignee"] == DEFAULT_ASSIGNEE
    suggested = dispatch_draft(event, None, suggested_assignee="姜述铖（建议）")
    assert suggested["assignee"] == "姜述铖（建议）"
    # 空白建议不影响默认值
    assert dispatch_draft(event, None, suggested_assignee="  ")["assignee"] == DEFAULT_ASSIGNEE
    # 人工/智能体覆盖的指派人员优先于建议
    overridden = dispatch_draft(
        {**event, "dispatch_draft_override": {"assignee": "张运维"}}, None,
        suggested_assignee="姜述铖（建议）",
    )
    assert overridden["assignee"] == "张运维"


def test_project_workbench_event_threads_suggested_assignee():
    from app.services.jiangsu_smart_event_workbench import project_workbench_event

    event = {"event_id": "alarm:1", "site_name": "宝应环保局", "site_id": "3078A",
             "ai_event_type": "疑似仪器故障", "event_status": "待复核", "review_id": "r1"}
    row = project_workbench_event(event, {"review_id": "r1", "status": "pending_review"},
                                  suggested_assignee="姜述铖（建议）")
    assert row["dispatch_draft"]["assignee"] == "姜述铖（建议）"
    plain = project_workbench_event(event, {"review_id": "r1", "status": "pending_review"})
    assert plain["dispatch_draft"]["assignee"] == "运维处置人员"


def _dispatch_route_fixture(monkeypatch, *, suggested="姜述铖（建议）"):
    from app.api import jiangsu_smart_event_routes as routes
    from app.tools.jiangsu import platform_workflow

    calls = {"dispatch_assignee": None, "enqueue_assignee": None, "suggested_for": None}

    class FakeService:
        async def get_event(self, event_id, **query):
            return {"event_id": event_id, "site_id": "3078A", "site_name": "宝应环保局"}

        def dispatch_order(self, event_id, **kwargs):
            calls["dispatch_assignee"] = kwargs.get("assignee")
            return {"event_id": event_id, "site_id": "3078A", "site_name": "宝应环保局",
                    "event_status": "待反馈"}

        def record_platform_dispatch(self, event_id, result, actor=None):
            return {"event_id": event_id, "site_id": "3078A", "site_name": "宝应环保局",
                    "event_status": "待反馈"}

    async def fake_create(**_kwargs):
        return {"status": "disabled"}

    async def fake_enqueue(*, event_id, event, request, platform_result):
        calls["enqueue_assignee"] = request.assignee
        return {"status": "queued", "target_group": "江苏苏力"}

    async def fake_suggested(site_id):
        calls["suggested_for"] = site_id
        return suggested

    monkeypatch.setattr(routes, "JiangsuSmartEventService", FakeService)
    monkeypatch.setattr(platform_workflow, "create_smart_event_dispatch_order", fake_create)
    monkeypatch.setattr(routes, "_enqueue_dispatch_wechat_push", fake_enqueue)
    monkeypatch.setattr(routes, "suggested_assignee_for", fake_suggested)
    return routes, calls



@pytest.mark.parametrize("incoming", [None, "他人", "运维处置人员"])
def test_dispatch_self_only(monkeypatch, incoming):
    from app.tools.jiangsu import platform_workflow as platform
    routes, calls = _dispatch_route_fixture(monkeypatch)
    monkeypatch.setattr(platform, "platform_writeback_enabled", lambda: True)

    async def identity(*args):
        return "test"

    async def create(**kwargs):
        assert kwargs["issued_types"] == ["App"]
        return {"status": "failed"}

    monkeypatch.setattr(routes, "_ops_identity", identity)
    monkeypatch.setattr(platform, "create_smart_event_dispatch_order", create)
    request = routes.SmartEventDispatchOrderRequest(order_type="InstrumentFault",
                                                    assignee=incoming, title="核实")
    result = asyncio.run(routes.dispatch_smart_event_order(
        "alarm:1", request, http=None, user=SimpleNamespace(id="u1", username="tester")))
    assert calls["dispatch_assignee"] == "tester"
    assert calls["enqueue_assignee"] is None
    assert result["claim"]["status"] == "unconfirmed"


@pytest.mark.parametrize("other", [True, False])
def test_claim_requires_platform_receipt_and_owner(monkeypatch, other):
    import httpx
    from app.tools.jiangsu import platform_workflow as platform

    paths = []

    def handler(request):
        assert request.headers["Authorization"] == "Bearer test"
        paths.append(request.url.path)
        if request.url.path.endswith("ReceiveOrderAsync"):
            assert request.url.params["Id"] == "7"
            return httpx.Response(200, json={"result": {"success": True}})
        row = {"workingOrderCode": "W", "orderType": "InstrumentFault", "stationCode": "A",
               "id": 7, "btnReceive": True, "workFlowStatus": "ToAssign"}
        if len(paths) > 1:
            row.update(workFlowStatus="Doing", currentUserId="u2" if other else "u1")
        return httpx.Response(200, json={"result": {"items": [row]}})

    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: real(
        **{**kw, "base_url": "https://example.test/"}, transport=httpx.MockTransport(handler)))
    result = asyncio.run(platform.claim_alarm_order(
        {"status": "linked", "work_order_code": "W", "order_type": "InstrumentFault",
         "station": {"station_code": "A"}}, SimpleNamespace(id="u1", username="tester"), "test"))
    assert len(paths) == 3
    assert result["status"] == ("unconfirmed" if other else "claimed")
