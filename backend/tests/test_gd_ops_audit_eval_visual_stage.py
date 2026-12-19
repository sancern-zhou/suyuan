"""图片识别阶段的评测闭环（全程注入假识别客户端，不发真实请求）：
冻结 → 分布与抽样 → 封存 → 回放 → 预标 → 人工抽检 → 重评 → 候选比较。"""
from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from app.tools.guangdong.ops_audit_evaluation import GuangdongOpsAuditEvaluationTool

CLEANING = "ATTACHMENT_TW_CLEANING_PHOTO_TIME_OUTSIDE_MAINTENANCE"
HALFYEAR = "ATTACHMENT_HY_STATION_PHOTO_DATE_OUTSIDE_MAINTENANCE"
WINDOW = {"PROCESSSTEP": "CheckOrder", "PROCESSSTARTDATETIME": "2026-12-01 09:00:00",
          "PROCESSENDDATETIME": "2026-12-01 12:00:00"}
# 每张照片的水印时间：W1 在维护时段内，其余在外；W5 的照片文件不存在（封存失败）；W6 没有照片。
WATERMARKS = {"W1": "2026-12-01 10:30:00", "W2": "2026-11-30 18:00:00",
              "W3": "2026-12-02 08:00:00", "W4": "2026-12-05 08:00:00"}
# 附件语义复核的裁决：W2 确认、W3 撤销、W4 置信度不足转人工。
VERDICTS = {"W2": {"verdict": "confirmed", "confidence": 0.93, "reason": "水印时间确实在维护时段之外"},
            "W3": {"verdict": "cleared", "confidence": 0.9, "reason": "照片属于另一次维护记录"},
            "W4": {"verdict": "confirmed", "confidence": 0.5, "reason": "水印看不清"}}
# 盲评预标：W2 与人工判定一致，W3 不一致。
PRELABELS = {"W1": "no_issue", "W2": "issue", "W3": "issue", "W4": "issue", "W7": "no_issue"}


def _dataset(tmp_path: Path) -> dict:
    photos = tmp_path / "photos"
    photos.mkdir()

    def order(code: str, maintenance: str) -> dict:
        return {"WORKINGORDERCODE": code, "STATIONID": "1001", "STATIONNAME": "测试站点",
                "DDWORKINGORDERTYPE": "Check", "MAINTENANCETYPE": maintenance, "ORDERSTATUS": "Finish"}

    def photo(code: str, color, *, exists: bool = True) -> str:
        path = photos / f"{code}.jpg"
        if exists:
            buffer = io.BytesIO()
            Image.new("RGB", (8, 8), color).save(buffer, format="JPEG")
            path.write_bytes(buffer.getvalue())
        return str(path)

    def attachment(code: str, typecode: str, path: str) -> dict:
        return {"refid": code, "typecode": typecode, "filename": f"{code}.jpg",
                "filepath": f"/WebFiles/{code}.jpg", "file_url": path}

    return {
        "orders": [order(f"W{index}", "TwoWeek") for index in range(1, 7)]
        + [order("W7", "HalfYear"), order("W8", "Month")],
        "details": [{**WINDOW, "WORKINGORDERCODE": f"W{index}"} for index in range(1, 8)],
        "attachments": [
            *(attachment(f"W{index}", "RF_TW_CLEANCUTTINGHEAD", photo(f"W{index}", (index * 40, 0, 0)))
              for index in range(1, 5)),
            attachment("W5", "RF_TW_CLEANCUTTINGHEAD", photo("W5", (0, 0, 0), exists=False)),
            attachment("W7", "RF_HY_STATIONDEVICEMAINTAIN", photo("W7", (0, 0, 200))),
        ],
        "wo_commonfile": [], "stations": [], "devices": [], "device_history": {},
        "rf_forms": {
            "RF_TW_CleanCuttingHead": [
                {"WORKINGORDERCODE": f"W{index}", "RFTWCLEANCUTTINGHEADID": str(index)} for index in range(1, 7)],
            "RF_HY_STATIONDEVICEMAINTAIN": [{"WORKINGORDERCODE": "W7", "RFHYSTATIONDEVICEMAINTAINID": "7"}],
        },
    }


@pytest.fixture
def visual_audit(tmp_path, monkeypatch):
    from app.agent.evaluation.jobs import EvaluationJobs
    from app.services.ops_audit import config as config_module, vision_store
    from app.services.ops_audit.evaluation_replay import freeze_original_audit
    from app.services.ops_audit.semantic import ocr_adapter, reviewer
    from app.tools.guangdong import ops_audit_eval_visual as visual
    from app.tools.guangdong import ops_audit_evaluation as module

    monkeypatch.setattr(module, "get_data_registry", lambda: tmp_path)
    monkeypatch.setattr(vision_store, "get_data_registry", lambda: tmp_path)
    queue = EvaluationJobs(tmp_path / "evaluations")
    monkeypatch.setattr(module, "get_evaluation_jobs", lambda: queue)
    # 部署配置：只启用两周清洗照片规则；调用目标不钉死（识别由注入客户端应答）。
    deployment_profiles = config_module.load_semantic_review_profiles
    monkeypatch.setattr(config_module, "load_semantic_review_profiles",
                        lambda: {**deployment_profiles(), "flow_visual_enabled_rule_ids": [CLEANING]})
    deployment_config = visual.deployment_visual_config
    monkeypatch.setattr(visual, "deployment_visual_config",
                        lambda: {**deployment_config(), "vision_target": {}})
    calls, judged = [], []

    def client(source, *, prompt, task, mode):
        calls.append({"source": str(source), "prompt": prompt, "task": task})
        code = Path(source).stem
        if task.startswith("prelabel:"):
            text = {"label": PRELABELS[code], "confidence": 0.9, "reason": "照片角落的水印时间"}
        else:
            text = {"watermark_text": WATERMARKS[code], "watermark_confidence": 0.9}
        return {"status": "success", "text": json.dumps(text, ensure_ascii=False), "latency_ms": 4.0,
                "usage": {"input_tokens": 100, "output_tokens": 20}}

    def judge(prompt, text, context=None, **_):
        items = json.loads(text)["items"]
        judged.extend(items)
        return {"results": [{"review_item_id": item["review_item_id"], **VERDICTS[item["working_order_code"]]}
                            for item in items]}

    monkeypatch.setattr(reviewer, "_call_semantic_llm_json", judge)
    context = SimpleNamespace(user_identifier="u-1", session_id="s-1")
    folder = tmp_path / "sessions" / "agent_session_s-1" / "data"
    folder.mkdir(parents=True)
    dataset = _dataset(tmp_path)
    codes = [row["WORKINGORDERCODE"] for row in dataset["orders"]]
    path = freeze_original_audit(
        folder, dataset=dataset, audit={"records": [{"working_order_code": code} for code in codes]},
        final={"items": []}, semantic={}, report_input={},
        source_execution={"session_id": "s-1", "run_id": "audit-run"})
    return SimpleNamespace(module=module, queue=queue, context=context, path=path, visual=visual,
                           ocr=ocr_adapter, client=client, calls=calls, judged=judged,
                           store=module._store(context))


async def _call(context, action, **kwargs):
    result = await GuangdongOpsAuditEvaluationTool().execute(context=context, action=action, **kwargs)
    assert result["success"], result
    return result["data"]


async def _failure(context, action, **kwargs):
    result = await GuangdongOpsAuditEvaluationTool().execute(context=context, action=action, **kwargs)
    assert not result["success"], result
    return result["summary"]


async def _finish(module, queue, job):
    finished = await queue.poll_once(module.PROJECT_ID, {module.JOB_KIND: module.run_audit_evaluation_job})
    assert finished.job_id == job["job_id"]
    return finished


async def _complete(module, queue, context, job):
    finished = await _finish(module, queue, job)
    assert finished.status == "completed", finished
    response = await _call(context, "job", job_id=job["job_id"])
    assert response["progress"] == 100
    return response["result"]


async def _run(module, queue, context, dataset_id, variant, **kwargs):
    job = await _call(context, "run", dataset_id=dataset_id, stage="attachment_visual", variant=variant, **kwargs)
    return (await _complete(module, queue, context, job))["run_id"]


@pytest.mark.asyncio
async def test_visual_stage_closed_loop_with_injected_client(visual_audit):
    env = visual_audit
    module, queue, context = env.module, env.queue, env.context
    frozen = await _call(context, "freeze", audit_path=str(env.path), name="两周清洗照片")
    dataset_id = frozen["dataset_id"]
    assert frozen["visual_case_count"] == 6 and frozen["visual_cases_error"] is None

    # 分布与抽样：只枚举、不调模型；同一数据集与参数的抽样可复现。
    plan = await _call(context, "visual_plan", dataset_id=dataset_id)
    assert (plan["task_count"], plan["candidate_orders"], plan["image_sources"]) == (6, 6, 6)
    assert plan["strata"] == [{"stratum": "RF_HY_STATIONDEVICEMAINTAIN", "orders": 1},
                              {"stratum": "RF_TW_CleanCuttingHead", "orders": 5}]
    first = await _call(context, "sample", dataset_id=dataset_id, sample_size=3, seed=7)
    again = await _call(context, "sample", dataset_id=dataset_id, sample_size=3, seed=7)
    # 同一数据集、同样参数与种子：抽中的工单可复现（数据集版本按创建时间各算一版）。
    assert first["order_codes"] == again["order_codes"] and first["parent_id"] == again["parent_id"] == dataset_id
    assert first["visual_case_count"] == 3
    assert {row["stratum"]: row["selected"] for row in first["strata"]} == {
        "RF_TW_CleanCuttingHead": 2, "RF_HY_STATIONDEVICEMAINTAIN": 1}
    assert len(first["order_codes"]) == 3
    listed = {row["dataset_id"]: row for row in (await _call(context, "datasets", limit=50))["items"]}
    assert listed[first["dataset_id"]]["sampled"] is True
    assert listed[first["dataset_id"]]["visual_case_count"] == 3
    assert listed[dataset_id]["visual_case_count"] == 6 and listed[dataset_id]["sampled"] is False

    # 基准实验使用部署当前配置，不能夹带候选修改。
    rejected = await _failure(context, "run", dataset_id=dataset_id, stage="attachment_visual", variant="baseline",
                              visual_changes=[{"path": ["enabled_rule_ids"], "value": []}])
    assert "不能同时提供 visual_changes" in rejected
    assert env.calls == []

    # 封存：只取图落盘，给出调用量上界。
    sealed = await _finish(module, queue, await _call(context, "seal", dataset_id=dataset_id))
    assert sealed.status == "completed", sealed
    assert (sealed.result["image_count"], sealed.result["failed_count"]) == (5, 1)
    assert sealed.result["estimated_calls"]["unique_requests"] == 4
    assert env.calls == []

    # 基线回放：识别 → 水印判定 → 附件语义复核。W5 的照片没封存，不发识别请求。
    with env.ocr.use_vision_client(env.client):
        baseline = await _run(module, queue, context, dataset_id, "baseline")
    assert len([call for call in env.calls if not call["task"].startswith("prelabel:")]) == 4
    report = await _call(context, "result", run_id=baseline, field="visual_details")
    funnel = report["funnel"]
    assert funnel[CLEANING]["cases"] == 5
    assert {key: funnel[CLEANING][key] for key in (
        "no_hit", "confirmed_by_review", "cleared_by_review", "pending_review", "image_unavailable")} == {
        "no_hit": 1, "confirmed_by_review": 1, "cleared_by_review": 1, "pending_review": 1, "image_unavailable": 1}
    assert funnel[HALFYEAR]["rule_disabled"] == 1 and funnel[HALFYEAR]["cases"] == 1
    assert (report["usage"]["calls"], report["usage"]["success"], report["usage"]["model_calls"]) == (5, 4, 5)
    assert report["usage"]["judge"]["calls"] == 1
    assert report["stability"]["identical_rate"] == 1.0
    assert report["preflight"] == {"status": "skipped", "reason": "injected_client"}
    assert report["gates"]["passed"] == [] and report["gates"]["by_rule"][CLEANING]["human_labeled"] == 0
    rows = {row["order_code"]: row for row in report["items"]}
    assert {code: (rows[code]["prediction"], rows[code]["reason"]) for code in rows} == {
        "W1": ("no_issue", "no_hit"), "W2": ("issue", "confirmed_by_review"),
        "W3": ("no_issue", "cleared_by_review"), "W4": ("unsupported", "pending_review"),
        "W5": ("unsupported", "image_unavailable"), "W7": ("unsupported", "rule_disabled")}
    assert rows["W2"]["detail"]["review"]["judgment"] == "confirmed_issue"
    assert rows["W1"]["detail"]["recognition"]["status"] == "success"
    # 识别输入与证据里的图片身份都是封存的那份内容：哈希等于封存记录里的内容哈希。
    seal_record = env.store.get("visual_seal", sealed.result["seal_id"])
    assert rows["W2"]["detail"]["attachment"]["image_sha256"] == [
        image["sha256"] for source, image in seal_record["images"].items() if Path(source).stem == "W2"]
    assert set(seal_record["failed"]) == {rows["W5"]["detail"]["attachment"]["sources"][0]}
    manifest = (await _call(context, "result", run_id=baseline))["manifest"]
    assert manifest["output_stage"] == "attachment_visual"
    assert manifest["versions"]["visual_config_id"] and manifest["versions"]["model"] is not None
    assert set(manifest["versions"]["model"]) == {
        "vision", "judge", "judge_prompt_sha256", "recognition_prompt_set_sha256", "visual_config_sha256"}
    assert set(manifest["versions"]["model"]["vision"]) == {"provider", "model", "api_mode"}

    # 待标注清单：按输出去向分四类，只带案例 ID；单例证据只有照片、规则问题、表单值与标签。
    worklist = await _call(context, "worklist", dataset_id=dataset_id, limit=50)
    kinds = {item["kind"]: item for item in worklist["items"]}
    assert {kind for kind in kinds if kind.startswith("visual_")} == {
        "visual_hit_pending", "visual_cleared_sample", "visual_miss_sample"}
    assert len(kinds["visual_hit_pending"]["case_ids"]) == 2  # W2（复核确认）与 W4（待核验）
    assert len(kinds["visual_cleared_sample"]["case_ids"]) == 1 and len(kinds["visual_miss_sample"]["case_ids"]) == 1
    assert worklist["visual"]["run_id"] == baseline and worklist["visual"]["progress"]["pending"] == 4
    w2_member = next(member for member in kinds["visual_hit_pending"]["members"] if member["order_code"] == "W2")
    evidence = await _call(context, "case_evidence", dataset_id=dataset_id, case_id=w2_member["case_id"])
    assert set(evidence) == {"case", "order", "rule_question", "form_values", "form_focus", "attachment", "images",
                             "image_missing_count", "label", "visual_run_id", "table_labels", "field_labels"}
    # 显示名只是表单与字段的中文名（标注页给用户看），不含任何识别、命中或预标结论。
    assert evidence["field_labels"] == {"maintenance_windows": "维护时段", "check_step": "检查步骤"}
    # 两周清洗按维护时段判断，不按列比对：没有要比对的列。
    assert evidence["form_focus"] == []
    assert evidence["table_labels"] == {"RF_TW_CleanCuttingHead": "颗粒物切割头清洗记录表（两周）"}
    assert evidence["rule_question"].startswith("两周清洗维护照片的水印打卡时间")
    assert evidence["form_values"]["maintenance_windows"] == ["2026-12-01 09:00:00 ~ 2026-12-01 12:00:00"]
    assert len(evidence["images"]) == 1
    assert evidence["images"][0]["sha256"] == rows["W2"]["detail"]["attachment"]["image_sha256"][0]
    assert evidence["label"]["label"] == "unknown" and evidence["visual_run_id"] == baseline
    assert manifest["execution_details"]["visual_config_applied"] is True
    assert manifest["execution_details"]["sealed_image_count"] == 5

    # 真实调用超过 max_vision_calls：整次实验作废，不产出可评分的部分结果。
    with env.ocr.use_vision_client(env.client):
        over = await _finish(module, queue, await _call(
            context, "run", dataset_id=dataset_id, stage="attachment_visual", variant="baseline", max_vision_calls=2))
    assert over.status == "failed" and "限额" in over.error, over

    # 候选：提高水印置信度门槛后，0.9 的读数不再产生候选。
    with env.ocr.use_vision_client(env.client):
        candidate = await _run(module, queue, context, dataset_id, "candidate", visual_changes=[
            {"path": ["profile", "watermark_confidence_min"], "value": 0.95}])
    report = await _call(context, "result", run_id=candidate, field="visual_details")
    assert {key: report["funnel"][CLEANING][key] for key in ("no_hit", "image_unavailable")} == {
        "no_hit": 4, "image_unavailable": 1}
    assert report["usage"]["judge"]["calls"] == 0
    comparison = (await _call(context, "compare", baseline_run_id=baseline, candidate_run_id=candidate))["comparison"]
    assert comparison["visual_usage"]["baseline"]["model_calls"] == 5
    assert comparison["config"]["candidate_applied"] is True
    assert comparison["config"]["baseline_sha256"] != comparison["config"]["candidate_sha256"]
    assert "shared_report_planned_change_unverified" not in comparison["review_blockers"]
    shared = comparison.get("shared_report")
    if shared is not None:
        planned = shared["experiment"]["planned_changes"][0]
        assert planned["item"] == "visual_config" and planned["applied"] is True
        assert planned["changes"][0]["path"] == ["profile", "watermark_confidence_min"]

    # 盲评预标：只看照片、规则问题与表单值，看不到规则的命中与复核结论。
    calls_before = len(env.calls)
    with env.ocr.use_vision_client(env.client):
        prelabel = await _finish(module, queue, await _call(context, "prelabel", dataset_id=dataset_id))
    assert prelabel.status == "completed", prelabel
    assert (prelabel.result["case_count"], prelabel.result["usage"]["calls"]) == (6, 5)
    prompts = [call["prompt"] for call in env.calls[calls_before:]]
    assert len(prompts) == 5 and all("不要参考、也不要猜测任何自动审核结论" in p for p in prompts)
    assert any("两周清洗维护照片的水印打卡时间" in prompt and "2026-12-01 09:00:00" in prompt for prompt in prompts)
    for prompt in prompts:
        assert "不在维护时段内" not in prompt and "语义复核" not in prompt and "watermark_confidence" not in prompt

    # 人工抽检：先判定、后揭晓。
    cases = (await _call(context, "cases", dataset_id=dataset_id, stage="attachment_visual", limit=50))["items"]
    assert len(cases) == 6
    w2 = next(case for case in cases if case["order_code"] == "W2")
    w3 = next(case for case in cases if case["order_code"] == "W3")
    assert "请先提交" in await _failure(context, "reveal", dataset_id=dataset_id, case_id=w2["id"])
    labeled = dataset_id
    for case, truth in ((w2, "issue"), (w3, "no_issue")):
        labeled = (await _call(context, "label", dataset_id=labeled, case_id=case["id"], label=truth,
                               evidence=[case["order_code"]], note="人工看照片判定", standard_ref="夹具规范",
                               cause="semantic_decision"))["dataset_id"]
    revealed = await _call(context, "reveal", dataset_id=labeled, case_id=w2["id"])
    assert revealed["agree"] is True and revealed["prelabel"]["label"] == "issue"
    assert (await _call(context, "reveal", dataset_id=labeled, case_id=w3["id"]))["agree"] is False

    # 评分＝按人工标签重评已有回放：不注入客户端也能完成，说明一次模型调用都没发。
    calls_before = len(env.calls)
    rescored = (await _complete(module, queue, context, await _call(
        context, "score", dataset_id=labeled, stage="attachment_visual", run_id=baseline)))["run_id"]
    assert len(env.calls) == calls_before
    summary = await _call(context, "result", run_id=rescored)
    assert (summary["metrics_by_scope"]["attachment"]["labeled"], summary["metrics_by_scope"]["attachment"]["tp"]) == (2, 1)
    report = await _call(context, "result", run_id=rescored, field="visual_details")
    assert report["rescored_from"] == baseline
    gate = report["gates"]["by_rule"][CLEANING]
    assert (gate["human_labeled"], gate["precision"], gate["prelabel_agreement"]) == (2, 1.0, 0.5)
    assert gate["checks"]["human_checks"] is False and gate["checks"]["precision"] is None  # 样本不足不等于达标
    assert report["gates"]["passed"] == []
    rescored_candidate = (await _complete(module, queue, context, await _call(
        context, "score", dataset_id=labeled, stage="attachment_visual", run_id=candidate)))["run_id"]
    comparison = (await _call(context, "compare", baseline_run_id=rescored,
                              candidate_run_id=rescored_candidate))["comparison"]
    assert comparison["paired_count"] == 2
    assert (comparison["baseline"]["tp"], comparison["baseline"]["tn"]) == (1, 1)
    assert comparison["candidate"]["fn"] == 1
    assert comparison["changes"]["new_false_negatives"] == [w2["id"]]
    assert "new_false_negatives" in comparison["review_blockers"]


def test_visual_case_identity_only_depends_on_order_rule_and_attachment():
    from app.tools.guangdong.ops_audit_eval_cases import VISUAL_SCOPE, VISUAL_STAGE, make_case
    from app.tools.guangdong.ops_audit_eval_labeling import materialize_case

    case = make_case(VISUAL_STAGE, "W2", VISUAL_SCOPE, rule_id=CLEANING, table="RF_TW_CleanCuttingHead",
                     attachment="M:/photos/W2.jpg")
    assert case["id"] == make_case(VISUAL_STAGE, "W2", VISUAL_SCOPE, rule_id=CLEANING, table="RF_TW_CleanCuttingHead",
                                   attachment="M:/photos/W2.jpg")["id"]
    assert case["id"] != make_case(VISUAL_STAGE, "W2", VISUAL_SCOPE, rule_id=HALFYEAR,
                                   table="RF_TW_CleanCuttingHead", attachment="M:/photos/W2.jpg")["id"]
    # 标注页按标识重建案例：清单里带的附件定位必须能原样对上案例 ID。
    rebuilt = materialize_case({"id": case["id"], "stage": VISUAL_STAGE, "order_code": "W2", "scope": VISUAL_SCOPE,
                                "rule_id": CLEANING, "table": "RF_TW_CleanCuttingHead", "attachment": "M:/photos/W2.jpg"})
    assert rebuilt == case


def _multipoint_dataset(tmp_path: Path) -> dict:
    """一张季检工单：多点校准逐点拍了照（校准仪读数、分析仪测值、标气），没有曲线截图；
    另有一份不是图片的附件，和一张归在别的表单下的照片。"""
    photos = tmp_path / "multipoint"
    photos.mkdir()

    def photo(name: str, color) -> dict:
        buffer = io.BytesIO()
        Image.new("RGB", (8, 8), color).save(buffer, format="JPEG")
        (photos / name).write_bytes(buffer.getvalue())
        return {"refid": "M1", "typecode": "RF_Q_GaseousMultipoint_CO", "filename": name,
                "filepath": f"/WebFiles/{name}", "file_url": str(photos / name)}

    return {
        "orders": [{"WORKINGORDERCODE": "M1", "STATIONID": "1001", "STATIONNAME": "测试站点",
                    "DDWORKINGORDERTYPE": "Check", "MAINTENANCETYPE": "Quarter", "ORDERSTATUS": "Finish"}],
        "details": [], "attachments": [
            photo("CO标气.jpg", (0, 0, 200)),
            photo("CO-40%分析仪测值.jpg", (120, 0, 0)),
            photo("CO-40%校准仪读数.jpg", (200, 0, 0)),
            {"refid": "M1", "typecode": "RF_Q_GaseousMultipoint_CO", "filename": "CO校准记录.pdf",
             "filepath": "/WebFiles/CO校准记录.pdf", "file_url": str(photos / "CO校准记录.pdf")},
            {**photo("周检照片.jpg", (0, 200, 0)), "typecode": "RF_W_GASEOUSCHECK_CO"},
        ],
        "wo_commonfile": [], "stations": [], "devices": [], "device_history": {},
        "rf_forms": {"RF_Q_GASEOUSMULTIPOINT_CO": [{
            "WORKINGORDERCODE": "M1", "RFQGASEOUSCHECKID": "1", "POLLUTANTTYPE": "CO",
            "MCLBZ10": "50", "MCLBZ20": "100", "MCLBZ40": "200", "MCLBZ60": "300", "MCLBZ80": "400"}]},
    }


@pytest.mark.asyncio
async def test_multipoint_without_curve_image_shows_uploaded_photos_on_the_labeling_page(visual_audit, monkeypatch):
    """多点校准没有曲线截图：规则不读图，直接转人工。标注页此前既没有照片，问的又是"曲线与表单
    是否一致"，无从标注。页面要能看到这张表单下实际上传的照片，问题换成能回答的；封存只补存
    已有记录里缺的这些照片，它们也不进盲评预标。"""
    from app.services.ops_audit import config as config_module
    from app.services.ops_audit.evaluation_replay import freeze_original_audit
    from app.tools.guangdong.ops_audit_eval_visual import (
        MULTIPOINT_GRADIENT_RULE as GRADIENT, MULTIPOINT_WATERMARK_RULE as WATERMARK,
    )

    env = visual_audit
    module, queue, context, visual, store = env.module, env.queue, env.context, env.visual, env.store
    path = freeze_original_audit(
        env.path.parent, dataset=_multipoint_dataset(env.path.parent),
        audit={"records": [{"working_order_code": "M1"}]}, final={"items": []}, semantic={}, report_input={},
        source_execution={"session_id": "s-1", "run_id": "audit-run"})
    frozen = await _call(context, "freeze", audit_path=str(path), name="多点校准无曲线截图")
    dataset_id = frozen["dataset_id"]
    assert frozen["visual_case_count"] == 2
    cases = (await _call(context, "cases", dataset_id=dataset_id, stage="attachment_visual", limit=10))["items"]
    gradient = next(case for case in cases if case["rule_id"] == GRADIENT)
    watermark = next(case for case in cases if case["rule_id"] == WATERMARK)
    assert gradient["attachment"] == watermark["attachment"] == "RF_Q_GASEOUSMULTIPOINT_CO:(无曲线图片)"

    # 封存前：规则没有读任何图，页面给的是这张表单下实际上传的三张图片（非图片附件、别的表单的照片不算）。
    evidence = await _call(context, "case_evidence", dataset_id=dataset_id, case_id=gradient["id"])
    assert evidence["image_missing_count"] == 3 and evidence["images"] == []
    assert evidence["attachment"]["label"] == "未上传曲线截图"
    assert "实际上传的照片" in evidence["attachment"]["notice"]
    assert "没有上传曲线截图" in evidence["rule_question"]
    assert "50、100、200、300、400 ppm" in evidence["rule_question"]
    assert evidence["form_values"]["form_concentrations"] == [50.0, 100.0, 200.0, 300.0, 400.0]

    sealed = await _finish(module, queue, await _call(context, "seal", dataset_id=dataset_id))
    assert sealed.status == "completed", sealed
    assert (sealed.result["image_count"], sealed.result["failed_count"]) == (3, 0)
    # 这些照片不是规则的识别输入：调用量上界不受影响。
    assert sealed.result["estimated_calls"]["unique_requests"] == 0
    evidence = await _call(context, "case_evidence", dataset_id=dataset_id, case_id=gradient["id"])
    assert [image["filename"] for image in evidence["images"]] == [
        "CO-40%分析仪测值.jpg", "CO-40%校准仪读数.jpg", "CO标气.jpg"]
    assert evidence["image_missing_count"] == 0

    # 已有封存记录按旧范围取图、没有这些照片：只补存缺的，已有的不重取；补齐后再封存不再取图。
    stored = store.get("dataset", dataset_id)
    codes = sorted({case["order_code"] for case in stored["cases"]})
    visual.save_seal(store, stored["snapshot_id"], codes, {}, {})
    fetched, seal_images = [], visual.seal_images
    monkeypatch.setattr(visual, "seal_images", lambda sources, **kwargs: (
        fetched.append(sorted(sources)), seal_images(sources, **kwargs))[1])
    topped = await _finish(module, queue, await _call(context, "seal", dataset_id=dataset_id))
    assert topped.status == "completed", topped
    assert (topped.result["image_count"], topped.result["sealed_now"]) == (3, True)
    assert [Path(source).name for source in fetched[0]] == ["CO-40%分析仪测值.jpg", "CO-40%校准仪读数.jpg", "CO标气.jpg"]
    again = await _finish(module, queue, await _call(context, "seal", dataset_id=dataset_id))
    assert again.status == "completed" and again.result["sealed_now"] is False
    assert len(fetched) == 1
    assert sorted(image["filename"] for image in store.get("visual_seal", topped.result["seal_id"])["images"].values()) == [
        "CO-40%分析仪测值.jpg", "CO-40%校准仪读数.jpg", "CO标气.jpg"]

    # 补充照片不进盲评预标：规则没有读图，预标也不对着读数照片问"曲线是否一致"（客户端可用，但一次都没被调用）；
    # 两条多点案例各记一条待定，原因写明是没有曲线截图，而不是"照片未封存"。
    with env.ocr.use_vision_client(env.client):
        prelabel = await _finish(module, queue, await _call(context, "prelabel", dataset_id=dataset_id))
    assert prelabel.status == "completed", prelabel
    assert env.calls == []
    revealed = await _call(context, "reveal", dataset_id=(await _call(
        context, "label", dataset_id=dataset_id, case_id=gradient["id"], label="no_issue",
        evidence=["M1"], note="各浓度点读数齐全", standard_ref="夹具规范", cause="none"))["dataset_id"],
        case_id=gradient["id"])
    assert revealed["prelabel"] == {"label": "uncertain", "confidence": None, "reason": "没有曲线截图，规则未读图，未预标"}
    assert revealed["agree"] is None

    # 启用多点曲线规则后回放：没有曲线截图的案例以"转人工"进入图片转人工清单，仍然不调模型。
    deployment = config_module.load_semantic_review_profiles
    monkeypatch.setattr(config_module, "load_semantic_review_profiles",
                        lambda: {**deployment(), "flow_visual_enabled_rule_ids": [GRADIENT]})
    with env.ocr.use_vision_client(env.client):
        baseline = await _run(module, queue, context, dataset_id, "baseline")
    assert env.calls == []
    report = await _call(context, "result", run_id=baseline, field="visual_details")
    rows = {row["case_id"]: row for row in report["items"]}
    assert (rows[gradient["id"]]["prediction"], rows[gradient["id"]]["reason"]) == ("unsupported", "manual_review")
    worklist = await _call(context, "worklist", dataset_id=dataset_id, limit=50)
    manual = next(item for item in worklist["items"] if item["kind"] == "visual_manual_review")
    assert manual["case_ids"] == [gradient["id"]]
    evidence = await _call(context, "case_evidence", dataset_id=dataset_id, case_id=gradient["id"])
    assert len(evidence["images"]) == 3 and evidence["image_missing_count"] == 0


def test_stratified_sample_is_reproducible_and_gives_rare_strata_a_floor():
    from app.tools.guangdong.ops_audit_eval_visual import stratified_sample

    strata = {"A": [f"A{index}" for index in range(80)], "B": [f"B{index}" for index in range(12)],
              "C": ["C1"], "D": ["D1", "D2"]}
    first = stratified_sample(strata, sample_size=20, rare_floor=3, seed=11)
    again = stratified_sample(strata, sample_size=20, rare_floor=3, seed=11)
    assert first == again and len(first["order_codes"]) == 20
    picked = {row["stratum"]: row["selected"] for row in first["strata"]}
    assert picked["C"] == 1 and picked["D"] == 2 and picked["B"] == 4
    assert picked["A"] == 13
    assert set(first["order_codes"]) <= {code for codes in strata.values() for code in codes}
    other = stratified_sample(strata, sample_size=20, rare_floor=3, seed=12)
    assert other["order_codes"] != first["order_codes"]
    assert len(stratified_sample(strata, sample_size=500, seed=1)["order_codes"]) == 95


def test_prelabel_prompt_is_blind_to_rule_outputs():
    from app.tools.guangdong.ops_audit_eval_visual import RULE_QUESTIONS, prelabel_prompt

    prompt = prelabel_prompt("清洗照片.jpg", RULE_QUESTIONS[CLEANING], {"maintenance_windows": ["2026-12-01 09:00 ~ 12:00"]})
    assert "清洗照片.jpg" in prompt and RULE_QUESTIONS[CLEANING] in prompt and "2026-12-01 09:00 ~ 12:00" in prompt
    assert "issue|no_issue|uncertain" in prompt
    for leaked in ("不在维护时段内", "语义复核", "confirmed", "watermark_confidence", "视觉识别"):
        assert leaked not in prompt


def test_prelabel_cases_concurrent_matches_sequential(tmp_path, monkeypatch):
    """并发预标与串行预标结果一致：预算按调用粒度计数，统计按调用收集，
    且注入的评测客户端在线程里可见（不绕过、不回退真实链路）。"""
    import io
    import threading
    from datetime import datetime

    from app.services.ops_audit import vision_store
    from app.tools.guangdong import ops_audit_eval_visual as visual
    from app.tools.guangdong.ops_audit_eval_visual import CallBudget, prelabel_cases

    monkeypatch.setattr(vision_store, "get_data_registry", lambda: tmp_path)
    responses = {"W1": "no_issue", "W2": "issue", "W3": "uncertain"}
    calls = []

    def client(source, *, prompt, task, mode):
        calls.append({"task": task, "prompt": prompt, "thread": threading.get_ident()})
        return {"status": "success", "latency_ms": 1.0,
                "text": json.dumps({"label": responses[Path(source).stem], "confidence": 0.9, "reason": "水印"})}

    tasks = [{"task_type": "two_week_cleaning_photo_time", "working_order_code": code,
              "item": {"filename": f"{code}.jpg", "source_path": f"M:/photos/{code}.jpg"},
              "windows": [(datetime(2026, 12, 1, 9, 0), datetime(2026, 12, 1, 12, 0))]}
             for code in responses]
    cases = visual.build_visual_cases(tasks)
    assert len(cases) == 3
    # 注入路径同样先核对封存内容：预标用的哈希必须是真实封存的图片。
    sealed = {}
    for code in responses:
        buffer = io.BytesIO()
        Image.new("RGB", (8, 8), (len(responses[code]), 60, 90)).save(buffer, format="PNG")
        sealed[f"M:/photos/{code}.jpg"] = {"sha256": vision_store.store_image(
            buffer.getvalue(), "image/png")["sha256"], "filename": f"{code}.jpg"}
    config = {"profile": {}, "prompts": {}, "enabled_rule_ids": [CLEANING], "vision_target": {}}

    def run(concurrency):
        budget = CallBudget(None)
        with visual.ocr_adapter.use_vision_client(client):
            result = prelabel_cases(tasks, cases, config=config, sealed=sealed, budget=budget,
                                    concurrency=concurrency)
        return result, budget.snapshot()

    sequential, seq_budget = run(1)
    concurrent, conc_budget = run(4)
    assert {cid: row["label"] for cid, row in sequential["cases"].items()} == \
        {cid: row["label"] for cid, row in concurrent["cases"].items()}
    assert {cid: row["reason"] for cid, row in sequential["cases"].items()} == \
        {cid: row["reason"] for cid, row in concurrent["cases"].items()}
    assert len(calls) == 6  # 3 案例 × 2 遍
    assert len({call["thread"] for call in calls}) > 1, "并发跑必须真的用了多个线程"
    assert seq_budget["used"] == conc_budget["used"] == 3
    assert concurrent["usage"]["calls"] == 3 and concurrent["usage"]["success"] == 3
    assert concurrent["usage"]["budget"]["used"] == 3
    assert all(call["prompt"].startswith("你是运维工单审核员") for call in calls)


def test_gate_summary_reports_insufficient_samples_instead_of_passing():
    from app.tools.guangdong.ops_audit_eval_visual import gate_summary

    def case(index, truth=None):
        label = {"label": truth, "source": "human_feedback"} if truth else {"label": "unknown", "source": "unlabeled"}
        return {"id": f"c{index}", "order_code": f"W{index}", "rule_id": CLEANING, "label": label}

    cases, outputs, details = [], {}, {}
    for index in range(40):
        truth = "issue" if index < 12 else ("no_issue" if index < 32 else None)
        cases.append(case(index, truth))
        prediction = "issue" if index < 10 else "unsupported"
        reason = "confirmed_by_review" if index < 10 else "pending_review"
        outputs[f"c{index}"] = {"prediction": prediction, "reason": reason}
        details[f"c{index}"] = {"recognition": {"status": "success"}}
    # 预标与人工判定有 5 处不一致（一致率 27/32，低于 90%）。
    prelabel = {"cases": {f"c{index}": {"label": "issue" if index < 11 or 12 <= index < 16 else "no_issue"}
                          for index in range(40)}}
    summary = gate_summary(cases, outputs, details, {"calls": 40, "success": 40}, prelabel)
    rule = summary["by_rule"][CLEANING]
    assert (rule["cases"], rule["human_labeled"], rule["predicted_issue_labeled"]) == (40, 32, 10)
    assert rule["precision"] == 1.0 and rule["uncertain_rate"] == 0.75 and rule["call_success_rate"] == 1.0
    assert rule["prelabel_agreement"] == 27 / 32
    assert rule["checks"] == {"human_checks": True, "prelabel_agreement": False, "precision": True,
                              "uncertain_rate": False, "call_success_rate": True}
    assert summary["passed"] == [] and summary["not_passed"] == {
        CLEANING: ["prelabel_agreement", "uncertain_rate"]}
    # 样本不足：规则只有 3 个案例时全量人工即满足抽检数，但比率门槛是 None（样本不足，不等于达标）。
    few = gate_summary(cases[:3], outputs, details, {"calls": 3, "success": 3}, prelabel)
    assert few["by_rule"][CLEANING]["checks"] == {
        "human_checks": True, "prelabel_agreement": None, "precision": None,
        "uncertain_rate": None, "call_success_rate": None}
    assert few["passed"] == []
    assert few["not_passed"] == {CLEANING: ["call_success_rate", "precision", "prelabel_agreement", "uncertain_rate"]}
    # 规则自己没有识别请求时，调用成功率取本次实验的合计。
    assert gate_summary(cases, outputs, details, {"calls": 10, "success": 9}, prelabel)["call_success_rate"] == 0.9


class _FakeStore:
    def __init__(self):
        self.rows = {}

    def get(self, kind, artifact_id):
        return self.rows.get((kind, artifact_id))

    def put_config(self, config, declared):
        from hashlib import sha256

        from app.agent.evaluation.store import _canonical_json

        config_id = f"cfg{len(self.rows)}"
        self.rows[("visual_config", config_id)] = {"config": config, "declared_changes": declared}
        return {"visual_config_id": config_id, "model": MODEL,
                "visual_config_sha256": sha256(_canonical_json(config)).hexdigest(),
                "visual_config_applied": True}


MODEL = {"vision": {"provider": "deepseek", "model": "m", "api_mode": "x"}, "judge": {"provider": "deepseek", "model": "j"},
         "judge_prompt_sha256": "jp", "recognition_prompt_set_sha256": "pp", "visual_config_sha256": "c"}


def test_visual_planned_change_verification_matrix():
    from app.services.ops_audit import visual_config
    from app.tools.guangdong import ops_audit_eval_visual as visual
    from app.tools.guangdong.ops_audit_evaluation import _visual_planned_changes

    baseline = {"profile": dict(visual_config.DEFAULT_VISUAL_PROFILE), "prompts": {"a": "甲"},
                "enabled_rule_ids": [CLEANING],
                "vision_target": {"provider": "deepseek", "model": "m", "api_mode": "x"}}
    store = _FakeStore()
    left = store.put_config(baseline, None)
    candidate = lambda changes: visual.candidate_visual_config(baseline, changes)  # noqa: E731

    right = store.put_config(json.loads(json.dumps(baseline)), [])
    assert _visual_planned_changes(store, left, right, left, right) == ([], [])
    right = store.put_config(*candidate([{"path": ["profile", "watermark_confidence_min"], "value": 0.95}]))
    planned, unverified = _visual_planned_changes(store, left, right, left, right)
    assert planned[0]["item"] == "visual_config" and planned[0]["applied"] is True
    assert planned[0]["changes"][0] == {"path": ["profile", "watermark_confidence_min"],
                                        "baseline": 0.85, "candidate": 0.95}
    assert unverified == []
    # 启用规则清单整体算一个声明路径。
    right = store.put_config(*candidate([{"path": ["enabled_rule_ids"], "value": [CLEANING, HALFYEAR]}]))
    planned, unverified = _visual_planned_changes(store, left, right, left, right)
    assert planned[0]["change_count"] == 1 and unverified == []
    # 识别模型变了且声明了 vision_target：可归因。
    right = store.put_config(*candidate([{"path": ["vision_target", "model"], "value": "m2"}]))
    assert _visual_planned_changes(store, left, {**right, "model": {**MODEL, "vision": {
        "provider": "deepseek", "model": "m2", "api_mode": "x"}}}, left, right)[1] == []
    # 声明的路径与实际差异不一致：列明计划外的变动与声明了却没变的路径，不可归因。
    right = store.put_config(candidate([{"path": ["profile", "value_tolerance"], "value": 0.1}])[0],
                             [["profile", "watermark_confidence_min"]])
    planned, unverified = _visual_planned_changes(store, left, right, left, right)
    assert planned is None and unverified == ["profile/value_tolerance", "profile/watermark_confidence_min"]
    right = store.put_config(*candidate([{"path": ["profile", "value_tolerance"], "value": 0.1}]))
    # 识别模型变了却没有声明 vision_target、复核模型变了、候选配置没有生效：都不可归因。
    assert _visual_planned_changes(
        store, left, {**right, "model": {**MODEL, "vision": {"provider": "bailian", "model": "m", "api_mode": "x"}}},
        left, right)[1] == ["vision_model_undeclared"]
    assert _visual_planned_changes(
        store, left, {**right, "model": {**MODEL, "judge": {"provider": "deepseek", "model": "k"}}},
        left, right)[1] == ["judge_model_changed"]
    assert _visual_planned_changes(store, left, right, left, {**right, "visual_config_applied": False})[1] == [
        "visual_config_not_applied:candidate"]
    assert _visual_planned_changes(_FakeStore(), left, right, left, right) == (None, ["visual_config_missing"])


def test_candidate_visual_config_rejects_invalid_changes():
    import pytest as _pytest

    from app.services.ops_audit import visual_config
    from app.tools.guangdong import ops_audit_eval_visual as visual

    baseline = {"profile": dict(visual_config.DEFAULT_VISUAL_PROFILE),
                "prompts": {"a": "甲 {{filename}}"},
                "enabled_rule_ids": [CLEANING],
                "vision_target": {"provider": "", "model": "", "api_mode": "chat_completions"}}
    with _pytest.raises(ValueError, match="visual_changes"):
        visual.candidate_visual_config(baseline, [])
    with _pytest.raises(ValueError, match="路径无效"):
        visual.candidate_visual_config(baseline, [{"path": ["profile", "missing"], "value": 1}])
    with _pytest.raises(ValueError, match="已知视觉规则号"):
        visual.candidate_visual_config(baseline, [{"path": ["enabled_rule_ids"], "value": ["NOT_A_RULE"]}])
    with _pytest.raises(ValueError, match="未声明的占位符"):
        visual.candidate_visual_config(baseline, [{"path": ["prompts", "a"], "value": "新提示 {{value}}"}])
    with _pytest.raises(ValueError, match="已配置的 provider"):
        visual.candidate_visual_config(baseline, [{"path": ["vision_target", "provider"], "value": "unknown-provider"}])
    with _pytest.raises(ValueError, match="合法数值"):
        visual.candidate_visual_config(baseline, [{"path": ["profile", "watermark_confidence_min"], "value": "高"}])
    candidate, declared = visual.candidate_visual_config(baseline, [
        {"path": ["profile", "watermark_confidence_min"], "value": 0.95},
        {"path": ["prompts", "a"], "value": "候选提示 {{filename}}"},
        {"path": ["enabled_rule_ids", 0], "value": "ATTACHMENT_TW_CLEANING_PHOTO_TIME_OUTSIDE_MAINTENANCE"}])
    assert candidate["profile"]["watermark_confidence_min"] == 0.95 and candidate["prompts"]["a"] == "候选提示 {{filename}}"
    assert candidate["enabled_rule_ids"] == ["ATTACHMENT_TW_CLEANING_PHOTO_TIME_OUTSIDE_MAINTENANCE"]
    assert declared == [["profile", "watermark_confidence_min"], ["prompts", "a"], ["enabled_rule_ids", "0"]]
    assert baseline["profile"]["watermark_confidence_min"] == 0.85  # 基线副本不被修改
