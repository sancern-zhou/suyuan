"""问数评测 CLI：demo 与 report 子命令的离线契约（临时目录隔离，不碰生产 registry）。"""
import json

from app.agent.evaluation.query_experiment_cli import main


def _payload(capsys) -> dict:
    """stdout 里混有结构化日志行；从第一个以 { 开头的行解析 JSON 输出。"""
    lines = capsys.readouterr().out.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("{"))
    return json.loads("\n".join(lines[start:]))


def test_cli_demo_feedback_stage_produces_shared_report(tmp_path, capsys):
    assert main(["demo", "--root", str(tmp_path)]) == 0
    payload = _payload(capsys)
    assert payload["stage"] == "query_feedback"
    assert [job["variant"] for job in payload["jobs"]] == ["legacy", "gap_communicated"]
    assert payload["jobs"][0]["evaluation_run_id"] != payload["jobs"][1]["evaluation_run_id"]
    report = payload["report"]
    assert report["experiment"]["planned_changes"] == [{
        "item": "partial_gap_communication",
        "baseline": "legacy", "candidate": "gap_communicated",
    }]
    assert report["experiment"]["comparable"] is True
    partial = next(row for row in report["cases"]
                   if row["expected"] and row["expected"].get("kind") == "partial")
    assert partial["business_change"] == "fixed"
    assert "coverage" not in partial["baseline_output"]
    assert "coverage" in partial["candidate_output"]
    assert "check_failed:missing_scope_communicated" in partial["reasons"]["baseline"]
    # 数据源失败案例：两种变体都不得把它当零行；合法零行/统计零值/正常案例保持同正确。
    failed = next(row for row in report["cases"]
                  if row["expected"] and row["expected"].get("kind") == "source_failed")
    assert failed["baseline_output"]["status"] == failed["candidate_output"]["status"] == "failed"
    assert len(report["business_changes"]["same_correct"]) == 5
    assert report["review"] == []  # 正常 paired 不进待复核，演示无退化/缺口


def test_cli_demo_answer_stage_with_variants(tmp_path, capsys):
    assert main(["demo", "--root", str(tmp_path), "--stage", "query_answer"]) == 0
    payload = _payload(capsys)
    assert payload["stage"] == "query_answer"
    report = payload["report"]
    # 回答阶段计划变化记录两侧实际选择与录制来源（合成对）。
    assert report["experiment"]["planned_changes"] == [{
        "item": "answer_recording_variant",
        "baseline": "legacy", "candidate": "gap_communicated",
        "baseline_source": "synthetic", "candidate_source": "synthetic",
    }]
    changes = report["business_changes"]
    # 一对修复（部分缺口、失败冒充零行）+ 一对退化（合法零行被说成成功）。
    assert len(changes["fixed"]) == 2 and len(changes["regressed"]) == 1
    fixed = next(row for row in report["cases"] if row["business_change"] == "fixed")
    assert fixed["baseline_output"]["status"] != fixed["candidate_output"]["status"]
    degraded = next(row for row in report["cases"] if row["business_change"] == "regressed")
    assert "check_failed:status_cited" in degraded["reasons"]["candidate"]
    open_row = next(row for row in report["cases"] if row["relation"] == "unscored_both")
    assert open_row["candidate_output"]["shape"] == "open_text"
    baseline_versions = report["experiment"]["baseline"]["versions"]
    assert baseline_versions["variant"] == "legacy"
    assert baseline_versions["recordings"]  # 每案例录制摘要（digest+shape）随快照保存


def test_cli_report_reopens_the_same_conclusion_without_replay(tmp_path, capsys):
    main(["demo", "--root", str(tmp_path)])
    payload = _payload(capsys)
    jobs = payload["jobs"]
    assert main(["report", "--root", str(tmp_path),
                 "--baseline-job", jobs[0]["job_id"], "--candidate-job", jobs[1]["job_id"]]) == 0
    reopened = _payload(capsys)
    assert reopened["report"] == payload["report"]  # 重开结论一致，不触发重放
