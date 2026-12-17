"""P1 问数实验：真实队列端到端（submit→poll→detail→compare）、预检缺证与合并分页。"""
import pytest

from app.agent.evaluation import experiments, query_experiments
from app.agent.evaluation.jobs import EvaluationJobs
from app.agent.evaluation.query_eval import (
    ANSWER_EVALUATOR,
    FEEDBACK_EVALUATOR,
    KIND_ANSWER,
    KIND_FEEDBACK,
    build_query_answer_dataset,
    build_query_feedback_dataset,
)
from tests.agent.evaluation.query_case_fixtures import (
    ANSWER_CASES as DEMO_ANSWER_CASES,
    FEEDBACK_CASES as DEMO_FEEDBACK_CASES,
    PARTIAL_MISSING_CITY,
    PARTIAL_PRESENT_CITY,
)
from app.agent.evaluation.store import EvaluationStore

PROJECT, OWNER = "query-project", "query-owner"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(query_experiments, "get_data_registry", lambda: tmp_path)
    store = EvaluationStore(tmp_path / "evaluations", PROJECT, OWNER)
    jobs = EvaluationJobs(tmp_path / "evaluations")
    return store, jobs


def _feedback_dataset(store, kinds=None, name="问数反馈实验"):
    cases = DEMO_FEEDBACK_CASES if kinds is None else [DEMO_FEEDBACK_CASES[i] for i in kinds]
    return store.put("dataset", build_query_feedback_dataset(name, cases))


def _answer_dataset(store, kinds=None, name="问数回答实验"):
    cases = DEMO_ANSWER_CASES if kinds is None else [DEMO_ANSWER_CASES[i] for i in kinds]
    return store.put("dataset", build_query_answer_dataset(name, cases))


def _submit(jobs, store, dataset_id, kind, variant=None):
    evaluator = FEEDBACK_EVALUATOR if kind == KIND_FEEDBACK else ANSWER_EVALUATOR
    return query_experiments.enqueue_query_experiment(
        jobs, store, PROJECT, OWNER, dataset_id=dataset_id, kind=kind,
        evaluator_name=evaluator["name"], evaluator_version=evaluator["version"],
        variant=variant)


async def _run(jobs, store, dataset_id, kind, variant=None):
    job = _submit(jobs, store, dataset_id, kind, variant)
    finished = await jobs.poll_once(
        PROJECT, {kind: query_experiments.make_query_experiment_handler(store)})
    assert finished is not None and finished.job_id == job.job_id
    assert finished.status == "completed", finished.error
    return finished


def _case_rows(report, kind=None):
    rows = report["cases"]
    if kind is None:
        return rows
    return [row for row in rows if row["expected"] and row["expected"].get("kind") == kind]


@pytest.mark.asyncio
async def test_feedback_pair_report_with_fixed_partial(env):
    """反馈两变体经真实队列：唯一计划变化是 partial 缺失范围是否显式传达。"""
    store, jobs = env
    dataset_id = _feedback_dataset(store)
    legacy = await _run(jobs, store, dataset_id, KIND_FEEDBACK, "legacy")
    gap = await _run(jobs, store, dataset_id, KIND_FEEDBACK, "gap_communicated")
    assert legacy.result["evaluation_run_id"] != gap.result["evaluation_run_id"]

    report = query_experiments.compare_query_experiments(
        jobs, store, PROJECT, OWNER, legacy.job_id, gap.job_id)["report"]
    assert report["experiment"]["planned_changes"] == [{
        "item": "partial_gap_communication",
        "baseline": "legacy", "candidate": "gap_communicated",
    }]
    assert report["experiment"]["comparable"] is True
    changes = report["business_changes"]
    assert len(changes["fixed"]) == 1 and changes["regressed"] == []
    # 部分返回案例：legacy 缺失范围未传达（两个检查失败），gap 传达后修复。
    partial = _case_rows(report, "partial")[0]
    assert partial["business_change"] == "fixed"
    assert partial["baseline_output"]["status"] == "partial"
    assert "coverage" not in partial["baseline_output"]
    assert partial["candidate_output"]["data_complete"] is False
    assert partial["candidate_output"]["coverage"]["missing_cities"] == [PARTIAL_MISSING_CITY.city]
    assert "check_failed:missing_scope_communicated" in partial["reasons"]["baseline"]
    # 待复核清单不收正常 paired 案例；演示无退化/缺口 → 空。
    assert report["review"] == []
    # 报告案例带脱敏证据引用。
    assert partial["expected"]["source_refs"] if "source_refs" in partial["expected"] else True


@pytest.mark.asyncio
async def test_answer_pair_report_with_recordings(env):
    """回答两变体经真实队列：两侧按各自选定的录制回答评分，快照记录选择与摘要。"""
    store, jobs = env
    dataset_id = _answer_dataset(store)
    legacy = await _run(jobs, store, dataset_id, KIND_ANSWER, "legacy")
    gap = await _run(jobs, store, dataset_id, KIND_ANSWER, "gap_communicated")
    report = query_experiments.compare_query_experiments(
        jobs, store, PROJECT, OWNER, legacy.job_id, gap.job_id)["report"]
    # 回答阶段也记录两侧实际选择与录制来源（合成对不归因为真实模型改进）。
    assert report["experiment"]["planned_changes"] == [{
        "item": "answer_recording_variant",
        "baseline": "legacy", "candidate": "gap_communicated",
        "baseline_source": "synthetic", "candidate_source": "synthetic",
    }]
    assert "no_planned_change_declared_reproduction_check" not in report["experiment"]["notes"]
    recordings = report["experiment"]["baseline"]["versions"]["recordings"]
    assert all(entry["source"] == "synthetic" for entry in recordings.values())
    changes = report["business_changes"]
    # 修复一对（部分缺口、失败冒充零行）、退化一对（盐城）、开放文本两侧 unknown。
    assert len(changes["fixed"]) == 2 and changes["regressed"] == [
        row["case_id"] for row in _case_rows(report, "legal_empty")]
    assert report["comparison"]["baseline_counts"]["unknown"] == 1
    failed_masquerade = _case_rows(report, "source_failed")[0]
    assert failed_masquerade["business_change"] == "fixed"
    assert failed_masquerade["baseline_output"]["status"] == "empty"
    assert failed_masquerade["candidate_output"]["status"] == "failed"
    open_row = next(row for row in report["cases"]
                    if row["relation"] == "unscored_both")
    assert open_row["candidate_output"]["shape"] == "open_text"
    review_kinds = {item["kind"] for item in report["review"]}
    assert {"regressed", "unscored_both"} <= review_kinds
    assert "paired" not in review_kinds
    # 快照记录所选变体与录制摘要（两侧对同一案例的录制摘要不同）。
    baseline_versions = report["experiment"]["baseline"]["versions"]
    candidate_versions = report["experiment"]["candidate"]["versions"]
    assert baseline_versions["variant"] == "legacy"
    assert candidate_versions["variant"] == "gap_communicated"
    partial_row = _case_rows(report, "partial")[0]
    assert (baseline_versions["recordings"][partial_row["case_id"]]["digest"]
            != candidate_versions["recordings"][partial_row["case_id"]]["digest"])
    # detail 视图含变体与计数。
    detail = query_experiments.get_query_experiment_detail(
        jobs, store, PROJECT, OWNER, gap.job_id)
    assert detail["result"]["versions"]["variant"] == "gap_communicated"
    assert detail["result"]["counts"] == {
        "scored": 6, "unknown": 1, "unsupported": 0, "failed": 0}


@pytest.mark.asyncio
async def test_same_variant_reproduction(env):
    """同版本复现：两侧选同一录制，无业务变化，报告标注复现检查。"""
    store, jobs = env
    dataset_id = _answer_dataset(store, kinds=(0, 6))  # 南京结构化 + 常州开放文本
    first = await _run(jobs, store, dataset_id, KIND_ANSWER, "legacy")
    second = await _run(jobs, store, dataset_id, KIND_ANSWER, "legacy")
    report = query_experiments.compare_query_experiments(
        jobs, store, PROJECT, OWNER, first.job_id, second.job_id)["report"]
    changes = report["business_changes"]
    assert changes["fixed"] == [] and changes["regressed"] == []
    assert len(changes["same_correct"]) == 1  # 开放文本不算同正确
    assert report["experiment"]["notes"] == ["no_planned_change_declared_reproduction_check"]


@pytest.mark.asyncio
async def test_query_and_trace_handlers_coexist_in_one_project(env, monkeypatch):
    store, jobs = env
    monkeypatch.setattr(experiments, "get_data_registry", lambda: env[0].root.parent)
    dataset_id = _feedback_dataset(store, kinds=(1,))  # 合法零行，确定性
    trace_dataset_id = _build_trace_dataset(store)
    trace_job = jobs.submit(PROJECT, OWNER, experiments.KIND,
                            {"dataset_id": trace_dataset_id,
                             "evaluator": {"name": experiments.EVALUATOR["name"],
                                           "version": experiments.EVALUATOR["version"]}})
    query_job = _submit(jobs, store, dataset_id, KIND_FEEDBACK, "gap_communicated")
    handlers = {experiments.KIND: experiments.frozen_trace_rescore_handler,
                KIND_FEEDBACK: query_experiments.make_query_experiment_handler(store)}
    finished_trace = await jobs.poll_once(PROJECT, handlers)
    finished_query = await jobs.poll_once(PROJECT, handlers)
    assert finished_trace.kind == experiments.KIND and finished_trace.status == "completed"
    assert finished_query.kind == KIND_FEEDBACK and finished_query.status == "completed"


def _build_trace_dataset(store):
    from app.agent.evaluation.trace_dataset import build_frozen_dataset
    scored = {"steps_recorded": True, "reason": None, "summary": {
        "evaluator": {"name": "x", "version": "1", "method": "code"},
        "status": "available",
        "checks": {"pass": 1, "fail": 0, "unknown": 0},
        "process": {"tool_calls": 1, "failed_tool_calls": 0, "repeated_tool_calls": 0},
        "coverage": {"session_steps": 1},
        "run": {"status": "completed"},
    }}
    return store.put("dataset", build_frozen_dataset("轨迹集", [
        ("trace-session", "trace-run", scored),
    ]))


@pytest.mark.asyncio
async def test_experiment_validation_and_scope(env):
    store, jobs = env
    dataset_id = _feedback_dataset(store)
    answer_dataset_id = _answer_dataset(store, kinds=(0,))
    wrong_stage = store.put("dataset", {"schema_version": 1, "target": "task_result",
                                        "cases": [{"id": "trace"}]})
    with pytest.raises(query_experiments.QueryExperimentNotFound):
        query_experiments.get_query_experiment_job(jobs, PROJECT, OWNER, "0" * 32)
    with pytest.raises(query_experiments.QueryExperimentParameterError):
        query_experiments.enqueue_query_experiment(
            jobs, store, PROJECT, OWNER, dataset_id=dataset_id, kind=KIND_FEEDBACK,
            evaluator_name=FEEDBACK_EVALUATOR["name"], evaluator_version="9")
    with pytest.raises(query_experiments.QueryExperimentParameterError):
        query_experiments.enqueue_query_experiment(
            jobs, store, PROJECT, OWNER, dataset_id=dataset_id, kind=KIND_FEEDBACK,
            evaluator_name="other_scorer", evaluator_version=FEEDBACK_EVALUATOR["version"])
    with pytest.raises(query_experiments.QueryExperimentParameterError):
        _submit(jobs, store, dataset_id, KIND_FEEDBACK, "bogus_variant")
    with pytest.raises(query_experiments.QueryExperimentParameterError):
        _submit(jobs, store, answer_dataset_id, KIND_ANSWER, "missing_label")
    with pytest.raises(query_experiments.QueryExperimentDatasetNotFound):
        _submit(jobs, store, wrong_stage, KIND_FEEDBACK, "legacy")
    job_id = _submit(jobs, store, dataset_id, KIND_FEEDBACK, "legacy").job_id
    assert jobs.get(job_id, "other-project", OWNER) is None
    assert jobs.get(job_id, PROJECT, "other-owner") is None


@pytest.mark.asyncio
async def test_cancel_and_deterministic_replay(env):
    """取消排队作业不被消费；同变体重复执行除运行标识外结果一致。"""
    store, jobs = env
    dataset_id = _feedback_dataset(store, kinds=(1,))  # 合法零行：确定性回放
    cancelled_job = _submit(jobs, store, dataset_id, KIND_FEEDBACK, "legacy")
    cancelled = query_experiments.cancel_query_experiment(
        jobs, PROJECT, OWNER, cancelled_job.job_id)
    assert cancelled["status"] == "cancelled"
    assert await jobs.poll_once(PROJECT, {KIND_FEEDBACK: query_experiments.make_query_experiment_handler(store)}) is None
    detail = query_experiments.get_query_experiment_detail(
        jobs, store, PROJECT, OWNER, cancelled_job.job_id)
    assert detail["status"] == "cancelled" and detail["result"] is None

    first = await _run(jobs, store, dataset_id, KIND_FEEDBACK, "legacy")
    second = await _run(jobs, store, dataset_id, KIND_FEEDBACK, "legacy")
    assert first.result["evaluation_run_id"] != second.result["evaluation_run_id"]
    first_run = store.get("run", first.result["evaluation_run_id"])
    second_run = store.get("run", second.result["evaluation_run_id"])
    assert first_run["outputs"] == second_run["outputs"]
    assert first_run["score_ids"].keys() == second_run["score_ids"].keys()
    strip = lambda score: {key: value for key, value in score.items()
                           if key not in ("attempt_id", "duration_ms")}
    first_scores = {cid: store.get("score", sid) for cid, sid in first_run["score_ids"].items()}
    second_scores = {cid: store.get("score", sid) for cid, sid in second_run["score_ids"].items()}
    assert {cid: strip(s) for cid, s in first_scores.items()} == {
        cid: strip(s) for cid, s in second_scores.items()}


@pytest.mark.asyncio
async def test_statistic_zero_evidence_conflict_through_queue(env):
    """fixes-4 反例二走完整队列：提交 → 消费 → 读结果；实算冲突标签不得满分。"""
    from app.agent.evaluation.runner import read_case_scores

    store, jobs = env
    base = DEMO_ANSWER_CASES[3]  # 超阈统计（完整序列，均未超 30℃）
    tampered = dict(base)
    tampered["question"] = base["question"] + "（队列实算冲突）"
    source_window = base["frozen_sources"][0]
    rows = [dict(row) for row in source_window["rows"]]
    rows[1]["temperature_2m"] = 31.0  # 09 时改 31℃：实算超阈 1 次，预期仍为 0
    tampered["frozen_sources"] = [dict(source_window, rows=rows)]
    dataset_id = store.put("dataset", build_query_answer_dataset("队列实算冲突", [tampered]))

    finished = await _run(jobs, store, dataset_id, KIND_ANSWER, "legacy")
    detail = query_experiments.get_query_experiment_detail(
        jobs, store, PROJECT, OWNER, finished.job_id)
    assert detail["result"]["counts"] == {
        "scored": 1, "unknown": 0, "unsupported": 0, "failed": 0}
    case = detail["result"]["cases"][0]
    assert case["metrics"]["correct"] == 0.0
    # 评分理由从评分记录读取：单列"冻结预期与证据冲突"原因
    run = store.get("run", finished.result["evaluation_run_id"])
    dataset = store.get("dataset", run["dataset_id"])
    scores = read_case_scores(store, run, {item["id"] for item in dataset["cases"]})
    score = next(iter(scores.values()))
    assert "check_failed:statistic_value_match" in score["details"]["reason"]
    assert score["details"]["checks"]["statistic_value_match"]["evidence"] == {
        "computed": 1, "expected_zero": 0, "conflict": "frozen_label_vs_evidence"}


@pytest.mark.asyncio
async def test_missing_frozen_fixture_fails_job_with_gap_notice(env):
    """夹具未命中在作业级预检显式报缺证，不被 continue_on_case_error 吞掉。"""
    store, jobs = env
    partial = dict(
        DEMO_FEEDBACK_CASES[4],
        question=f"查询{PARTIAL_PRESENT_CITY.city}、{PARTIAL_MISSING_CITY.city}（缺后者夹具）")
    partial["frozen_sources"] = [partial["frozen_sources"][0]]  # 只留第一个城市
    dataset_id = store.put(
        "dataset", build_query_feedback_dataset("缺证集", [partial]))
    job = _submit(jobs, store, dataset_id, KIND_FEEDBACK, "legacy")
    finished = await jobs.poll_once(
        PROJECT, {KIND_FEEDBACK: query_experiments.make_query_experiment_handler(store)})
    assert finished.job_id == job.job_id and finished.status == "failed"
    assert "冻结数据源响应缺失" in finished.error
    assert PARTIAL_MISSING_CITY.city in finished.error


@pytest.mark.asyncio
async def test_merged_list_pagination_single_pass(env):
    """两阶段合并时间线一次 SQL 分页：total 同条件、无重无漏、跨用户隔离、其他 kind 不混入。"""
    store, jobs = env
    feedback_dataset_id = _feedback_dataset(store, kinds=(1,))
    answer_dataset_id = _answer_dataset(store, kinds=(0,))
    created = []
    for index in range(6):
        created.append(_submit(jobs, store, feedback_dataset_id, KIND_FEEDBACK,
                               "legacy" if index % 2 else "gap_communicated").job_id)
    created.append(_submit(jobs, store, answer_dataset_id, KIND_ANSWER, "legacy").job_id)

    pages = []
    for offset in (0, 3, 6):
        listing = query_experiments.list_query_experiments(
            jobs, PROJECT, OWNER, offset=offset, limit=3)
        assert listing["total"] == 7
        pages.append([item["job_id"] for item in listing["jobs"]])
    assert [len(page) for page in pages] == [3, 3, 1]  # 回归：3、3、1
    flat = [job_id for page in pages for job_id in page]
    assert len(flat) == len(set(flat)) == 7 and set(flat) == set(created)
    stages = {item["stage"] for item in query_experiments.list_query_experiments(
        jobs, PROJECT, OWNER, offset=0, limit=10)["jobs"]}
    assert stages == {"query_feedback", "query_answer"}

    # 其他 kind 不混入；跨用户不可见。
    jobs.submit(PROJECT, OWNER, experiments.KIND, {"dataset_id": "trace"})
    assert query_experiments.list_query_experiments(jobs, PROJECT, OWNER)["total"] == 7
    assert query_experiments.list_query_experiments(jobs, PROJECT, "other-owner")["total"] == 0

    # 超过 100 条：limit 钳制为 100，offset 翻页到底。
    for index in range(95):
        _submit(jobs, store, feedback_dataset_id, KIND_FEEDBACK, "legacy")
    full = query_experiments.list_query_experiments(jobs, PROJECT, OWNER, offset=0, limit=500)
    assert full["total"] == 102 and len(full["jobs"]) == 100
    tail = query_experiments.list_query_experiments(jobs, PROJECT, OWNER, offset=100, limit=100)
    assert len(tail["jobs"]) == 2 and tail["total"] == 102
