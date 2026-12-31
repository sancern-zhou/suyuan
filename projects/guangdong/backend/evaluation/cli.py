"""Run via projects/guangdong/scripts/evaluate_monitoring.py from a trusted operator shell."""
import argparse
import asyncio
import json
from collections import Counter
from contextlib import AsyncExitStack

from app.agent.evaluation import EvaluationStore
from app.agent.evaluation.runner import read_case_scores

from . import automatic, monitoring_eval as gd


def report(store, run_id):
    run = store.get("run", run_id)
    ds = store.get("dataset", run["dataset_id"])
    cases = {case["id"]: case for case in ds["cases"]}
    scores = read_case_scores(store, run, set(cases))
    counts = Counter()
    groups = {}
    review = []
    for key, score in scores.items():
        status = score["status"]
        passed = score["metrics"].get("pass") == 1
        counts[status] += 1
        group = groups.setdefault(cases[key]["group"], {"total": 0, "scored": 0, "passed": 0})
        group["total"] += 1
        group["scored"] += int(status == "scored")
        group["passed"] += int(passed)
        if not passed:
            info = score["details"]
            review.append({"id": key, "status": status, "checks": info.get("failed_checks", []),
                           "reason": info.get("reason") or info.get("error_type")})
    return {"run_id": run_id, "dataset_id": run["dataset_id"], "stage": run["manifest"]["output_stage"],
            "evaluator": run["manifest"]["evaluator"], "counts": dict(counts), "groups": groups,
            "review": review, "duration_ms": run["duration_ms"]}


def diff(store, args):
    result = gd.compare(store, args.baseline, args.candidate, planned={args.change})
    changes = {}
    for item in result.cases:
        change = item["relation"]
        if change == "paired":
            delta = item["metric_deltas"]["pass"]
            change = "improved" if delta > 0 else "regressed" if delta < 0 else "unchanged"
        changes.setdefault(change, []).append(item["case_id"])
    return {"baseline": args.baseline, "candidate": args.candidate, "total": result.total_cases,
            "paired": result.paired_count, "changes": changes, "paired_deltas": result.deltas}


async def execute(store, args):
    if args.action == "feedback":
        return await gd.run_frozen(store, stage="query_feedback", versions={"tool_code": args.revision},
                                   snapshot={"fixture": gd.dataset()["source"], "mode": "offline"})
    from app.agent.evaluation.context_model import LLMContextModel
    async with AsyncExitStack() as stack:
        async def open_model(provider, model):
            return await stack.enter_async_context(LLMContextModel.open(
                provider=provider, model=model, temperature=0, max_requests=len(gd.dataset()["cases"])))
        candidate = await open_model(args.provider, args.model)
        judge = await open_model(args.judge_provider, args.judge_model) if args.judge_model else None
        return await automatic.run_answers(store, args.feedback, candidate, judge)


def main(argv=None):
    parser = argparse.ArgumentParser(description="广东监测问数冻结评测")
    parser.add_argument("--owner", required=True)
    actions = parser.add_subparsers(dest="action", required=True)
    feedback = actions.add_parser("feedback")
    feedback.add_argument("--revision", required=True)
    answer = actions.add_parser("answer")
    for key in ("feedback", "provider", "model"):
        answer.add_argument("--" + key, required=True)
    answer.add_argument("--judge-provider")
    answer.add_argument("--judge-model")
    actions.add_parser("report").add_argument("--run", required=True)
    compare = actions.add_parser("compare")
    compare.add_argument("--baseline", required=True)
    compare.add_argument("--candidate", required=True)
    compare.add_argument("--change", required=True, choices=["candidate", "tool_code"])
    args = parser.parse_args(argv)
    if args.action == "answer" and bool(args.judge_provider) != bool(args.judge_model):
        parser.error("评审服务商与模型必须同时提供")
    if args.action == "feedback" and not args.revision.strip():
        parser.error("请输入工具代码版本")
    from config.settings import settings
    from app.utils.path_config import get_data_registry
    if settings.project_id != "guangdong" or not args.owner.strip():
        parser.error("请核对 PROJECT=guangdong 和 owner")
    store = EvaluationStore(get_data_registry() / "evaluations", "guangdong", args.owner)
    if args.action == "compare":
        data = diff(store, args)
        failed = not data["paired"] or any(data["changes"].get(k) for k in ("regressed", "lost_scoring"))
    else:
        run_id = args.run if args.action == "report" else asyncio.run(execute(store, args))
        data = report(store, run_id)
        failed = bool(data["review"])
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return int(failed)
