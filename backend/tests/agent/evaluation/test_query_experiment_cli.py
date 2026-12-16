"""问数评测 CLI：report 子命令按两个已完成作业重开共享差异报告（临时目录隔离）。

CLI 不再内置演示样例；作业由测试按真实队列路径（导入数据集 → 提交两侧变体 → 轮询）
生成，再调用 report 子命令核对结论一致且不触发重放。
"""
import asyncio
import json

from app.agent.evaluation.jobs import EvaluationJobs
from app.agent.evaluation.query_eval import (
    ANSWER_EVALUATOR,
    FEEDBACK_EVALUATOR,
    KIND_FEEDBACK,
    build_query_feedback_dataset,
)
from app.agent.evaluation.query_experiment_cli import PROJECT, OWNER, main
from app.agent.evaluation.query_experiments import (
    compare_query_experiments,
    enqueue_query_experiment,
    make_query_experiment_handler,
)
from app.agent.evaluation.store import EvaluationStore
from tests.agent.evaluation.query_case_fixtures import FEEDBACK_CASES


def _payload(capsys) -> dict:
    """stdout 里混有结构化日志行；从第一个以 { 开头的行解析 JSON 输出。"""
    lines = capsys.readouterr().out.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("{"))
    return json.loads("\n".join(lines[start:]))


def _seed_finished_pair(root) -> tuple[EvaluationStore, EvaluationJobs, list[dict]]:
    """按 CLI 的 PROJECT/OWNER 作用域跑完 legacy/gap 两侧，返回作业列表。"""
    store = EvaluationStore(root / "evaluations", PROJECT, OWNER)
    jobs = EvaluationJobs(root / "evaluations")
    dataset_id = store.put("dataset", build_query_feedback_dataset("报告重开集", FEEDBACK_CASES))
    handler = make_query_experiment_handler(store)

    async def _run() -> list[dict]:
        finished = []
        for variant in ("legacy", "gap_communicated"):
            job = enqueue_query_experiment(
                jobs, store, PROJECT, OWNER, dataset_id=dataset_id,
                kind=KIND_FEEDBACK, evaluator_name=FEEDBACK_EVALUATOR["name"],
                evaluator_version=FEEDBACK_EVALUATOR["version"], variant=variant,
            )
            done = None
            while done is None or done.job_id != job.job_id:
                done = await jobs.poll_once(PROJECT, {KIND_FEEDBACK: handler})
            assert done.status == "completed", done.error
            finished.append({"job_id": done.job_id, "variant": variant,
                             "evaluation_run_id": done.result["evaluation_run_id"]})
        return finished

    return store, jobs, asyncio.run(_run())


def test_cli_report_reopens_the_same_conclusion_without_replay(tmp_path, capsys):
    store, jobs, finished = _seed_finished_pair(tmp_path)
    expected = compare_query_experiments(jobs, store, PROJECT, OWNER,
                                         finished[0]["job_id"], finished[1]["job_id"])

    assert main(["report", "--root", str(tmp_path),
                 "--baseline-job", finished[0]["job_id"],
                 "--candidate-job", finished[1]["job_id"]]) == 0
    reopened = _payload(capsys)
    assert reopened["stage"] == expected["stage"]
    # 重开结论一致，不触发重放。
    assert reopened["report"]["cases"] == expected["report"]["cases"]
    assert reopened["report"]["business_changes"] == expected["report"]["business_changes"]
    assert reopened["report"]["experiment"] == expected["report"]["experiment"]


def test_cli_has_no_builtin_demo_data():
    """内置演示样例已移除：CLI 只保留 report 子命令，不再携带任何夹具。"""
    import app.agent.evaluation.query_experiment_cli as cli

    assert not hasattr(cli, "DEMO_FEEDBACK_CASES")
    assert not hasattr(cli, "DEMO_ANSWER_CASES")
    with __import__("pytest").raises(SystemExit):
        main(["demo", "--root", "unused"])
