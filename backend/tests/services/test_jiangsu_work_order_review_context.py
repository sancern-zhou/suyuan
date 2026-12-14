"""P0-02：按版本读取工单审核事实、差异与证据目录。"""

from __future__ import annotations

import json

import pytest

from app.services import jiangsu_work_order_review as orders
from app.services import jiangsu_work_order_review_workbench as workbench
from app.services import task_review
from app.tools.jiangsu.workbench_review_context import JiangsuWorkOrderReviewContextTool

CODE = "FA260914000000000000001"
OTHER = "FA260914000000000000002"


@pytest.fixture(autouse=True)
def isolated_registry(tmp_path, monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "data_registry_dir", str(tmp_path))
    monkeypatch.setenv("TASK_REVIEW_STORAGE", "file")
    return tmp_path


def _context(code=CODE, *, review_id=None):
    from types import SimpleNamespace

    return SimpleNamespace(
        session_id="workbench-session",
        iteration=1,
        runtime_mode="jiangsu_work_order_review_chat",
        runtime_metadata={
            "run_id": "run-1",
            "authenticated_user_id": "alice",
            "work_item": {
                "workbench_id": "jiangsu-fault-work-order-review",
                "kind": "fault_work_order",
                "subject_id": code,
                "review_id": review_id,
            },
        },
    )


def _package(code=CODE):
    return {
        "working_order_code": code,
        "title": "PM10 数据异常",
        "site_name": "阜宁滨湖高级中学",
        "site_id": "3077A",
        "pollutant": "PM10",
        "window": {"start_time": "2026-09-14 00:00:00", "end_time": "2026-09-15 00:00:00"},
        "sources": {
            "work_order": {"status": "success", "record_count": 1,
                           "data": {"order": {"orderTitle": "PM10 数据异常"}}},
            "station_hour": {"status": "success", "record_count": 3,
                             "data": {"points": [{"time": f"2026-09-14 0{i}:00:00", "value": i}
                                                 for i in range(3)]}},
            "qc": {"status": "failed", "record_count": 0, "data": {}},
        },
        "mark_areas": [{"name": "PM10剔除区间", "start": "2026-09-14 01:00:00",
                        "end": "2026-09-14 02:00:00", "pollutant": "PM10"}],
    }


def _record(*, version, decision, comment, history=None, human=None, basis=None):
    resolved_basis = ["SOP-02"] if basis is None else basis
    resolved_sections = (
        [{"title": "事件脉络", "fields": [
            {"key": "sop_id", "label": "SOP", "value": resolved_basis[0]}]}]
        if resolved_basis else []
    )
    return {
        "review_id": workbench.review_id_for(CODE),
        "subject_id": CODE,
        "category": "工单审核",
        "task_id": "jiangsu_fault_work_order_review",
        "execution_id": f"exec-{version}",
        "title": "故障工单审核",
        "summary": comment,
        "decision": decision,
        "comment": comment,
        "status": "pending_review" if not human else human.get("status", "rejected"),
        "version": version,
        "updated_at": f"2026-09-1{version}T10:00:00+08:00",
        "review_basis": resolved_basis,
        "checks": [{"name": "小时有效性", "result": "pass", "basis": "小时序列完整"}],
        "data_impact": [{"pollutant": "PM10", "decision": "partial_exclude",
                         "start": "2026-09-14 01:00:00", "end": "2026-09-14 02:00:00"}],
        "sections": resolved_sections,
        "human_decision": human,
        "history": history or [],
    }


def _seed_two_versions():
    orders.save_evidence(_package())
    v1 = _record(
        version=1, decision="approve", comment="同意通过，数据保留。",
        human={"action": "reject", "scope": "work_order_workbench", "verdict": "fail",
               "comment": "复测已恢复，剔除区间起止需要核对。",
               "actor": {"username": "reviewer"}, "occurred_at": "2026-09-11T11:00:00+08:00",
               "status": "rejected"},
    )
    v2 = _record(
        version=2, decision="reject", comment="按质控记录修正，申报剔除区间不一致。",
        history=[v1],
    )
    task_review.save_review(v2)
    orders.link_review(CODE, {"review_id": v2["review_id"], "decision": "reject"})
    return v1, v2


@pytest.mark.asyncio
async def test_reads_current_and_historical_versions_with_feedback():
    v1, v2 = _seed_two_versions()
    tool = JiangsuWorkOrderReviewContextTool()

    current = await tool.execute(context=_context(review_id=v2["review_id"]))
    assert current["success"] is True
    data = current["data"]
    assert data["current_version"] == 2
    assert data["selected"]["decision"] == "reject"
    assert data["sop"]["sop_id"] == "SOP-02"
    assert data["sop"]["status"] == "matched"
    assert data["evidence"]["sources"][0]["name"]
    assert data["refresh_required"] is False

    history = await tool.execute(
        context=_context(review_id=v2["review_id"]), review_version=1
    )
    assert history["success"] is True
    assert history["data"]["selected_version"] == 1
    assert history["data"]["selected"]["human_decision"]["action"] == "reject"
    assert "剔除区间起止" in history["data"]["selected"]["human_decision"]["comment"]
    assert history["data"]["diff"]["comparable"] is False
    assert "没有更早的历史版本" in " ".join(history["data"]["notes"])


@pytest.mark.asyncio
async def test_version_diff_lists_changed_decision_and_reason():
    v1, v2 = _seed_two_versions()

    result = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context(review_id=v2["review_id"]), review_version=2, include_diff=True
    )

    diff = result["data"]["diff"]
    assert diff["comparable"] is True
    assert diff["previous_version"] == 1
    changed = {item["field"]: item for item in diff["changes"]}
    assert changed["decision"]["from"] == "approve"
    assert changed["decision"]["to"] == "reject"
    assert "申报剔除区间不一致" in changed["comment"]["to"]
    # 人工反馈只出现在上一版，用于解释"上一版为什么退回"。
    assert changed["human_decision"]["from"] == "reject"


@pytest.mark.asyncio
async def test_missing_version_is_not_replaced_by_current():
    v1, v2 = _seed_two_versions()

    result = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context(review_id=v2["review_id"]), review_version=99
    )

    assert result["success"] is True
    assert result["data"]["selected_version"] == 99
    assert result["data"]["selected"] is None
    assert any("没有版本 99" in note for note in result["data"]["notes"])
    assert "未用当前版本替代" in result["summary"]


@pytest.mark.asyncio
async def test_no_review_and_no_package_are_distinct():
    result = await JiangsuWorkOrderReviewContextTool().execute(context=_context())

    data = result["data"]
    assert data["package_available"] is False
    assert data["review_available"] is False
    assert any("尚无正式审核证据包" in note for note in data["notes"])
    assert any("尚无正式审核结果" in note for note in data["notes"])


@pytest.mark.asyncio
async def test_review_exists_without_package_still_readable():
    v1 = _record(version=1, decision="approve", comment="通过")
    task_review.save_review(v1)

    result = await JiangsuWorkOrderReviewContextTool().execute(context=_context())

    assert result["data"]["package_available"] is False
    assert result["data"]["review_available"] is True
    assert result["data"]["selected"]["decision"] == "approve"


@pytest.mark.asyncio
async def test_wrong_object_and_stale_page_version_are_rejected_or_flagged():
    v1, v2 = _seed_two_versions()

    wrong = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context(OTHER), working_order_code=CODE
    )
    assert wrong["success"] is False
    assert "当前工作项" in wrong["summary"]

    stale = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context(review_id="review_stale")
    )
    assert stale["data"]["refresh_required"] is True
    assert any("请刷新工作台" in note for note in stale["data"]["notes"])


@pytest.mark.asyncio
async def test_sop_missing_and_evidence_source_reads():
    orders.save_evidence(_package())
    v1 = _record(version=1, decision="reject", comment="缺 SOP", basis=[])
    v1["sections"] = []
    task_review.save_review(v1)
    orders.link_review(CODE, {"review_id": v1["review_id"], "decision": "reject"})

    result = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context(review_id=v1["review_id"]),
        evidence_source="station_hour", limit=2,
    )

    assert result["data"]["sop"]["status"] == "missing"
    assert "不能猜测适用 SOP" in result["data"]["sop"]["note"]
    detail = result["data"]["evidence_detail"]
    assert detail["source"] == "station_hour"
    assert len(detail["data"]["points"]) == 2
    assert detail["data"]["points_omitted"] == 1

    bad = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context(review_id=v1["review_id"]), evidence_source="missing"
    )
    assert any("不存在" in note for note in bad["data"]["notes"])


# ---- R2：按版本解析证据引用与页面版本核对（复核返工） ----

from app.utils.path_config import resolve_agent_path


def _context_view(view_version=None, review_id=None):
    from types import SimpleNamespace

    context = _context(review_id=review_id)
    if view_version:
        context.runtime_metadata["work_item"]["view"] = {
            "instance": "a" * 32, "revision": 3, "version": view_version,
            "following": True, "nodes": [],
        }
    return context


def _view_string(review_id, version):
    return f"{review_id}:{version}:awaiting_review"


def _seed_two_versions_with_own_evidence():
    """v1/v2 同一审核 ID、两个内容不同的证据包；v1 携带指向自己包的证据引用。"""
    from app.utils.path_config import format_agent_path

    v1_package = _package()
    v1_package["sources"]["station_hour"]["data"]["points"] = [
        {"time": "2026-09-14 01:00:00", "value": 88}]
    orders.save_evidence(v1_package)
    v1_entry = orders.get_order_entry(CODE)
    v1_source_path = resolve_agent_path(v1_entry["source_files"]["station_hour"])

    v2_package = _package()
    v2_package["sources"]["station_hour"]["data"]["points"] = [
        {"time": "2026-09-14 01:00:00", "value": 998877}]
    orders.save_evidence(v2_package)

    v1 = _record(version=1, decision="approve", comment="首版：同意通过。")
    v1["evidence"] = [{"label": "小时证据", "path": format_agent_path(v1_source_path)}]
    v2 = _record(version=2, decision="reject", comment="复核后改判：剔除申报不一致。",
                 history=[v1])
    task_review.save_review(v2)
    orders.link_review(CODE, {"review_id": v2["review_id"], "decision": "reject"})
    return v1, v2


@pytest.mark.asyncio
async def test_historical_version_reads_its_own_evidence_not_latest_package(isolated_registry):
    v1, v2 = _seed_two_versions_with_own_evidence()

    result = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context_view(
            review_id=v2["review_id"],
            view_version=_view_string(v2["review_id"], 1),
        ),
        review_version=1, evidence_source="station_hour",
    )

    data = result["data"]
    assert data["selected_version"] == 1
    detail = data["evidence_detail"]
    assert detail is not None
    assert detail["data"]["points"][0]["value"] == 88
    assert detail["from_version"] == 1
    assert data["evidence_traceable"] is True
    # 页面还停在 v1，而服务端已是 v2：必须要求刷新，禁止旧页继续拟稿。
    assert data["refresh_required"] is True
    assert any("刷新" in note for note in data["notes"])


@pytest.mark.asyncio
async def test_untraceable_historical_evidence_is_reported_not_substituted(isolated_registry):
    orders.save_evidence(_package())
    v1 = _record(version=1, decision="approve", comment="首版")
    v1["evidence"] = [{"label": "小时证据",
                       "path": "backend_data_registry/missing/evidence-v1/sources/station_hour.json"}]
    v2_package = _package()
    v2_package["sources"]["station_hour"]["data"]["points"] = [
        {"time": "2026-09-14 01:00:00", "value": 998877}]
    orders.save_evidence(v2_package)
    v2 = _record(version=2, decision="reject", comment="改判", history=[v1])
    task_review.save_review(v2)
    orders.link_review(CODE, {"review_id": v2["review_id"], "decision": "reject"})

    result = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context(review_id=v2["review_id"]),
        review_version=1, evidence_source="station_hour",
    )

    data = result["data"]
    assert data["evidence_detail"] is None
    assert data["evidence_traceable"] is False
    assert any("不可定位" in note for note in data["notes"])
    assert "998877" not in json.dumps(data.get("evidence_detail"), ensure_ascii=False)


@pytest.mark.asyncio
async def test_current_page_viewing_history_does_not_require_refresh(isolated_registry):
    v1, v2 = _seed_two_versions()
    result = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context_view(
            review_id=v2["review_id"],
            view_version=_view_string(v2["review_id"], 2),
        ),
        review_version=1,
    )
    assert result["data"]["selected_version"] == 1
    assert result["data"]["refresh_required"] is False


@pytest.mark.asyncio
async def test_stale_page_flags_refresh_without_history_request(isolated_registry):
    v1, v2 = _seed_two_versions()
    result = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context_view(
            review_id=v2["review_id"],
            view_version=_view_string(v2["review_id"], 1),
        ),
    )
    assert result["data"]["refresh_required"] is True
    assert result["data"]["page_version"] == 1
    assert result["data"]["current_version"] == 2


@pytest.mark.asyncio
async def test_historical_catalog_marks_current_package_scope(isolated_registry):
    v1, v2 = _seed_two_versions()
    result = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context(review_id=v2["review_id"]), review_version=1,
    )
    scope = result["data"]["evidence"]["version_scope"]
    assert scope == {"selected_version": 1, "is_current": False, "catalog": "current_package"}
    assert any("当前正式包" in note for note in result["data"]["notes"])

    current = await JiangsuWorkOrderReviewContextTool().execute(
        context=_context(review_id=v2["review_id"]),
    )
    assert current["data"]["evidence"]["version_scope"]["is_current"] is True
