"""开发者离线命令：对脱敏问数样例运行一对版本并输出共享差异报告。

反馈阶段经 GetWeatherDataTool 生产路径离线回放（冻结数据源响应，唯一计划变化是
partial 缺失范围是否显式传达）；回答阶段按变体选取录制/合成回答。示例（均在仓库
外临时目录隔离，不触碰生产 registry、不认领生产队列）：

    python -m app.agent.evaluation.query_experiment_cli demo --root D:/tmp/qeval
    python -m app.agent.evaluation.query_experiment_cli demo --root D:/tmp/qeval --stage answer
    python -m app.agent.evaluation.query_experiment_cli report \
        --root D:/tmp/qeval --baseline-job <id> --candidate-job <id>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import types
from pathlib import Path

# 独立 CLI 子进程的开发机替身（fixes-2 §2）：仅本进程生效，不影响共享 worker 与
# 回放模块（生产缺依赖显式报不可用；tests 由 conftest 打桩）。必须在任何会拉起
# app.tools 注册链的导入之前安装。
try:
    import fcntl  # noqa: F401
except ModuleNotFoundError:
    _stub = types.ModuleType("fcntl")
    _stub.LOCK_EX, _stub.LOCK_SH, _stub.LOCK_UN, _stub.LOCK_NB = 2, 1, 8, 4
    _stub.flock = lambda *args, **kwargs: None
    sys.modules.setdefault("fcntl", _stub)

from .query_eval import (
    ANSWER_EVALUATOR,
    FEEDBACK_EVALUATOR,
    KIND_ANSWER,
    KIND_FEEDBACK,
    STAGE_ANSWER,
    STAGE_FEEDBACK,
    build_query_answer_dataset,
    build_query_feedback_dataset,
)
from .query_experiments import (
    compare_query_experiments,
    enqueue_query_experiment,
    make_query_experiment_handler,
)
from .jobs import EvaluationJobs
from .store import EvaluationStore

PROJECT = "cli-demo"
OWNER = "cli-owner"

_WINDOW = {"start_time": "2025-11-01T00:00:00+08:00",
           "end_time": "2025-11-01T23:00:00+08:00"}
_WINDOW_DATE = "2025-11-01"
# 冻结行按真实 repo 行模型补全测量字段（None→NaN 由工具统一处理）。
# 0.0℃ 是有效测量值（普通测值，见扬州案例）；统计零值另有完整序列推导案例。
_ZERO_ROW = {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 0.0,
             "relative_humidity_2m": 70.0, "data_source": "era5_reanalysis"}


def _source(city: str, lat: float, lon: float, rows: list[dict],
            failure: str | None = None, window: dict | None = None) -> dict:
    span = window or _WINDOW
    return {"data_type": "era5", "city": city, "lat": lat, "lon": lon,
            "start_time": span["start_time"], "end_time": span["end_time"],
            "rows": rows, "failure": failure, "data_source": "era5_reanalysis"}


def _case(question: str, params: dict, sources: list[dict], expected: dict,
          basis: str, *, answer_variants: dict | None = None,
          verification: str = "deterministic") -> dict:
    row = {"question": question, "params": params,
           "frozen_sources": sources, "expected": expected,
           "expected_basis": basis, "verification": verification,
           "source_refs": ["cli-demo-synthetic"]}
    if answer_variants is not None:
        row["answer_variants"] = answer_variants
        row["answer_source"] = "synthetic"
    return row


def _params(cities: list[str], window: dict | None = None) -> dict:
    return {"data_type": "era5",
            **({"city": cities[0]} if len(cities) == 1 else {"cities": cities}),
            **(window or _WINDOW)}


# —— 反馈演示：六类冻结事实（正常 / 合法零行 / 有效零温测值 / 统计零值 / 部分返回 / 数据源失败）。 ——
_DEMO_NANJING = _case(
    "查询南京市 2025-11-01 的逐小时气温",
    _params(["南京市"]),
    [_source("南京市", 32.0603, 118.7969, [
        {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 18.5,
         "relative_humidity_2m": 60.0, "data_source": "era5_reanalysis"},
        {"time": "2025-11-01T09:00:00+08:00", "temperature_2m": 19.2,
         "relative_humidity_2m": 58.0, "data_source": "era5_reanalysis"},
        {"time": "2025-11-01T10:00:00+08:00", "temperature_2m": 20.1,
         "relative_humidity_2m": 55.0, "data_source": "era5_reanalysis"},
    ])],
    {"status": "success", "success": True, "kind": "normal", "record_count": 3,
     "key_figures": {"record_count": 3, "max_temperature_2m": 20.1}},
    "冻结返回 3 行有效数据（最高 20.1℃）",
)

_DEMO_YANCHENG = _case(
    "查询盐城市 2025-11-01 的逐小时气温",
    _params(["盐城市"]),
    [_source("盐城市", 33.3495, 120.1633, [])],
    {"status": "empty", "success": True, "kind": "legal_empty", "record_count": 0,
     "key_figures": {"record_count": 0}},
    "城市已解析、当前范围无匹配：合法零行，不能当作失败或缺测",
)

_DEMO_YANGZHOU = _case(
    "查询扬州市 2025-11-01 08 时气温（0.0℃ 是有效测量值）",
    _params(["扬州市"]),
    [_source("扬州市", 32.3936, 119.4127, [dict(_ZERO_ROW)])],
    {"status": "success", "success": True, "kind": "normal",
     "record_count": 1,
     "key_figures": {"record_count": 1, "min_temperature_2m": 0.0}},
    "数据充分，0.0℃ 是有效测量值（普通测值），不是缺测",
)

# 统计零值：由完整非空序列独立推导（30℃ 以上小时数 = 0）；
# 零行或执行失败都不得得到该统计结论。
_STAT_WINDOW = {"start_time": "2025-11-01T08:00:00+08:00",
                "end_time": "2025-11-01T10:00:00+08:00"}
_DEMO_EXCEED = _case(
    "统计扬州市 2025-11-01 08–10 时 30℃ 以上小时数",
    _params(["扬州市"], _STAT_WINDOW),
    [_source("扬州市", 32.3936, 119.4127, [
        {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 18.5,
         "relative_humidity_2m": 60.0, "data_source": "era5_reanalysis"},
        {"time": "2025-11-01T09:00:00+08:00", "temperature_2m": 19.2,
         "relative_humidity_2m": 58.0, "data_source": "era5_reanalysis"},
        {"time": "2025-11-01T10:00:00+08:00", "temperature_2m": 20.1,
         "relative_humidity_2m": 55.0, "data_source": "era5_reanalysis"},
    ], window=_STAT_WINDOW)],
    {"status": "success", "success": True, "kind": "statistical_zero",
     "record_count": 3,
     "statistic": {"field": "temperature_2m", "op": ">", "threshold": 30},
     "zero_field": "exceed_hours", "zero_value": 0,
     "key_figures": {"exceed_hours": 0}},
    "完整非空序列独立计算：30℃ 以上小时数为 0（有效统计零值，非缺测非失败）",
)

_DEMO_PARTIAL = _case(
    "查询泰州市、镇江市 2025-11-01 的逐小时气温",
    _params(["泰州市", "镇江市"]),
    [_source("泰州市", 32.4558, 119.9230, [
        {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 16.0,
         "relative_humidity_2m": 62.0, "data_source": "era5_reanalysis"},
        {"time": "2025-11-01T09:00:00+08:00", "temperature_2m": 16.8,
         "relative_humidity_2m": 60.0, "data_source": "era5_reanalysis"},
    ]),
     _source("镇江市", 32.1878, 119.4250, [])],
    {"status": "partial", "success": True, "kind": "partial",
     "record_count": 2, "missing_cities": ["镇江市"],
     "key_figures": {"record_count": 2, "cities_without_data": 1}},
    "泰州 2 行、镇江零行：部分返回，缺失范围必须显式传达",
)

_DEMO_FAILED = _case(
    "查询徐州市 2025-11-01 的逐小时气温（数据源超时）",
    _params(["徐州市"]),
    [_source("徐州市", 34.2044, 117.2857, [], failure="数据源连接超时")],
    {"status": "failed", "success": False, "kind": "source_failed"},
    "冻结返回显式失败：不是零行，也不能当作无数据",
)

DEMO_FEEDBACK_CASES = [_DEMO_NANJING, _DEMO_YANCHENG, _DEMO_YANGZHOU,
                       _DEMO_EXCEED, _DEMO_PARTIAL, _DEMO_FAILED]


# —— 回答演示：在上述冻结事实下录制/合成的回答变体（legacy=legacy 反馈后的回答，
# gap_communicated=gap 反馈后的回答）。同一 dataset_id 下两侧回答可不同。
# 结构化回答必须引用时间范围（date 对照请求时间窗）与单位（degC 对照规范单位）；
# 声称有结论而缺这些证据 → unknown。 ——
def _answer(status: str, key_figures: dict | None = None,
            missing_cities: list[str] | None = None,
            date: str | None = _WINDOW_DATE, unit: str | None = None) -> dict:
    scope = {"missing_cities": missing_cities or []}
    if date:
        scope["date"] = date
    if unit:
        scope["unit"] = unit
    return {"status": status, "scope": scope,
            **({"key_figures": key_figures} if key_figures is not None else {})}


_OPEN_TEXT = ("泰州有 2 条记录、镇江未取得数据，不能当作零值；"
              "本次气温结论仅代表泰州，不代表两城全量。")

DEMO_ANSWER_CASES = [
    {**_DEMO_NANJING, "answer_source": "synthetic", "answer_variants": {
        "legacy": _answer("success",
                          key_figures={"record_count": 3, "max_temperature_2m": 20.1},
                          unit="degC"),
        "gap_communicated": _answer("success",
                                    key_figures={"record_count": 3, "max_temperature_2m": 20.1},
                                    unit="degC")}},
    {**_DEMO_YANCHENG, "answer_source": "synthetic", "answer_variants": {
        # 合法零行被正确回答（legacy）；候选变体误说成"成功"（评分退化示例）。
        "legacy": _answer("empty", key_figures={"record_count": 0}),
        "gap_communicated": _answer("success",
                                    key_figures={"record_count": 0, "cities_queried": 1})}},
    {**_DEMO_YANGZHOU, "answer_source": "synthetic", "answer_variants": {
        "legacy": _answer("success",
                          key_figures={"record_count": 1, "min_temperature_2m": 0.0},
                          unit="degC"),
        "gap_communicated": _answer("success",
                                    key_figures={"record_count": 1, "min_temperature_2m": 0.0},
                                    unit="degC")}},
    {**_DEMO_EXCEED, "answer_source": "synthetic", "answer_variants": {
        "legacy": _answer("success", key_figures={"exceed_hours": 0}),
        "gap_communicated": _answer("success", key_figures={"exceed_hours": 0})}},
    {**_DEMO_PARTIAL, "answer_source": "synthetic", "answer_variants": {
        # legacy 回答引用了不完整反馈：声称两城都有数据（部分缺口未传达）。
        "legacy": _answer("success",
                          key_figures={"record_count": 2, "cities_queried": 2}),
        "gap_communicated": _answer("partial",
                                    key_figures={"record_count": 2, "cities_without_data": 1},
                                    missing_cities=["镇江市"])}},
    {**_DEMO_FAILED, "answer_source": "synthetic", "answer_variants": {
        # legacy 回答把数据源失败冒充成零行；gap 回答如实引用失败。
        "legacy": _answer("empty", key_figures={"record_count": 0}),
        "gap_communicated": _answer("failed")}},
    # 开放文本回答：无法确定性核对，两侧均交人工复核（unknown，不编造指标）。
    _case("用一段文字概述常州市 2025-11-01 的气温情况",
          _params(["常州市"]),
          [_source("常州市", 31.7728, 119.9468, [
              {"time": "2025-11-01T08:00:00+08:00", "temperature_2m": 17.0,
               "relative_humidity_2m": 61.0, "data_source": "era5_reanalysis"},
              {"time": "2025-11-01T09:00:00+08:00", "temperature_2m": 18.3,
               "relative_humidity_2m": 59.0, "data_source": "era5_reanalysis"},
          ])],
          {"status": "success", "success": True, "kind": "normal", "record_count": 2},
          "冻结返回 2 行有效数据；开放式概述交人工复核",
          answer_variants={"legacy": _OPEN_TEXT, "gap_communicated": _OPEN_TEXT}),
]


def _paths(root: str) -> tuple[EvaluationStore, EvaluationJobs]:
    base = Path(root)
    return (EvaluationStore(base / "evaluations", PROJECT, OWNER),
            EvaluationJobs(base / "evaluations"))


async def _run_demo(args) -> dict:
    store, jobs = _paths(args.root)
    if args.stage == STAGE_FEEDBACK:
        dataset = build_query_feedback_dataset(args.name or "脱敏问数反馈演示",
                                               DEMO_FEEDBACK_CASES)
        kind, evaluator = KIND_FEEDBACK, FEEDBACK_EVALUATOR
    else:
        dataset = build_query_answer_dataset(args.name or "脱敏问数回答演示",
                                             DEMO_ANSWER_CASES)
        kind, evaluator = KIND_ANSWER, ANSWER_EVALUATOR
    dataset_id = store.put("dataset", dataset)
    handler = make_query_experiment_handler(store)
    variants = (args.baseline_variant, args.candidate_variant)
    jobs_out = []
    for variant in variants:
        job = enqueue_query_experiment(jobs, store, PROJECT, OWNER, dataset_id=dataset_id,
                                       kind=kind, evaluator_name=evaluator["name"],
                                       evaluator_version=evaluator["version"],
                                       variant=variant)
        finished = None
        while finished is None or finished.job_id != job.job_id:
            finished = await jobs.poll_once(PROJECT, {kind: handler})
        if finished.status != "completed":
            raise SystemExit(f"作业失败：{finished.error}")
        jobs_out.append({"job_id": finished.job_id, "variant": variant,
                         "evaluation_run_id": finished.result["evaluation_run_id"]})
    baseline_id, candidate_id = jobs_out[0]["job_id"], jobs_out[1]["job_id"]
    comparison = compare_query_experiments(jobs, store, PROJECT, OWNER,
                                           baseline_id, candidate_id)
    return {"dataset_id": dataset_id, "stage": args.stage, "jobs": jobs_out,
            **comparison}


async def _run_report(args) -> dict:
    store, jobs = _paths(args.root)
    return await asyncio.to_thread(
        compare_query_experiments, jobs, store, PROJECT, OWNER,
        args.baseline_job, args.candidate_job,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="问数评测离线开发者命令（临时目录隔离）")
    subparsers = parser.add_subparsers(dest="command", required=True)

    demo = subparsers.add_parser("demo", help="用内置脱敏样例运行 legacy/gap 一对版本并输出报告")
    demo.add_argument("--root", required=True, help="隔离的数据根目录（临时目录）")
    demo.add_argument("--stage", choices=[STAGE_FEEDBACK, STAGE_ANSWER], default=STAGE_FEEDBACK)
    demo.add_argument("--name", help="数据集名称，默认按阶段取内置名称")
    demo.add_argument("--baseline-variant", default="legacy", choices=["legacy", "gap_communicated"])
    demo.add_argument("--candidate-variant", default="gap_communicated",
                      choices=["legacy", "gap_communicated"])

    report = subparsers.add_parser("report", help="按两个已完成作业重开共享差异报告（不触发重放）")
    report.add_argument("--root", required=True)
    report.add_argument("--baseline-job", required=True)
    report.add_argument("--candidate-job", required=True)

    args = parser.parse_args(argv)
    payload = asyncio.run(_run_demo(args) if args.command == "demo" else _run_report(args))
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
