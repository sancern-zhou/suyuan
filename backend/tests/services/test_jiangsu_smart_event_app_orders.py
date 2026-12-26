from datetime import datetime, timedelta

import pytest

from app.services import jiangsu_smart_event_app_orders as orders
from app.services.jiangsu_smart_event_marks import (
    DEFINITIONS, SILENT, maintenance_index, silent_marks,
)
from app.fetchers.jiangsu_smart_event_evidence import JiangsuSmartEventEvidenceFetcher
from app.services.jiangsu_smart_event_digest import _source_lines


@pytest.mark.parametrize("code", list(DEFINITIONS) + ["X", "Lsp", "M,PCB"])
def test_mark_policy(code):
    now = datetime(2026, 12, 24, 10, 12).astimezone()
    data = {"station_5minute": {"success": True, "data": [
        {"timePoint": "2026-12-24T10:15", "stationCode": "A", "sO2_Mark": code},
        {"timePoint": "2026-12-24T10:15", "stationCode": "B", "cO_Mark": "M"}]}}
    index = maintenance_index({"sources": {"monitoring": {"data": data}}}, "A")
    assert bool(silent_marks(index, now, ["SO2"])) == (code in SILENT or code == "M,PCB")
    assert not silent_marks(index, now, ["CO"])
    assert not silent_marks(index, now - timedelta(minutes=5), ["SO2"])


@pytest.mark.asyncio
async def test_five_minute_only_marks_reach_digest(tmp_path):
    class Tool:
        async def fetch_raw_records(self, data_kind, **kwargs):
            row = {"timePoint": "2026-12-24 10:15:00", "sO2": "12(M)", "o3_Mark": "R,r,Lsp"}
            return ([row] if data_kind == "station_5minute" else []), {}

    fetcher = JiangsuSmartEventEvidenceFetcher(station_data_tool=Tool())
    result = await fetcher._monitoring("A", {"day": {"start": "a", "end": "b"}})
    from app.services.jiangsu_smart_event_store import write_package_dir
    path = write_package_dir(tmp_path, {"event_id": "E", "sources": {"monitoring": result}}, with_digest=True)
    assert "M=设备维护" in (path.parent / "digest-00-index.txt").read_text(encoding="utf8")
    text = "\n".join(_source_lines("monitoring", result, {}))
    for label in ("M=设备维护", "R=数据突变", "r=数据不变", "Lsp=数据超下限", "12-24 10:15", "so2=M"):
        assert label in text


@pytest.mark.asyncio
async def test_cross_day_feedback_and_no_writeback(monkeypatch):
    now = datetime.now().astimezone()
    row = {"workingOrderCode": "F1", "stationCodeStr": "A", "orderType": "Fault",
           "createTime": "2026-12-23T22:55:00"}
    assert not orders.order_link(row, "2026-12-24")
    link = orders.order_link(row, "2026-12-23")
    event = {"event_id": "evt", "app_fault_orders": {"F1": link}, "archived": True}

    class Service:
        async def aload_store(self, **kwargs):
            return {"events": [event]}

        async def asave_store(self, store):
            pass

    async def detail(code):
        assert code == "F1"
        submitted = {"isSubmit": True, "submitRemark": "更换采样泵", "faultProcessType": 1,
                     "processUserName": "李四", "processTimeStr": "2026-12-24 09:00:00",
                     "faultDto": {"isRemote": 0}}
        return {"wo": {"orderStatus": "Finish", "createUserName": "张三"}, "workFlowInfo": {"stepList": [
            {"formCode": "FaultProcess", "orderDetailDto": {"isSubmit": False, "submitRemark": "草稿"}},
            {"formCode": "Approve", "orderDetailDto": {"isSubmit": True, "submitRemark": "审核"}},
            {"formCode": "FaultProcess", "orderDetailDto": submitted},
        ]}}

    monkeypatch.setattr(orders, "read_detail", detail)
    assert (await orders.refresh(Service(), now))["checked"] == 1
    assert [f["remark"] for f in link["forms"]] == ["更换采样泵"]
    form = link["forms"][0]
    assert form["process_type_label"] == "现场维修" and form["operator"] == "李四" and form["remote"] == 0
    assert link["creator"] == "张三"
    assert event["archived"] and "ai_data_impact" not in event
    assert (await orders.refresh(Service(), now))["checked"] == 0


def test_station_day_is_only_posterior_and_not_ground_truth():
    from app.services.jiangsu_review_evaluation_history import station_day_signals
    link = {"match": "station_day", "createTime": "2026-12-24 10:10:00",
            "forms": [{"remark": "private", "operator": "private"}]}
    event = {"event_id": "E", "app_fault_orders": {"F12": link}}
    row = {"event_id": "E", "completed_at": "2026-12-24 10:09:59"}
    review = {"version": 1, "subject_id": "E"}
    signal, = station_day_signals(event, row, review)
    assert signal["strength"] == "station_day" and signal["form_count"] == 1
    assert "private" not in str(signal) and "F12" not in str(signal)
    assert not station_day_signals(event, dict(row, completed_at=link["createTime"]), review)
    link["orderStatus"] = "Invalid"
    assert not station_day_signals(event, row, review)
