import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.fetchers.jiangsu_smart_event_evidence import JiangsuSmartEventEvidenceFetcher
from app.services.jiangsu_fault_reason_graph import graph_from_dict
from app.services.jiangsu_fault_reason_graph.flow_pilot import (
    PILOT, RELEASE_DIGEST, alarm_hour, compact_points, evidence_fields, flow_window,
)
from app.services.jiangsu_fault_reason_graph.shadow import (
    GRAPH_DIRNAME, MAPPING_FILE, ShadowAssetError, load_asset, shadow_guidance, summarize,
)

ROOT = Path(__file__).resolve().parents[3] / GRAPH_DIRNAME
RULE = "仪器状态超上下限报警"
END = datetime(2026, 1, 2)
EVENT = {"event_id": "alarm:e1", "event_start_time": END.isoformat(), "clue_tags": [{
    "tag_name": RULE, "tag_id": "alarm:1", "tag_category": "报警", "tag_source": "子站报警",
    "tag_start_time": END.isoformat(), "tag_object": "PM10-TE-SHARP5030i-采样流量的值为0.000l/min，低于限定值【16.199】",
}], "evidence": {"alarms": [{"id": "1", "callType": "Instrument", "ddRuleType": RULE}]}}


def point(i, value=0, **kw):
    return dict({"pollutantCode": "pM10", "brand": "TE", "series": "SHARP5030i",
                 "timePoint": (END - timedelta(minutes=i * 5)).isoformat(),
                 "statusName": "采样流量", "targetUnit": "LPM", "moniterValue": value, "mark": "N"}, **kw)


def test_points():
    assert alarm_hour(EVENT) == END
    assert not alarm_hour(dict(EVENT, clue_tags=EVENT["clue_tags"] * 2))
    rows = [point(i) for i in (0, 11, 12, -1)] + [point(1), point(1, 2), point(1),
            point(2, True), point(3, "nan"), point(4, timePoint="bad")]
    assert compact_points(rows, END)["采样流量"] == [[0, "N"]] + [None] * 10 + [[0, "N"]]
    bad = [point(1, brand="other"), point(2, stationCode="other"), point(3, targetUnit="ml/min"),
           point(4, pollutantCode="PM2.5")]
    assert not flow_window(bad, END, "demo")["points"]
    assert flow_window([point(0, deviceId="a"), point(1, deviceId="b")], END, "demo")["conflict"]


@pytest.mark.asyncio
async def test_pilot_fetch_and_delivery(tmp_path):
    calls = []

    class Adapter:
        async def instrument_alarm_logs(self, **kwargs):
            return {"success": True, "data": []}

        async def instrument_status(self, **kwargs):
            calls.append(kwargs)
            rows = [point(0), point(1, 16.7), point(0, statusName="斑点累积质量", targetUnit="ug/m3"),
                    point(1, 80, statusName="斑点累积质量", targetUnit="ug/m3")]
            return {"success": True, "record_count": len(rows), "data": {"five_minute": rows}}

    fetcher = JiangsuSmartEventEvidenceFetcher(legacy_adapter=Adapter())
    source = await fetcher._instrument_status(EVENT, "demo", fetcher._windows(EVENT), pilot=True)
    assert calls[0]["start_time"] == "2026-01-01 23:00:00"
    package = {"sources": {"instrument_status": source}}
    with pytest.raises(ShadowAssetError):
        load_asset(PILOT, allow_unreleased=False)
    folder = tmp_path / GRAPH_DIRNAME
    folder.mkdir(parents=True)
    (folder / MAPPING_FILE).write_bytes((ROOT / MAPPING_FILE).read_bytes())
    d = json.loads((ROOT / PILOT).read_text(encoding="utf8"))
    for edge in d["edges"]:
        edge["status"] = "published"
    d["version"].update(release_status="published", review_ref="fixture", published_at=END.isoformat(),
                        content_digest=RELEASE_DIGEST)
    assert graph_from_dict(d).content_digest() == RELEASE_DIGEST
    (folder / PILOT).write_text(json.dumps(d), encoding="utf8")
    asset = load_asset(PILOT, allow_unreleased=False, project_root=tmp_path)
    record = shadow_guidance(EVENT, package, card={}, asset=asset)
    audit = record["flow_evidence"]
    assert audit["status"] == "partial"
    assert "复位" in record["pilot_text"] and "压差" not in record["pilot_text"]
    assert "16.7N,0.0N" in evidence_fields(EVENT, package, audit)["采样流量(L/min)"]
    from app.scheduled_tasks.executor.task_executor import ScheduledTaskExecutor
    from app.scheduled_tasks.models import TaskEvent
    from app.services.jiangsu_smart_event import JiangsuSmartEventService
    from app.services.jiangsu_fault_reason_graph.shadow import ENABLED_KEY, ASSET_KEY, DIRECT_INJECT_KEY

    config = {ENABLED_KEY: True, ASSET_KEY: PILOT, DIRECT_INJECT_KEY: True}
    service = SimpleNamespace(load_config=lambda: config, _graph_config_conflict=lambda: None)
    deliver = JiangsuSmartEventService._stage_c_guidance_payload
    text, detail = await deliver(service, {}, record)
    assert text == record["pilot_text"] and detail is None
    fields = evidence_fields(EVENT, package, audit)
    task = SimpleNamespace(tool_names=[], result_requirements=[], broadcast_enabled=False)
    event = TaskEvent(event_id="demo", event_type="demo", payload={
        **fields, "trusted_entries": list(fields), "trusted_guidance": text, "large": "/" * 50000,
    })
    prompt = ScheduledTaskExecutor._build_task_prompt("test", task, event)
    assert prompt.count(text) == 1 and "16.7N,0.0N" in prompt and "80.0N,0.0N" in prompt
    config[DIRECT_INJECT_KEY] = False
    assert await deliver(service, {}, record) == (None, None)
    source["data"]["flow_window"]["points"]["采样流量"][-1] = [1.0, "N"]
    assert not evidence_fields(EVENT, package, audit)
    empty = shadow_guidance(EVENT, {}, card={}, asset=asset)
    assert empty["pilot_text"] is None
    assert not evidence_fields(EVENT, {}, audit)
    assert summarize([record, empty])["flow_evidence"] == {"partial": 1, "unavailable": 1}
