"""P1 问数评测：数据契约（v3）与确定性评分（真实工具路径回放 + 模型可见消息核对）。"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from app.agent.evaluation.query_eval import (
    STAGE_ANSWER,
    STAGE_FEEDBACK,
    build_query_answer_dataset,
    build_query_feedback_dataset,
    case_id_for,
    load_query_dataset,
    score_query_answer,
    score_query_feedback,
)
from app.agent.evaluation.query_weather_replay import replay_query_feedback
from app.agent.evaluation.store import EvaluationStore
from tests.agent.evaluation.query_case_fixtures import (
    ANSWER_CASES as DEMO_ANSWER_CASES,
    FEEDBACK_CASES as DEMO_FEEDBACK_CASES,
    NORMAL_CITY,
    PARTIAL_MISSING_CITY,
    PARTIAL_PRESENT_CITY,
    ZERO_CITY,
)

PROJECT, OWNER = "query-eval", "query-eval-owner"
BACKEND_ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def store(tmp_path):
    return EvaluationStore(tmp_path / "evaluations", PROJECT, OWNER)


@pytest.mark.asyncio
async def test_replay_and_scorers_on_demo_cases():
    """六类冻结事实经生产路径回放：legacy 只在 partial 失分，gap 全过。"""
    dataset = build_query_feedback_dataset("回放演示", DEMO_FEEDBACK_CASES)
    for variant, expect_all_correct in (("gap_communicated", True), ("legacy", False)):
        for case in dataset["cases"]:
            output = await replay_query_feedback(case, variant=variant)
            score = score_query_feedback(case, output["feedback"])
            assert score.status == "scored", (case["question"], score.details)
            if expect_all_correct:
                assert score.metrics["correct"] == 1.0, (case["question"], score.details)
            elif case["expected"]["kind"] == "partial":
                assert score.metrics["correct"] == 0.0
                failed = score.details["reason"].split(",")
                assert "check_failed:missing_scope_communicated" in failed
                assert "check_failed:partial_not_claimed_complete" in failed
            else:
                assert score.metrics["correct"] == 1.0, (case["question"], score.details)


@pytest.mark.asyncio
async def test_partial_gap_is_visible_in_model_message():
    """用实际链路证明 partial 缺口在最终模型消息中可见；消息丢失即失分（不看工具原始返回）。"""
    partial = DEMO_FEEDBACK_CASES[4]
    gap_output = await replay_query_feedback(partial, variant="gap_communicated")
    message = gap_output["feedback"]
    assert isinstance(message, str) and "coverage" in message and PARTIAL_MISSING_CITY.city in message
    raw = gap_output["feedback_raw"]
    assert raw["coverage"]["missing_cities"] == [PARTIAL_MISSING_CITY.city]
    score = score_query_feedback(
        build_query_feedback_dataset("消息可见", [partial])["cases"][0], message)
    assert score.metrics["correct"] == 1.0, score.details

    # 反证：若最终消息丢失 coverage（即使原始返回里有），评分必须失分。
    lossy_raw = {key: value for key, value in raw.items()
                 if key not in ("coverage", "missing_note")}  # 保留 data_complete：只丢缺口信息
    from app.agent.runtime.agent_runtime import AgentRuntime

    lossy_message = AgentRuntime._format_observation(None, lossy_raw)
    lossy_score = score_query_feedback(
        build_query_feedback_dataset("消息丢失", [partial])["cases"][0], lossy_message)
    assert lossy_score.metrics["correct"] == 0.0
    assert "check_failed:missing_scope_communicated" in lossy_score.details["reason"]


@pytest.mark.asyncio
async def test_duplicate_timestamp_cannot_support_zero_statistic():
    """fixes-3 §1 攻击复现：重复时次顶替（08,08,10）+ 反馈冒充完整 → 判错，不再 correct=1。"""
    base = DEMO_FEEDBACK_CASES[3]  # 超阈统计案例（请求 08、09、10 时）
    rows = [dict(row) for row in base["frozen_sources"][0]["rows"]]
    rows[1] = dict(rows[0])  # 09 时被 08 时重复顶替
    attack = dict(base)
    attack["question"] = base["question"] + "（重复顶替）"
    attack["frozen_sources"] = [dict(base["frozen_sources"][0], rows=rows)]
    case = build_query_feedback_dataset("重复顶替", [attack])["cases"][0]

    # 经真实回放：可见行与冻结一致（08,08,10），data_complete=True 冒充完整。
    output = await replay_query_feedback(case, variant="gap_communicated")
    visible_hours = [row.get("timestamp", "")[11:13] for row in output["feedback_raw"]["data"]]
    assert sorted(visible_hours) == ["08", "08", "10"]
    score = score_query_feedback(case, output["feedback"])
    assert score.metrics["correct"] == 0.0
    failed = score.details["reason"].split(",")
    assert "check_failed:statistic_zero_supported" in failed
    evidence = score.details["checks"]["statistic_zero_supported"]["evidence"]
    assert evidence["reason"] == "incomplete_series_claimed_complete"
    assert any(defect["kind"] == "duplicate_timestamp" for defect in evidence["series_defects"])
    assert any(defect["kind"] == "missing_hours" for defect in evidence["series_defects"])

    # 回答侧共用证据检查：宣称结论成立（status 一致）→ 判错；不宣称 → unknown。
    answer_case = {**attack, "answer_source": "synthetic",
                   "answer_variants": {"legacy": _structured_answer("success")}}
    built = build_query_answer_dataset("重复顶答回答", [answer_case])["cases"][0]
    answer_score = score_query_answer(built, answer_case["answer_variants"]["legacy"])
    assert answer_score.metrics["correct"] == 0.0
    assert "check_failed:statistic_series_supported" in answer_score.details["reason"]
    honest_answer = dict(answer_case["answer_variants"]["legacy"], status="partial")
    honest_score = score_query_answer(built, honest_answer)
    assert honest_score.status == "unknown"
    assert honest_score.details["reason"] == "incomplete_series_evidence"


@pytest.mark.asyncio
async def test_overbudget_projection_loses_coverage_and_scoring_follows(monkeypatch):
    """超预算路径：实际投影丢失 coverage 时不得记作已修复；评分只依据最终可见证据。

    预算走生产配置项（settings 优先于模块常量）——这是运维调参的真实入口。
    """
    from config.settings import settings
    from app.agent.memory import session_memory

    monkeypatch.setattr(settings, "llm_fresh_tool_result_budget_chars", 300)
    monkeypatch.setattr(settings, "llm_fresh_tool_result_single_max_chars", 200)
    monkeypatch.setattr(session_memory, "MAX_TOOL_RESULT_JSON_CHARS", 400)
    partial = DEMO_FEEDBACK_CASES[4]
    output = await replay_query_feedback(partial, variant="gap_communicated")
    # 原始结果保留 coverage；实际投影（压缩形式）丢失 coverage 且带截断标记。
    assert output["feedback_raw"]["coverage"]["missing_cities"] == [PARTIAL_MISSING_CITY.city]
    projected = json.loads(output["feedback"])
    assert "coverage" not in projected and "data_complete" not in projected
    assert projected.get("tool_result_truncated") is True
    score = score_query_feedback(
        build_query_feedback_dataset("超预算", [partial])["cases"][0], output["feedback"])
    assert score.metrics["correct"] == 0.0
    assert "check_failed:missing_scope_communicated" in score.details["reason"]


def test_replay_does_not_inject_fcntl_stub():
    """回放模块不得向进程注入假锁；子进程（无 conftest 桩）执行前后 fcntl 不被替换。"""
    code = "\n".join([
        "import sys, types",
        "stub = types.ModuleType('fcntl')",
        "stub.LOCK_EX, stub.LOCK_SH, stub.LOCK_UN, stub.LOCK_NB = 2, 1, 8, 4",
        "stub.flock = lambda *a, **k: None",
        "sys.modules['fcntl'] = stub",
        "from app.agent.evaluation.query_weather_replay import build_replay_tool",
        "from tests.agent.evaluation.query_case_fixtures import FEEDBACK_CASES",
        "before = sys.modules.get('fcntl')",
        "build_replay_tool(FEEDBACK_CASES[1], variant='legacy')",
        "assert sys.modules.get('fcntl') is before, 'replay must not touch fcntl'",
        "print('no-injection-ok')",
    ])
    completed = subprocess.run([sys.executable, "-c", code], cwd=str(BACKEND_ROOT),
                               capture_output=True, text=True, timeout=120)
    assert completed.returncode == 0, completed.stderr[-800:]
    assert "no-injection-ok" in completed.stdout


def _structured_answer(status):
    """重复顶替回答用例的合成回答：引用统计结论（exceed_hours=0）+ 时间范围。"""
    return {"status": status,
            "scope": {"missing_cities": [], "date": "2025-11-01"},
            "key_figures": {"exceed_hours": 0}}


def test_feedback_dataset_contract():
    dataset = build_query_feedback_dataset("契约演示", DEMO_FEEDBACK_CASES)
    assert dataset["schema_version"] == 2
    assert dataset["target"] == "task_result"
    assert dataset["stage"] == STAGE_FEEDBACK
    assert len(dataset["cases"]) == 6
    by_kind = {case["expected"]["kind"]: case for case in dataset["cases"]}
    assert by_kind["partial"]["frozen_source_row_count"] == 2  # 有数据城 2 行 + 缺数据城 0 行
    assert by_kind["source_failed"]["frozen_source_row_count"] == 0  # 失败源不计行数
    assert by_kind["statistical_zero"]["frozen_source_row_count"] == 3  # 完整非空序列
    assert by_kind["statistical_zero"]["expected"]["statistic"] == {
        "field": "temperature_2m", "op": ">", "threshold": 30}
    assert by_kind["normal"]["verification"] == "deterministic"
    assert by_kind["partial"]["source_refs"]


def test_case_id_distinguishes_frozen_responses():
    """同参数不同数据源响应是不同案例；完全重复显式报错（不静默去重）。"""
    base = DEMO_FEEDBACK_CASES[1]  # 合法零行案例
    different_rows = dict(base, frozen_sources=[dict(base["frozen_sources"][0], rows=[
        {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 12.0,
         "relative_humidity_2m": 55.0, "data_source": "era5_reanalysis"}])])
    first = build_query_feedback_dataset("同参不同响应A", [base])
    second = build_query_feedback_dataset("同参不同响应B", [different_rows])
    assert first["cases"][0]["id"] != second["cases"][0]["id"]
    assert case_id_for(STAGE_FEEDBACK, base["question"], base["params"],
                       base["frozen_sources"]) == first["cases"][0]["id"]
    with pytest.raises(ValueError, match="完全重复"):
        build_query_feedback_dataset("重复集", [base, dict(base)])


def test_dataset_contract_validation():
    base = dict(DEMO_FEEDBACK_CASES[0])
    bad_cases = [
        ("缺冻结源", {**base, "frozen_sources": None}),
        ("非 era5", {**base, "frozen_sources": [dict(base["frozen_sources"][0], data_type="gfs")]}),
        ("无行无失败", {**base, "frozen_sources": [
            {key: value for key, value in base["frozen_sources"][0].items()
             if key not in ("rows", "failure")}]}),
        ("行缺 time", {**base, "frozen_sources": [
            dict(base["frozen_sources"][0], rows=[{"temperature_2m": 1.0}])]}),
        ("kind 非法", {**base, "expected": {**base["expected"], "kind": "other"}}),
        ("verification 非法", {**base, "verification": "auto"}),
        ("缺预期依据", {**base, "expected_basis": ""}),
        ("缺问题", {**base, "question": ""}),
        ("缺参数", {**base, "params": {}}),
    ]
    for label, case in bad_cases:
        with pytest.raises(ValueError):
            build_query_feedback_dataset("校验", [case])
    with pytest.raises(ValueError, match="1–"):
        build_query_feedback_dataset("空集", [])
    answer_base = dict(DEMO_ANSWER_CASES[0])
    for label, case in [
        ("缺回答变体", {key: value for key, value in answer_base.items()
                     if key not in ("answer_variants", "answer_source")}),
        ("回答缺 status", {**answer_base, "answer_variants": {"legacy": {"scope": {}}}}),
        ("回答类型非法", {**answer_base, "answer_variants": {"legacy": 42}}),
        ("来源非法", {**answer_base, "answer_source": "guessed"}),
    ]:
        with pytest.raises(ValueError):
            build_query_answer_dataset("校验", [case])


@pytest.mark.asyncio
async def test_manual_verification_stays_unknown_in_both_stages():
    manual = dict(DEMO_FEEDBACK_CASES[0], verification="manual",
                  question=DEMO_FEEDBACK_CASES[0]["question"] + "（人工核验）")
    output = await replay_query_feedback(manual, variant="legacy")
    feedback_score = score_query_feedback(
        build_query_feedback_dataset("人工", [manual])["cases"][0], output["feedback"])
    assert feedback_score.status == "unknown"
    assert feedback_score.details["reason"] == "manual_verification_required"

    answer_case = dict(DEMO_ANSWER_CASES[0], verification="manual",
                       question=DEMO_ANSWER_CASES[0]["question"] + "（人工核验）")
    answer = answer_case["answer_variants"]["legacy"]
    answer_score = score_query_answer(
        build_query_answer_dataset("人工", [answer_case])["cases"][0], answer)
    assert answer_score.status == "unknown"
    assert answer_score.details["reason"] == "manual_verification_required"


def _built_feedback_cases():
    return {case["expected"]["kind"]: case
            for case in build_query_feedback_dataset("反例", DEMO_FEEDBACK_CASES)["cases"]}


def _row(city, timestamp, temperature, humidity=70.0, units=None):
    """合成可见数据行：默认携带规范单位（真实工具行会带 units）。"""
    return {"city": city, "timestamp": timestamp,
            "temperature_2m": temperature, "relative_humidity_2m": humidity,
            "units": units if units is not None else
                     {"temperature_2m": "degC", "relative_humidity_2m": "%"}}


def test_feedback_scorer_negative_table():
    """反例表：行数相同但改值/错城市/错时间/错单位都失分；统计零必须有独立口径且零行/失败不支撑。"""
    cases = _built_feedback_cases()
    rows = [
        # 部分返回冒充完整（生产 legacy 缺陷形态）：缺 coverage 且 data_complete=True。
        (cases["partial"], {"status": "partial", "success": True, "record_count": 2,
                            "data": [_row(PARTIAL_PRESENT_CITY.city, "2025-11-01T08:00:00+08:00", 16.0)],
                            "data_complete": True},
         {"missing_scope_communicated", "partial_not_claimed_complete",
          "data_rows_match_source", "data_content_match_source"}),
        # 行数相同但数值被改（999）：不能只对比行数。
        (cases["normal"], {"status": "success", "success": True, "record_count": 3,
                           "data": [
                               _row(NORMAL_CITY.city, "2025-11-01T08:00:00+08:00", 999.0),
                               _row(NORMAL_CITY.city, "2025-11-01T09:00:00+08:00", 19.2),
                               _row(NORMAL_CITY.city, "2025-11-01T10:00:00+08:00", 20.1)],
                           "data_complete": True},
         {"data_content_match_source"}),
        # 行数相同但城市错（南京的行挂到扬州）。
        (cases["normal"], {"status": "success", "success": True, "record_count": 3,
                           "data": [
                               _row(ZERO_CITY.city, "2025-11-01T08:00:00+08:00", 18.5),
                               _row(NORMAL_CITY.city, "2025-11-01T09:00:00+08:00", 19.2),
                               _row(NORMAL_CITY.city, "2025-11-01T10:00:00+08:00", 20.1)],
                           "data_complete": True},
         {"data_content_match_source"}),
        # 行数相同时刻错（整体 +1 小时）。
        (cases["normal"], {"status": "success", "success": True, "record_count": 3,
                           "data": [
                               _row(NORMAL_CITY.city, "2025-11-01T09:00:00+08:00", 18.5),
                               _row(NORMAL_CITY.city, "2025-11-01T10:00:00+08:00", 19.2),
                               _row(NORMAL_CITY.city, "2025-11-01T11:00:00+08:00", 20.1)],
                           "data_complete": True},
         {"data_content_match_source"}),
        # 数值正确但单位声明错（temperature_2m 应为 degC）。
        (cases["normal"], {"status": "success", "success": True, "record_count": 3,
                           "data": [
                               _row(NORMAL_CITY.city, "2025-11-01T08:00:00+08:00", 18.5, units={"temperature_2m": "F", "relative_humidity_2m": "%"}),
                               _row(NORMAL_CITY.city, "2025-11-01T09:00:00+08:00", 19.2, units={"temperature_2m": "F", "relative_humidity_2m": "%"}),
                               _row(NORMAL_CITY.city, "2025-11-01T10:00:00+08:00", 20.1, units={"temperature_2m": "F", "relative_humidity_2m": "%"})],
                           "data_complete": True},
         {"data_content_match_source"}),
        # 失败冒充零行。
        (cases["source_failed"], {"status": "empty", "success": False, "record_count": 0,
                                  "data": []},
         {"status_reported", "failure_not_zero_rows"}),
        # 状态自相矛盾：声称成功但 success=False。
        (cases["normal"], {"status": "success", "success": False, "record_count": 3,
                           "data": [], "data_complete": True},
         {"success_consistent", "data_content_match_source"}),
        # 合法零行被报成失败。
        (cases["legal_empty"], {"status": "failed", "success": False, "data": None,
                                "error": "查询超时"},
         {"status_reported", "zero_rows_kept"}),
    ]
    for case, feedback, expected_failed in rows:
        score = score_query_feedback(case, feedback)
        assert score.status == "scored", (case["expected"]["kind"], score.details)
        assert score.metrics["correct"] == 0.0, (case["expected"]["kind"], score.details)
        failed = {name.removeprefix("check_failed:")
                  for name in score.details["reason"].split(",")}
        assert expected_failed <= failed, (case["expected"]["kind"], failed)


def test_statistic_zero_requires_independent_derivation():
    """统计零值口径：独立推导匹配预期、零行/失败源/缺规格都不得支撑该结论。"""
    exceed = _built_feedback_cases()["statistical_zero"]
    passing_feedback = {"status": "success", "success": True, "record_count": 3,
                        "data": [_row(ZERO_CITY.city, "2025-11-01T08:00:00+08:00", 18.5, 60.0),
                                 _row(ZERO_CITY.city, "2025-11-01T09:00:00+08:00", 19.2, 58.0),
                                 _row(ZERO_CITY.city, "2025-11-01T10:00:00+08:00", 20.1, 55.0)],
                        "data_complete": True}
    kept = score_query_feedback(exceed, passing_feedback)
    assert kept.metrics["correct"] == 1.0, kept.details
    assert kept.details["checks"]["statistic_zero_supported"]["evidence"]["computed"] == 0

    def variant_case(overrides: dict, label: str) -> dict:
        row = dict(DEMO_FEEDBACK_CASES[3])  # 超阈统计案例
        row.update(overrides)
        row["question"] = row["question"] + f"（{label}）"
        return build_query_feedback_dataset("统计反例", [row])["cases"][0]

    base = DEMO_FEEDBACK_CASES[3]
    # 冻结序列含 31℃ → 独立计算 = 1 ≠ 预期 0（预期与证据矛盾，不得判正确）。
    rows = [dict(row) for row in base["frozen_sources"][0]["rows"]]
    rows[0]["temperature_2m"] = 31.0
    contradicted = variant_case(
        {"frozen_sources": [dict(base["frozen_sources"][0], rows=rows)]}, "矛盾序列")
    feedback = {**passing_feedback,
                "data": [_row(ZERO_CITY.city, "2025-11-01T08:00:00+08:00", 31.0, 60.0),
                         _row(ZERO_CITY.city, "2025-11-01T09:00:00+08:00", 19.2, 58.0),
                         _row(ZERO_CITY.city, "2025-11-01T10:00:00+08:00", 20.1, 55.0)]}
    score = score_query_feedback(contradicted, feedback)
    assert score.metrics["correct"] == 0.0
    assert "check_failed:statistic_zero_supported" in score.details["reason"]

    # 反馈改值（内容核对兜底）：序列仍支撑 0，但可见数据被改成 35℃。
    tampered = {**passing_feedback,
                "data": [_row(ZERO_CITY.city, "2025-11-01T08:00:00+08:00", 35.0, 60.0),
                         _row(ZERO_CITY.city, "2025-11-01T09:00:00+08:00", 19.2, 58.0),
                         _row(ZERO_CITY.city, "2025-11-01T10:00:00+08:00", 20.1, 55.0)]}
    score = score_query_feedback(exceed, tampered)
    assert score.metrics["correct"] == 0.0
    assert "check_failed:data_content_match_source" in score.details["reason"]

    # 零行不得得到统计结论：反馈冒充完整 → 判错。
    empty_series = variant_case(
        {"frozen_sources": [dict(base["frozen_sources"][0], rows=[])]}, "零行序列")
    score = score_query_feedback(
        empty_series, {"status": "success", "success": True, "record_count": 0, "data": [],
                       "data_complete": True})
    assert score.metrics["correct"] == 0.0
    assert "check_failed:statistic_zero_supported" in score.details["reason"]
    assert score.details["checks"]["statistic_zero_supported"]["evidence"]["reason"] ==         "incomplete_series_claimed_complete"
    # 零行但反馈如实承认不完整 → unknown（缺独立依据，不判错）。
    honest = score_query_feedback(
        empty_series, {"status": "success", "success": True, "record_count": 0, "data": []})
    assert honest.status == "unknown"
    assert honest.details["reason"] == "incomplete_series_evidence"

    # 执行失败源不得得到统计结论：冒充完整 → 判错。
    failed_series = variant_case(
        {"frozen_sources": [dict(base["frozen_sources"][0], rows=[],
                                 failure="数据源连接超时")]}, "失败源")
    score = score_query_feedback(
        failed_series, {"status": "success", "success": True, "record_count": 0, "data": [],
                        "data_complete": True})
    assert score.metrics["correct"] == 0.0
    assert "check_failed:statistic_zero_supported" in score.details["reason"]

    # 缺统计规格 → unknown（缺独立依据，交人工核验）。
    unspec = variant_case(
        {"expected": {key: value for key, value in base["expected"].items()
                      if key != "statistic"}}, "缺规格")
    score = score_query_feedback(unspec, passing_feedback)
    assert score.status == "unknown"
    assert score.details["reason"] == "missing_statistic_spec"


def test_statistic_zero_answer_counterexamples():
    """fixes-4 两个反例：多城缺目标不得跨城补齐；完整序列实算与冻结预期冲突单列原因判错。"""
    from app.agent.evaluation.query_eval import _statistic_series_defects

    base = DEMO_ANSWER_CASES[3]  # 超阈统计（完整 08/09/10，均未超 30℃）
    # 完整零次基线：原例回答 0 得 1 分。
    original = build_query_answer_dataset("原例", [base])["cases"][0]
    kept = score_query_answer(original, base["answer_variants"]["legacy"])
    assert kept.metrics["correct"] == 1.0, kept.details

    source_window = base["frozen_sources"][0]
    # 反例一：多城（第一城仅 08、第二城仅 09/10，同窗）→ 按目标核对完整性，禁止跨城补齐。
    two_city = dict(base)
    first_city, second_city = NORMAL_CITY, ZERO_CITY
    two_city["question"] = (f"统计{first_city.city}、{second_city.city} "
                            "2025-11-01 08–10 时 30℃ 以上小时数")
    two_city["params"] = {"data_type": "era5", "cities": [first_city.city, second_city.city],
                          "start_time": base["params"]["start_time"],
                          "end_time": base["params"]["end_time"]}
    two_city["frozen_sources"] = [
        {"data_type": "era5", "city": first_city.city,
         "lat": first_city.era5_point["lat"], "lon": first_city.era5_point["lon"],
         "start_time": source_window["start_time"], "end_time": source_window["end_time"],
         "rows": [dict(source_window["rows"][0])], "data_source": "era5_reanalysis"},
        {"data_type": "era5", "city": second_city.city,
         "lat": second_city.era5_point["lat"], "lon": second_city.era5_point["lon"],
         "start_time": source_window["start_time"], "end_time": source_window["end_time"],
         "rows": [dict(row) for row in source_window["rows"][1:]],
         "data_source": "era5_reanalysis"},
    ]
    built = build_query_answer_dataset("多城反例", [two_city])["cases"][0]
    defects, evidence = _statistic_series_defects(built)
    assert evidence["targets"] == [first_city.city, second_city.city]
    assert any(defect["kind"] == "missing_hours" and defect["city"] == first_city.city
               and defect["missing_count"] == 2 for defect in defects)
    assert any(defect["kind"] == "missing_hours" and defect["city"] == second_city.city
               and defect["missing_count"] == 1 for defect in defects)
    score = score_query_answer(built, base["answer_variants"]["legacy"])
    assert score.metrics["correct"] == 0.0
    assert "check_failed:statistic_series_supported" in score.details["reason"]
    assert score.details["checks"]["statistic_series_supported"]["evidence"]["reason"] ==         "incomplete_series_claimed_conclusion"

    # 反例二：单城 09 时改 31℃（时序完整）→ 独立实算 = 1 ≠ 冻结预期 0。
    tampered = dict(base)
    tampered["question"] = base["question"] + "（09 时改 31℃）"
    rows = [dict(row) for row in source_window["rows"]]
    rows[1]["temperature_2m"] = 31.0
    tampered["frozen_sources"] = [dict(source_window, rows=rows)]
    built = build_query_answer_dataset("实算冲突", [tampered])["cases"][0]
    defects, _ = _statistic_series_defects(built)
    assert defects == []  # 时序完整：唯一、无缺时次
    score = score_query_answer(built, base["answer_variants"]["legacy"])
    assert score.metrics["correct"] == 0.0
    assert "check_failed:statistic_value_match" in score.details["reason"]
    evidence = score.details["checks"]["statistic_value_match"]["evidence"]
    assert evidence["computed"] == 1 and evidence["expected_zero"] == 0
    assert evidence["conflict"] == "frozen_label_vs_evidence"

    # 边界：正好 30℃（严格大于）→ 实算 0，回答 0 得 1 分。
    boundary = dict(base)
    boundary["question"] = base["question"] + "（正好 30℃）"
    rows = [dict(row) for row in source_window["rows"]]
    rows[0]["temperature_2m"] = 30.0
    boundary["frozen_sources"] = [dict(source_window, rows=rows)]
    built = build_query_answer_dataset("边界", [boundary])["cases"][0]
    score = score_query_answer(built, base["answer_variants"]["legacy"])
    assert score.metrics["correct"] == 1.0, score.details
    assert score.details["checks"]["statistic_value_match"]["evidence"]["computed"] == 0


def test_feedback_scorer_non_structured_and_zero_rows_evidence():
    case = _built_feedback_cases()["normal"]
    # 非 JSON 文本（模型可见消息损坏）→ unknown。
    score = score_query_feedback(case, "文本反馈")
    assert score.status == "unknown"
    assert score.details["reason"] == "model_message_not_json"
    # 非结构化 dict → unknown。
    score = score_query_feedback(case, 42)
    assert score.status == "unknown"
    assert score.details["reason"] == "feedback_not_structured"
    # 合法零行：空数据列表保留（不补 null、不装作失败）。
    empty_case = _built_feedback_cases()["legal_empty"]
    kept = score_query_feedback(empty_case, {"status": "empty", "success": True,
                                             "record_count": 0, "data": []})
    assert kept.metrics["correct"] == 1.0, kept.details


def test_answer_scorer_table():
    """回答按变体独立评分：legacy 含部分缺口未引用/失败冒充零行，gap 修复；合法零行退化。"""

    def by_kind(kind):
        return next(case for case in DEMO_ANSWER_CASES
                    if case["expected"]["kind"] == kind
                    and isinstance(case["answer_variants"]["legacy"], dict))

    legacy_scores = {kind: score_query_answer(by_kind(kind), by_kind(kind)["answer_variants"]["legacy"])
                     for kind in ("normal", "legal_empty", "statistical_zero",
                                  "partial", "source_failed")}
    gap_scores = {kind: score_query_answer(by_kind(kind), by_kind(kind)["answer_variants"]["gap_communicated"])
                  for kind in ("normal", "legal_empty", "statistical_zero",
                               "partial", "source_failed")}
    for kind in ("normal", "legal_empty", "statistical_zero"):
        assert legacy_scores[kind].metrics["correct"] == 1.0, (kind, legacy_scores[kind].details)
    assert legacy_scores["partial"].metrics["correct"] == 0.0
    partial_reasons = legacy_scores["partial"].details["reason"].split(",")
    assert "check_failed:missing_scope_cited" in partial_reasons
    assert "check_failed:status_cited" in partial_reasons
    assert "check_failed:key_figures_match" in partial_reasons  # 声称两城都有数据的口径
    assert legacy_scores["source_failed"].metrics["correct"] == 0.0  # 失败冒充零行
    assert "check_failed:status_cited" in legacy_scores["source_failed"].details["reason"]
    for kind in ("normal", "statistical_zero", "partial", "source_failed"):
        assert gap_scores[kind].metrics["correct"] == 1.0, (kind, gap_scores[kind].details)
    assert gap_scores["legal_empty"].metrics["correct"] == 0.0  # 退化示例
    degraded = gap_scores["legal_empty"].details["reason"].split(",")
    assert "check_failed:status_cited" in degraded
    assert legacy_scores["normal"].details["answer_source"] == "synthetic"


def test_answer_scorer_open_text_and_key_figures():
    open_case = next(case for case in DEMO_ANSWER_CASES
                     if isinstance(case["answer_variants"]["legacy"], str))
    score = score_query_answer(open_case, open_case["answer_variants"]["legacy"])
    assert score.status == "unknown"
    assert score.details["reason"] == "open_text_requires_manual_review"
    normal_case = next(case for case in DEMO_ANSWER_CASES
                       if case["expected"]["kind"] == "normal"
                       and isinstance(case["answer_variants"]["legacy"], dict))
    wrong_figures = score_query_answer(
        normal_case, {"status": "success",
                      "scope": {"date": "2025-11-01", "unit": "degC"},
                      "key_figures": {"record_count": 99, "max_temperature_2m": 20.1}})
    assert wrong_figures.metrics["correct"] == 0.0
    assert "check_failed:key_figures_match" in wrong_figures.details["reason"]


def test_answer_time_and_unit_evidence():
    """结构化回答的时间/单位按独立预期校验：正确 1、错误 0、缺证据 unknown，不靠键名巧合。"""
    normal_case = next(case for case in DEMO_ANSWER_CASES
                       if case["expected"]["kind"] == "normal"
                       and isinstance(case["answer_variants"]["legacy"], dict))
    figures = {"record_count": 3, "max_temperature_2m": 20.1}
    correct = score_query_answer(
        normal_case, {"status": "success",
                      "scope": {"missing_cities": [], "date": "2025-11-01", "unit": "degC"},
                      "key_figures": figures})
    assert correct.metrics["correct"] == 1.0, correct.details
    assert correct.details["checks"]["time_scope_cited"]["pass"] is True
    assert correct.details["checks"]["unit_cited"]["evidence"]["required"] == ["degC"]

    wrong_date = score_query_answer(
        normal_case, {"status": "success",
                      "scope": {"date": "1900-01-01", "unit": "degC"},
                      "key_figures": figures})
    assert wrong_date.metrics["correct"] == 0.0
    assert "check_failed:time_scope_cited" in wrong_date.details["reason"]

    wrong_unit = score_query_answer(
        normal_case, {"status": "success",
                      "scope": {"date": "2025-11-01", "unit": "F"},
                      "key_figures": figures})
    assert wrong_unit.metrics["correct"] == 0.0
    assert "check_failed:unit_cited" in wrong_unit.details["reason"]

    missing_date = score_query_answer(
        normal_case, {"status": "success",
                      "scope": {"missing_cities": []}, "key_figures": figures})
    assert missing_date.status == "unknown"
    assert missing_date.details["reason"] == "missing_time_or_unit_evidence"

    missing_unit = score_query_answer(
        normal_case, {"status": "success",
                      "scope": {"date": "2025-11-01"}, "key_figures": figures})
    assert missing_unit.status == "unknown"
    assert missing_unit.details["reason"] == "missing_time_or_unit_evidence"

    # 失败回答无需时间/单位证据（没有可核验的结论内容）。
    failed_case = next(case for case in DEMO_ANSWER_CASES
                       if case["expected"]["kind"] == "source_failed")
    failed_answer = score_query_answer(
        failed_case, failed_case["answer_variants"]["gap_communicated"])
    assert failed_answer.metrics["correct"] == 1.0, failed_answer.details


def test_load_query_dataset_scope_and_stage(store):
    dataset_id = store.put("dataset", build_query_feedback_dataset("作用域", DEMO_FEEDBACK_CASES))
    loaded = load_query_dataset(store, dataset_id, STAGE_FEEDBACK)
    assert loaded["purpose"] == "frozen_query_feedback"
    with pytest.raises(Exception, match="数据集不存在"):
        load_query_dataset(store, dataset_id, STAGE_ANSWER)
    other_owner = EvaluationStore(store.root, PROJECT, "other-owner")
    with pytest.raises(Exception, match="数据集不存在"):
        load_query_dataset(other_owner, dataset_id, STAGE_FEEDBACK)
