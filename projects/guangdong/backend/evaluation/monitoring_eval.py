"""广东监测问数的冻结证据和双阶段判据。仅在隔离评测进程回放。"""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.agent.evaluation.contracts import CaseScore, EvaluationTarget, EvaluatorVersion, RunManifest


def dataset():
    return json.loads(Path(__file__).with_name("monitoring_v1.json").read_text(encoding="utf-8"))


def manifest(stage, versions):
    if stage not in ("query_feedback", "query_answer"):
        raise ValueError(stage)
    return RunManifest(
        target=EvaluationTarget("task_result", "guangdong_monitoring"),
        evaluator=EvaluatorVersion("gd_" + stage, "1"),
        output_stage=stage, versions=versions,
    )


def replay_input(case):
    return deepcopy({key: case[key] for key in ("question", "params", "source", "tool")})


async def replay(inputs, directory):
    """Feed frozen platform responses to production wrappers. No live fallback."""
    from app.agent.memory.session_memory import SessionMemory
    from app.agent.tool_adapter import _standardize_tool_result
    from app.services.gd_suncere_api_client import GDSuncereAPIClient
    from app.tools.guangdong.city_standard_report import tool as city
    from app.tools.guangdong.station_statistics import service, tool as station
    from app.tools.query.query_gd_suncere import tool as gd, tool_wrapper as w

    tools = {
        "query_gd_suncere_city_hour": w.QueryGDSuncereCityHourTool,
        "query_gd_suncere_city_publish": w.QueryGDSuncereCityPublishTool,
        "query_gd_suncere_city_rank": w.QueryGDSuncereCityRankTool,
        "query_gd_suncere_data_center_publish": w.QueryGDSuncereDataCenterPublishTool,
        "query_city_standard_yoy_report": city.QueryCityStandardYoyReportTool,
        "query_station_ranking_statistics": station.QueryStationRankingStatisticsTool,
        "query_station_alarm_logs": station.QueryStationAlarmLogsTool,
    }
    calls = []

    def request(endpoint, payload, **kwargs):
        calls.append({"endpoint": endpoint, "params": dict(payload)})
        if len(calls) > 1:
            raise RuntimeError("No further frozen response")
        return deepcopy(inputs["source"])

    client = object.__new__(GDSuncereAPIClient)
    client._make_request = request

    def save(data, **kwargs):
        return "sessions/gd_eval/data/synthetic.json"

    context = SimpleNamespace(session_id="gd_eval", save_data=save,
                              data_manager=SimpleNamespace(save_data=save))
    name, params = inputs["tool"], inputs["params"]
    with (patch.object(city, "get_gd_suncere_api_client", return_value=client),
          patch.object(service, "get_gd_suncere_api_client", return_value=client),
          patch.object(gd, "get_gd_suncere_api_client", return_value=client)):
        raw = await tools[name]().execute(context=context, **params)
    session = SessionMemory("gd_eval", base_dir=directory, use_llm_compression=False)
    session.add_user_message(inputs["question"])
    std = _standardize_tool_result(name, deepcopy(raw), 0.1)
    session.add_streaming_tool_results([dict(tool_name=name, tool_input=params, tool_use_id="gd_call",
                                             result=std, is_error=raw.get("status") == "failed")])
    blocks = [b for m in session.get_messages_for_llm() if isinstance(m.get("content"), list)
              for b in m["content"] if b.get("tool_use_id") == "gd_call" and b["type"] == "tool_result"]
    return {"calls": calls, "raw": raw, "visible": json.loads(blocks[0]["content"]) if blocks else {}}


def equal(value, expected):
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        return type(value) in (int, float) and value == expected
    return type(value) is type(expected) and value == expected


def matches(obj, path, expected):
    # Metric labels may contain a decimal point, e.g. PM2.5.
    while isinstance(obj, (list, dict)):
        if isinstance(obj, dict) and path in obj:
            return equal(obj[path], expected)
        key, sep, path = path.partition(".")
        if not sep:
            return isinstance(obj, dict) and key not in obj and expected == {"absent": True}
        if isinstance(obj, list) and key.isdigit() and int(key) < len(obj):
            obj = obj[int(key)]
        elif isinstance(obj, dict) and key in obj:
            obj = obj[key]
        else:
            break
    return False


def score_feedback(case, output):
    expected = case["oracle"]
    calls = output["calls"]
    raw, view = output["raw"], output["visible"]
    checks = {
        "request": len(calls) == 1 and calls[0]["endpoint"].endswith(expected["endpoint"])
                   and all(equal(calls[0]["params"].get(k), v) for k, v in expected["params"].items()),
        "status": all(r.get("status") == expected["status"] and
                      r.get("success") is (expected["status"] != "failed") for r in (raw, view)),
        "facts": all(matches(raw, path, val) for path, val in expected["fields"].items()),
        "visible": all(matches(view, path, val) for path, val in expected["fields"].items())
                   and bool(view.get("summary")) and expected["warning"] in view["summary"],
    }
    return CaseScore(metrics={**{k: float(v) for k, v in checks.items()}, "pass": float(all(checks.values()))},
                     details={"failed_checks": [k for k, v in checks.items() if not v],
                              "group": case["group"], "observed_status": raw.get("status")})


def score_answer(case, annotation):
    """Score independent human extraction, never search free text for numbers."""
    if (not annotation or not annotation.get("evidence_ref") or annotation.get("reviewed") is not True
            or type(annotation.get("scope_correct")) is not bool
            or type(annotation.get("unsupported_claims")) is not bool):
        return CaseScore(status="unknown", details={"reason": "unverified_answer"})
    if annotation.get("refused") is True:
        return CaseScore(metrics={"pass": 0.0}, details={"failed_checks": ["refused"],
                         "evidence_ref": annotation["evidence_ref"]})
    if not isinstance(annotation.get("claims"), dict):
        return CaseScore(status="unsupported", details={"reason": "requires_manual_review"})
    expected = case["oracle"]["answer"]
    claims = annotation["claims"]
    wrong = [k for k, v in expected.items() if k not in claims or not equal(claims[k], v)]
    if annotation.get("scope_correct") is not True:
        wrong.append("scope")
    if annotation.get("unsupported_claims") is not False:
        wrong.append("unsupported_claims")
    return CaseScore(metrics={"pass": float(not wrong)},
                     details={"failed_checks": wrong, "evidence_ref": annotation["evidence_ref"]})


def compare(store, baseline, candidate, *, planned):
    """Allow only a named version change on a common evidence snapshot."""
    from app.agent.evaluation.runner import compare_runs

    if baseline == candidate or not planned:
        raise ValueError("需要两次运行和声明的实验变量")
    left, right = (store.get("run", run_id) for run_id in (baseline, candidate))
    if left["snapshot_id"] != right["snapshot_id"]:
        raise ValueError("证据快照不同")
    a, b = (r["manifest"]["versions"] for r in (left, right))
    if set(a) != set(b) or {k for k in a if a[k] != b[k]} != set(planned):
        raise ValueError("实际版本变化与计划不一致")
    return compare_runs(store, baseline, candidate)


async def run_frozen(store, *, stage, versions, snapshot, annotations=None):
    """Run in an isolated evaluation worker. Caller supplies the authorized owner store."""
    import asyncio
    import tempfile
    from app.agent.evaluation.runner import run_evaluation

    if store.project_id != "guangdong":
        raise ValueError("监测冻结集仅供广东项目评测")
    identity = manifest(stage, versions)
    ds = dataset()
    if not snapshot or (stage == "query_answer" and annotations is None):
        raise ValueError("请指定实验条件，回答阶段还需提供复核记录")
    if annotations is not None and (stage != "query_answer" or
                                    set(annotations) - {c["id"] for c in ds["cases"]}):
        raise ValueError("复核记录与当前阶段或冻结集不符")
    dataset_id = await asyncio.to_thread(store.put, "dataset", ds)
    snapshot_id = await asyncio.to_thread(store.put, "snapshot", snapshot)

    async def execute(case, _snapshot):
        if stage == "query_answer":
            return annotations.get(case["id"])
        with tempfile.TemporaryDirectory(prefix="gd-qa-") as tmp:
            return await replay(replay_input(case), Path(tmp))

    return await run_evaluation(store, dataset_id, snapshot_id, execute,
                                score_feedback if stage == "query_feedback" else score_answer,
                                manifest=identity, continue_on_case_error=True)
