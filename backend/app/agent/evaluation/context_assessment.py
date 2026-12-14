"""Deterministic checks and metrics for an authorized session's context trace."""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from collections.abc import Mapping
from pathlib import Path

from app.services.context_trajectory import ContextTrajectoryStore, is_trajectory_record_id
from app.services.model_trajectory import ModelTrajectoryStore
from app.utils.path_config import get_sessions_dir

EVALUATOR_NAME = "context_trajectory_checks"
EVALUATOR_VERSION = "3"
_MAX_RUN_STEPS = 1000
_MAX_SESSION_SCAN = 5000
_MAX_FINDING_EXAMPLES = 50
_MAX_CHILD_RUNS = 100
_MAX_WORKFLOW_FILES = 50
_MAX_WORKFLOW_FILE_BYTES = 8 * 1024 * 1024
_MAX_WORKFLOW_SCAN_BYTES = 32 * 1024 * 1024
_MAX_RESULT_STATUS_CHARS = 65_536
_MAX_RESULT_DEPTH = 3
_RESULT_STATUS_ALIASES = {
    "success": "success", "succeeded": "success", "completed": "success", "ok": "success",
    "empty": "empty", "no_data": "empty",
    "partial": "partial",
    "failed": "failed", "failure": "failed", "error": "failed", "invalid_result": "failed",
    "created": "created",
    "cancelled": "cancelled", "canceled": "cancelled",
}
_EXECUTION_STATUS_ALIASES = {
    "success": "succeeded", "succeeded": "succeeded", "completed": "succeeded",
    "failed": "failed", "failure": "failed", "error": "failed",
    "cancelled": "cancelled", "canceled": "cancelled",
    "blocked": "blocked", "pending": "pending", "queued": "pending", "running": "running",
}
#: 两次调用之间出现这些事件，说明模型可见的历史已被改写或用户已介入，
#: 原样重调不能再判定为冗余。
_HISTORY_RESET_EVENTS = frozenset({"compaction_finished", "steering_applied"})


def _finding(step: dict, key: str, status: str, **evidence) -> dict:
    return {"step_id": step.get("step_id"), "check": key, "status": status, "evidence": evidence}


def _matches_step(model: dict, step: dict) -> bool:
    return (
        model.get("session_id") == step["session_id"]
        and model.get("run_id") == step["run_id"]
        and model.get("context_step_id") == step["step_id"]
    )


def _tokens(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _model_metrics(model: dict, event: dict, *, linked: bool) -> dict:
    requests = model.get("provider_requests") or []
    usage = (model.get("response") or {}).get("usage") or {}
    input_tokens = _tokens(usage.get("input_tokens"))
    output_tokens = _tokens(usage.get("output_tokens"))
    cache_read = _tokens(usage.get("cache_read_input_tokens"))
    cache_write = _tokens(usage.get("cache_creation_input_tokens"))
    if input_tokens is not None and model.get("token_usage_mode") == "anthropic":
        input_tokens += (cache_read or 0) + (cache_write or 0)
    # A compatibility gateway can report placeholder zeros. A terminal request
    # with positive input and a genuine zero output is still measurable.
    usage_known = (
        model.get("status") in {"completed", "cancelled", "failed"}
        and input_tokens is not None and input_tokens > 0 and output_tokens is not None
    )
    observation = {
        "request_id": event.get("request_id"),
        "linked": linked,
        "session_id": model.get("session_id"),
        "run_id": model.get("run_id"),
        "source": event.get("source") or model.get("source"),
        "tool_call_id": event.get("tool_call_id") or model.get("tool_call_id") or model.get("parent_tool_call_id"),
        "status": model.get("status"),
        "provider": model.get("provider"),
        "model": model.get("model"),
        "duration_ms": model.get("duration_ms"),
        "provider_requests_observed": len(requests),
        "provider_requests_truncated": bool(model.get("provider_requests_truncated")),
        "provider_request_missing": bool(model.get("provider_request_missing")),
        "usage_reported": usage_known,
    }
    if usage_known:
        observation["usage"] = {
            "input_tokens": input_tokens, "output_tokens": output_tokens,
            "cache_read_input_tokens": cache_read, "cache_creation_input_tokens": cache_write,
        }
    return observation


def _model_observation(step: dict, event: dict, model: dict | None) -> tuple[dict, list[dict]]:
    request_id = event.get("request_id")
    linked = model is not None and _matches_step(model, step)
    model = model if linked else {}
    observation = _model_metrics(model, event, linked=linked)
    requests = model.get("provider_requests") or []
    budgets = model.get("budget_checks") or []
    findings = [_finding(step, "model_call_link", "pass" if linked else "unknown", request_id=request_id)]
    findings.append(_finding(
        step, "provider_payload_observed", "pass" if requests else "unknown", request_id=request_id,
        payload_sha256=[request["payload_sha256"] for request in requests],
    ))
    if any(check.get("within_budget") is False for check in budgets):
        budget_status = "fail"
    elif budgets and not model.get("budget_checks_truncated"):
        budget_status = "pass"
    else:
        budget_status = "unknown"
    findings.append(_finding(step, "request_budget", budget_status, request_id=request_id, checks=budgets))
    # Adaptation can change which tools were included in the outgoing request.
    sent_tools = None
    if (
        requests and model.get("status") == "completed"
        and not observation["provider_requests_truncated"] and not observation["provider_request_missing"]
    ):
        sent_tools = {tool["name"] for tool in requests[-1]["tools"]}
    for block in (model.get("response") or {}).get("content") or []:
        if not isinstance(block, dict) or block.get("type") != "tool_use" or not block.get("name"):
            continue
        status = "unknown" if sent_tools is None else ("pass" if block["name"] in sent_tools else "fail")
        findings.append(_finding(
            step, "tool_visible_at_send", status, request_id=request_id,
            tool=block["name"], tool_call_id=block.get("id"),
        ))
    return observation, findings


def _step_findings(step: dict) -> list[dict]:
    findings = []
    events = step.get("events") or []
    visible_tools = next((event["tools"] for event in events if event["type"] == "assembly"), None)
    if step["phase"] == "iteration":
        findings.append(_finding(step, "context_assembly", "pass" if visible_tools is not None else "unknown"))
        if visible_tools is not None and not any(event["type"] == "model_call" for event in events):
            findings.append(_finding(step, "model_call_link", "unknown"))
    tool_names = {tool["name"] for tool in visible_tools or []}
    compaction = None
    for event in events:
        kind = event["type"]
        if kind == "tool_use" and event.get("tool"):
            status = "unknown" if visible_tools is None else ("pass" if event["tool"] in tool_names else "fail")
            findings.append(_finding(step, "tool_visible", status, tool=event["tool"],
                                     tool_call_id=event.get("tool_call_id")))
        elif kind == "compaction_started":
            compaction = event
        elif kind == "compaction_finished":
            before = (compaction or {}).get("history_tokens_estimate")
            after = event.get("history_tokens_estimate")
            status = "unknown" if before is None or after is None else ("pass" if after < before else "fail")
            findings.append(_finding(step, "history_reduced", status, before_tokens_estimate=before,
                                     after_tokens_estimate=after, fallback=bool(event.get("fallback"))))
            compaction = None
    if compaction is not None:
        findings.append(_finding(step, "history_reduced", "unknown", reason="compaction_result_missing"))
    return findings


def _check_counts(findings: list[dict]) -> dict:
    counts = Counter(finding["status"] for finding in findings)
    return {status: counts[status] for status in ("pass", "fail", "unknown")}


def _checks_by_name(findings: list[dict]) -> dict:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for finding in findings:
        grouped[finding["check"]].append(finding)
    return {name: _check_counts(rows) for name, rows in sorted(grouped.items())}


def _usage_totals(reported: list[dict]) -> dict:
    return {
        key: sum(usage[key] for usage in reported) if reported else None
        for key in ("input_tokens", "output_tokens")
    }


def assess_context_page(
    session_id: str, run_id: str, *, before: str | None = None, limit: int = 25,
    steps: ContextTrajectoryStore | None = None, models: ModelTrajectoryStore | None = None,
) -> dict:
    """Project checks and observed metrics. Missing records cannot earn a pass."""
    steps = steps if steps is not None else ContextTrajectoryStore()
    models = models if models is not None else ModelTrajectoryStore()
    page = steps.read(session_id, run_id=run_id, before=before, limit=limit, scan_limit=_MAX_SESSION_SCAN)
    findings, observations = [], {}
    counts: Counter = Counter()
    for step in page["records"]:
        findings.extend(_step_findings(step))
        for event in step.get("events") or []:
            counts[event["type"]] += 1
            if event["type"] != "model_call":
                continue
            request_id = event.get("request_id")
            previous = observations.get(request_id)
            if previous and previous[0]["linked"]:
                continue
            observations[request_id] = _model_observation(step, event, models.read_request(session_id, request_id))

    calls = []
    for call, model_findings in observations.values():
        calls.append(call)
        findings.extend(model_findings)
    linked = [call for call in calls if call["linked"]]
    reported = [call["usage"] for call in linked if call["usage_reported"]]
    return {
        "target": "agent_trace", "run_id": run_id,
        "evaluator": {"name": EVALUATOR_NAME, "version": EVALUATOR_VERSION, "method": "code"},
        "scope": "page",
        "status": "available" if page["records"] else "unknown",
        "step_count": len(page["records"]), "event_counts": dict(counts),
        "dropped_events": sum(step.get("dropped_events", 0) for step in page["records"]),
        "checks": _check_counts(findings), "findings": findings, "model_calls": calls,
        "coverage": {"observed_model_calls": len(calls), "linked_model_calls": len(linked),
                     "usage_reported_model_calls": len(reported)},
        "reported_usage": _usage_totals(reported),
        "has_more": page["has_more"], "oldest_step_id": page["oldest_step_id"],
        "scan_truncated": page["scan_truncated"], "unreadable_records": page["unreadable_records"],
    }


def _in_run(record: dict, session_id: str, run_id: str) -> bool:
    # The actual session/run pair covers legacy root records and direct reads
    # of child runs. Descendants require the exact recorded root pair.
    return (record.get("session_id"), record.get("run_id")) == (session_id, run_id) or (
        record.get("root_session_id"), record.get("root_run_id")
    ) == (session_id, run_id)


def _duration(value) -> float | None:
    if type(value) in (int, float) and 0 <= value < math.inf:
        return float(value)
    return None


def _model_totals(calls: list[dict], *, partial: bool) -> dict:
    reported = [call["usage"] for call in calls if call["usage_reported"]]
    cached = [usage for usage in reported if usage["cache_read_input_tokens"] is not None]
    cache_written = [usage["cache_creation_input_tokens"] for usage in reported
                     if usage["cache_creation_input_tokens"] is not None]
    times = [ms for call in calls if (ms := _duration(call["duration_ms"])) is not None]
    sends = [call["provider_requests_observed"] for call in calls if call["provider_requests_observed"]]
    extra_sends = sum(count - 1 for count in sends)
    send_gaps = sum(
        not call["provider_requests_observed"] or call["provider_requests_truncated"] or call["provider_request_missing"]
        for call in calls
    )
    cached_input = sum(usage["input_tokens"] for usage in cached)
    cached_reads = sum(usage["cache_read_input_tokens"] for usage in cached)
    status = "unknown"
    if reported:
        status = "partial" if partial or send_gaps or extra_sends or len(reported) < len(calls) else "reported"
    return {
        "logical_calls": len(calls),
        "linked_to_session_steps": sum(call["linked"] for call in calls),
        "reported_usage_calls": len(reported),
        "reported_usage": {"status": status, **_usage_totals(reported)},
        "cache": {
            "read_reported_calls": len(cached),
            "read_tokens": cached_reads if cached else None,
            "creation_reported_calls": len(cache_written),
            "creation_tokens": sum(cache_written) if cache_written else None,
            "read_share_of_reported_input": round(cached_reads / cached_input, 6) if cached_input else None,
        },
        "provider_requests_observed": sum(sends) if sends else None,
        "additional_provider_sends_observed": extra_sends if sends else None,
        "calls_with_provider_observation_gaps": send_gaps,
        "timed_calls": len(times),
        "cumulative_call_ms": round(sum(times), 2) if times else None,
    }


def _tool_totals(records: list[dict]) -> dict:
    by_call: dict[tuple[str, str], dict] = {}
    unidentified_events = 0
    for step in records:
        for event in step.get("events") or []:
            if event["type"] not in {"tool_use", "tool_result", "tool_attempt"}:
                continue
            call_id = event.get("tool_call_id")
            if not isinstance(call_id, str) or not call_id:
                unidentified_events += 1
                continue
            row = by_call.setdefault(
                (step["step_id"], call_id), {"tool": None, "attempts": 0, "duration_ms": 0.0, "success": None},
            )
            if event.get("tool"):
                row["tool"] = event["tool"]
            if event["type"] == "tool_attempt":
                row["attempts"] += 1
                row["duration_ms"] += _duration(event.get("duration_ms")) or 0
            if event["type"] == "tool_result":
                row["success"] = event.get("success")
    groups = defaultdict(list)
    for row in by_call.values():
        groups[row["tool"] or "unknown"].append(row)

    def summarize(rows: list[dict]) -> dict:
        measured = [row for row in rows if row["attempts"]]
        return {
            "calls": len(rows),
            "failed_calls": sum(row["success"] is False for row in rows),
            "calls_without_result": sum(row["success"] is None for row in rows),
            "calls_with_attempts_observed": len(measured),
            "retries_observed": sum(row["attempts"] - 1 for row in measured) if measured else None,
            "cumulative_execution_ms": round(sum(row["duration_ms"] for row in measured), 2) if measured else None,
        }

    return {**summarize(list(by_call.values())), "unidentified_events": unidentified_events,
            "by_tool": {name: summarize(rows) for name, rows in sorted(groups.items())}}


def _call_id(event: dict) -> str | None:
    call_id = event.get("tool_call_id")
    return call_id if isinstance(call_id, str) and call_id else None


def _call_ref(call: dict) -> dict:
    return {"step_id": call["step"]["step_id"], "tool_call_id": call["tool_call_id"]}


def _earlier_deliveries(steps: ContextTrajectoryStore, session_id: str, before: str) -> tuple[dict, bool]:
    """Contract deliveries recorded in the same session before this run, and whether that view is complete."""
    page = steps.read(session_id, before=before, limit=_MAX_SESSION_SCAN, scan_limit=_MAX_SESSION_SCAN)
    found: dict[str, tuple[str, str | None]] = {}
    for record in page["records"]:
        for event in record.get("events") or []:
            if event["type"] == "tool_discovery":
                for tool in event.get("tools") or []:
                    found.setdefault(tool.get("name"), (record["step_id"], event.get("tool_call_id")))
    return found, not (page["has_more"] or page["unreadable_records"] or any(
        record.get("dropped_events") or any(
            event["type"] in {"runtime_event_unavailable", "assembly_unavailable"}
            for event in record.get("events") or []
        ) for record in page["records"]
    ))


def _stub_findings(calls: list[dict], records: list[dict], session_id: str, steps: ContextTrajectoryStore) -> list[dict]:
    """Report recorded contract delivery separately from execution outcome.

    A failed call carries no structured error cause, so missing delivery cannot
    establish a parameter-contract violation.
    """
    findings = []
    earlier: dict | None = None
    earlier_complete = False
    for call in calls:
        if not call["stub"]:
            continue
        delivery = call["delivered"]
        if delivery is None:
            if earlier is None:
                earlier, earlier_complete = _earlier_deliveries(steps, session_id, records[0]["step_id"])
            delivery = earlier.get(call["tool"])
        if delivery is not None or call["success"] is True:
            status = "pass"
        else:
            status = "unknown"
        evidence = {
            "tool": call["tool"], "tool_call_id": call["tool_call_id"],
            "contract_delivered_before": delivery is not None,
            "delivery": {"step_id": delivery[0], "tool_call_id": delivery[1]} if delivery else None,
            "success": call["success"],
        }
        if status == "unknown":
            evidence["reason"] = (
                "result_unknown" if call["success"] is None else
                "failure_cause_unknown" if earlier_complete else "session_history_incomplete"
            )
        findings.append(_finding(call["step"], "stub_call", status, **evidence))
    return findings


def _repeat_findings(calls: list[dict], records: list[dict]) -> list[dict]:
    """Count identical inputs without assuming the tool's state or result stayed fixed."""
    findings = []
    previous: dict[tuple[str, str], dict] = {}
    for call in calls:
        if not call["input"]:
            continue
        prior = previous.get((call["tool"], call["input"]))
        previous[(call["tool"], call["input"])] = call
        if prior is None:
            continue
        reason = "repeat_necessity_unknown"
        if prior["index"] == call["index"]:
            reason = "same_iteration_calls"
        elif any(
            event["type"] in _HISTORY_RESET_EVENTS
            for step in records[prior["index"] + 1:call["index"] + 1] for event in step.get("events") or []
        ):
            reason = "history_reset_between_calls"
        findings.append(_finding(
            call["step"], "tool_call_repeat", "unknown", tool=call["tool"],
            tool_call_id=call["tool_call_id"], repeated=_call_ref(prior), reason=reason,
        ))
    return findings


def _recovery_findings(calls: list[dict], records: list[dict]) -> list[dict]:
    """An identical call in the next complete iteration can show a retry outcome.

    Changed arguments, parallel candidates and gaps leave the task relationship
    unresolved. Each matching call is consumed at most once.
    """
    by_step: dict[int, list[dict]] = defaultdict(list)
    for call in calls:
        by_step[call["index"]].append(call)
    iterations = [index for index, step in enumerate(records) if step.get("phase") == "iteration"]
    findings = []
    for index, following in zip(iterations, [*iterations[1:], None]):
        candidates = list(by_step[following]) if following is not None else []
        for failed in (row for row in by_step[index] if row["success"] is False):
            matches = [row for row in candidates if failed["input"] and (
                row["tool"], row["input"]
            ) == (failed["tool"], failed["input"])]
            evidence = {"tool": failed["tool"], "tool_call_id": failed["tool_call_id"]}
            status, reason = "unknown", "retry_relationship_unknown"
            if len(matches) == 1:
                retry = matches[0]
                candidates.remove(retry)
                evidence["retry"] = _call_ref(retry)
                complete = (
                    records[following].get("iteration") == records[index].get("iteration", -2) + 1
                    and not any(step.get("dropped_events") or any(
                        event["type"] in _HISTORY_RESET_EVENTS | {"runtime_event_unavailable"}
                        for event in step.get("events") or []
                    ) for step in records[index:following + 1])
                )
                if complete and retry["success"] is not None:
                    status = "pass" if retry["success"] is True else "unknown"
                    reason = "identical_retry_succeeded" if status == "pass" else "identical_retry_failed"
                else:
                    reason = "retry_evidence_incomplete"
            findings.append(_finding(
                failed["step"], "tool_failure_recovery", status, reason=reason, **evidence,
            ))
    return findings


def _process_findings(
    records: list[dict], session_id: str, steps: ContextTrajectoryStore,
) -> tuple[list[dict], dict]:
    """Run-scoped checks over recorded tool events; nothing is inferred beyond them."""
    calls: list[dict] = []
    outcomes: dict[tuple[str, str], bool | None] = {}
    delivered: dict[str, tuple[str, str | None]] = {}
    for index, step in enumerate(records):
        delivered_before_step = dict(delivered)
        events = step.get("events") or []
        assembly = next((event for event in events if event["type"] == "assembly"), {})
        stubs = {tool["name"] for tool in assembly.get("tools") or [] if tool.get("stub")}
        for event in events:
            kind = event["type"]
            if kind == "tool_result" and _call_id(event):
                outcomes[(step["step_id"], event["tool_call_id"])] = event.get("success")
            elif kind == "tool_discovery":
                for tool in event.get("tools") or []:
                    delivered.setdefault(tool.get("name"), (step["step_id"], event.get("tool_call_id")))
            elif kind == "tool_use" and event.get("tool") and _call_id(event):
                calls.append({
                    "index": index, "step": step, "tool": event["tool"], "tool_call_id": event["tool_call_id"],
                    "input": event.get("input_sha256"), "stub": event["tool"] in stubs,
                    "delivered": delivered_before_step.get(event["tool"]),
                })
    for call in calls:
        call["success"] = outcomes.get((call["step"]["step_id"], call["tool_call_id"]))
    findings = [
        *_stub_findings(calls, records, session_id, steps),
        *_repeat_findings(calls, records),
        *_recovery_findings(calls, records),
    ]
    stub_calls = [call for call in calls if call["stub"]]
    process = {
        "tool_calls": len(calls),
        "failed_tool_calls": sum(call["success"] is False for call in calls),
        "repeated_tool_calls": sum(finding["check"] == "tool_call_repeat" for finding in findings),
        "stub_calls": len(stub_calls),
        "stub_calls_without_recorded_delivery": sum(
            not finding["evidence"]["contract_delivered_before"]
            for finding in findings if finding["check"] == "stub_call"
        ),
    }
    return findings, process


def _run_lifecycle(records: list[dict]) -> dict:
    root = next((step for step in reversed(records) if step["phase"] == "run"), None)
    delivery = next(
        (event for step in ([root] if root else list(reversed(records)))
         for event in reversed(step.get("events") or []) if event["type"] == "delivery"),
        {},
    )
    status = delivery.get("status")
    if not status and root and root.get("status") in {"cancelled", "failed"}:
        status = root["status"]
    return {
        "status": status or "unknown", "started_at": root.get("started_at") if root else None,
        "finished_at": root.get("finished_at") if root else None,
        "wall_ms": _duration(root.get("duration_ms")) if root else None,
    }


def _normalized_status(value, aliases: dict[str, str]) -> str | None:
    if not isinstance(value, str):
        return None
    return aliases.get(value.strip().lower())


def _declared_result_status(value, depth: int = 0) -> str | None:
    """Only read an explicit status from a bounded structured result payload."""
    if depth > _MAX_RESULT_DEPTH:
        return None
    if isinstance(value, Mapping):
        for key in ("result_status", "status"):
            if key in value:
                status = _normalized_status(value.get(key), _RESULT_STATUS_ALIASES)
                return status if status is not None else "unknown"
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text or len(text) > _MAX_RESULT_STATUS_CHARS or not text.startswith("{"):
            return None
        try:
            parsed = json.loads(text)
        except (ValueError, RecursionError):
            return None
        return _declared_result_status(parsed, depth + 1)
    return None


def _node_result_status(node_result) -> str | None:
    if not isinstance(node_result, Mapping):
        return None
    status = _declared_result_status(node_result.get("result"))
    if status is not None:
        return status
    data = node_result.get("data")
    if isinstance(data, Mapping):
        for key in ("structured_result", "output"):
            status = _declared_result_status(data.get(key))
            if status is not None:
                return status
    return None


def _execution_status(node_status, node_result, error) -> str:
    status = _normalized_status(node_status, _EXECUTION_STATUS_ALIASES)
    if status is not None:
        return status
    if isinstance(node_result, Mapping):
        status = _normalized_status(node_result.get("status"), _EXECUTION_STATUS_ALIASES)
        if status is None and node_result.get("success") is True:
            status = "succeeded"
        elif status is None and node_result.get("success") is False:
            status = "failed"
        if status is not None:
            return status
    return "failed" if error else "unknown"


def _workflow_records(session_id: str) -> tuple[list[dict], dict]:
    """Read this session's workflow artifacts once; no cross-session scan."""
    coverage = {"files_observed": 0, "files_read": 0, "unreadable_files": 0,
                "skipped_oversized_files": 0, "truncated": False}
    try:
        root = get_sessions_dir().resolve()
        directory = (root / f"agent_session_{session_id}" / "data").resolve()
    except (OSError, ValueError):
        return [], coverage
    if directory.name != "data" or directory.parent.parent != root or not directory.is_dir():
        return [], coverage
    paths = sorted(directory.glob("workflow_*_node_results.json"))
    coverage["files_observed"] = len(paths)
    if len(paths) > _MAX_WORKFLOW_FILES:
        paths = paths[:_MAX_WORKFLOW_FILES]
        coverage["truncated"] = True
    records = []
    scanned_bytes = 0
    for path in paths:
        try:
            size = path.stat().st_size
            if size > _MAX_WORKFLOW_FILE_BYTES or scanned_bytes + size > _MAX_WORKFLOW_SCAN_BYTES:
                coverage["skipped_oversized_files"] += 1
                continue
            scanned_bytes += size
            record = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            coverage["unreadable_files"] += 1
            continue
        if not isinstance(record, dict) or not str(record.get("workflow_id") or "").strip():
            coverage["unreadable_files"] += 1
            continue
        records.append(record)
    coverage["files_read"] = len(records)
    return records, coverage


def _workflow_parent(record: dict, session_id: str, run_id: str, run_tool_names: dict) -> dict | None:
    """Match a workflow artifact to the diagnosed run. None means another run."""
    parent = record.get("parent_run")
    if isinstance(parent, Mapping) and parent:
        if (parent.get("session_id"), parent.get("run_id")) != (session_id, run_id):
            return None
        tool_call_id = parent.get("tool_call_id")
        tool = run_tool_names.get(tool_call_id) if isinstance(tool_call_id, str) else None
        association = {"status": "linked", "reason": None,
                       "parent_tool_call_id": tool_call_id or None, "parent_tool": tool}
        if isinstance(tool_call_id, str) and tool_call_id and tool is None:
            association.update(status="conflict", reason="parent_tool_call_not_in_run")
        elif not tool_call_id:
            association.update(status="linked", reason="parent_tool_call_not_recorded")
        return association
    # Legacy artifacts predate parent_run; the session directory is the only evidence.
    return {"status": "session_only", "reason": "workflow_parent_not_recorded",
            "parent_tool_call_id": None, "parent_tool": None}


def _unique_run_rows(rows) -> list[dict]:
    seen = set()
    result = []
    for row in rows if isinstance(rows, list) else ():
        if not isinstance(row, Mapping):
            continue
        session_id = str(row.get("session_id") or "").strip()
        run_id = str(row.get("run_id") or "").strip()
        if not session_id or not run_id or (session_id, run_id) in seen:
            continue
        seen.add((session_id, run_id))
        result.append({
            "session_id": session_id, "run_id": run_id,
            "attempt": row.get("attempt") if type(row.get("attempt")) is int else None,
        })
    return result


def _assess_workflow(record: dict, association: dict, session_id: str, run_id: str,
                     child_calls: Counter, run_tool_names: dict) -> dict:
    node_runs = record.get("node_runs") if isinstance(record.get("node_runs"), Mapping) else {}
    node_sessions = record.get("node_sessions") if isinstance(record.get("node_sessions"), Mapping) else {}
    node_results = record.get("node_results") if isinstance(record.get("node_results"), Mapping) else {}
    node_errors = record.get("node_errors") if isinstance(record.get("node_errors"), Mapping) else {}
    node_lineage = record.get("node_lineage") if isinstance(record.get("node_lineage"), Mapping) else {}
    node_statuses = record.get("node_statuses") if isinstance(record.get("node_statuses"), Mapping) else {}
    definition = record.get("definition") if isinstance(record.get("definition"), Mapping) else {}
    defined_nodes = definition.get("nodes") if isinstance(definition.get("nodes"), list) else []
    task_ids = []
    for node in defined_nodes:
        task_id = str(node.get("task_id") or "") if isinstance(node, Mapping) else ""
        if task_id:
            task_ids.append(task_id)
    for source in (node_results, node_sessions, node_runs, node_lineage, node_statuses):
        task_ids.extend(str(key) for key in source.keys())
    ordered = list(dict.fromkeys(task_ids))

    nodes = []
    unresolved_keys: set[tuple[str, str]] = set()
    for task_id in ordered:
        explicit = _unique_run_rows(node_runs.get(task_id))
        sessions = set()
        raw_session = node_sessions.get(task_id)
        if isinstance(raw_session, str) and raw_session:
            sessions.add(raw_session)
        lineage = node_lineage.get(task_id)
        if isinstance(lineage, Mapping):
            for value in lineage.get("artifact_source_sessions") or []:
                if isinstance(value, str) and value:
                    sessions.add(value)
        node_result = node_results.get(task_id)
        if isinstance(node_result, Mapping):
            metadata = node_result.get("metadata")
            if isinstance(metadata, Mapping) and isinstance(metadata.get("session_id"), str):
                sessions.add(metadata["session_id"])

        status, reason = "linked", None
        if explicit:
            # Explicit per-attempt refs are authoritative; a retry may legitimately
            # continue in a NEW child session. Only one attempt naming two sessions
            # is contradictory.
            attempt_sessions: dict[int | None, set[str]] = defaultdict(set)
            for row in explicit:
                attempt_sessions[row["attempt"]].add(row["session_id"])
            if any(len(row_sessions) > 1 for row_sessions in attempt_sessions.values()):
                status, reason = "conflict", "node_attempt_sessions_conflict"
        elif len(sessions) > 1:
            status, reason = "conflict", "node_has_multiple_sessions"
        elif len(sessions) == 1:
            child_session = next(iter(sessions))
            observed = [run for (child_session_id, run) in child_calls if child_session_id == child_session]
            status, reason = "session_only", "node_run_not_recorded"
            if len(observed) == 1:
                explicit = [{"session_id": child_session, "run_id": observed[0], "attempt": None}]
            elif len(observed) > 1:
                reason = "multiple_runs_in_session"
                explicit = [{"session_id": child_session, "run_id": run, "attempt": None}
                            for run in observed]
        else:
            status, reason = "unknown", "node_child_not_recorded"

        runs = list(explicit)
        unresolved_observation = status == "session_only" and reason == "multiple_runs_in_session"
        child_rows = []
        for row in runs:
            key = (row["session_id"], row["run_id"])
            child_rows.append({
                **row,
                "model_calls": child_calls.get(key, 0),
                "model_records_observed": key in child_calls,
            })
        model_calls = None
        if status in {"linked", "session_only"} and runs and not unresolved_observation:
            model_calls = sum(child_calls.get((row["session_id"], row["run_id"]), 0) for row in runs)
        elif status == "session_only" and len(sessions) == 1 and not runs:
            model_calls = 0
        if status == "conflict" or unresolved_observation:
            # Contradicted or ambiguous references stay visible but must not claim attribution.
            for row in runs:
                key = (row["session_id"], row["run_id"])
                if key in child_calls:
                    unresolved_keys.add(key)

        # Claim strength for the global attribution pass:
        #   2 = execution-time node_runs refs; 1 = unique run resolved from the session.
        strength = 0
        if status == "linked" and explicit:
            strength = 2
        elif status == "session_only" and reason == "node_run_not_recorded" and runs:
            strength = 1
        attempts = sorted({row["attempt"] for row in runs if row["attempt"] is not None})
        nodes.append({
            "task_id": task_id,
            "target_mode": next((str(node.get("target_mode")) for node in defined_nodes
                                 if isinstance(node, Mapping) and node.get("task_id") == task_id), None),
            "attempts": attempts,
            "execution_status": _execution_status(node_statuses.get(task_id), node_result, node_errors.get(task_id)),
            "result_status": _node_result_status(node_result),
            "has_result": task_id in node_results,
            "association": {"status": status, "reason": reason},
            "child_runs": child_rows,
            "model_calls": model_calls,
            "_strength": strength,
        })

    return {
        "workflow_id": str(record.get("workflow_id") or ""),
        "status": str(record.get("status") or "unknown"),
        "association": {**association, "parent_run_id": run_id},
        "nodes": nodes,
        "_unresolved": unresolved_keys,
    }


def _mark_node_conflict(node: dict, reason: str) -> None:
    node["association"] = {"status": "conflict", "reason": reason}
    node["model_calls"] = None


def _resolve_workflow_attribution(workflows: list[dict], child_meta: dict,
                                  run_id: str) -> tuple[dict, dict, dict]:
    """Attribute each child run to at most one (workflow, node), read order independent.

    Evidence strength (highest wins):
      3 — the child run's own recorded parent tool call matches this workflow's call;
      2 — execution-time node_runs refs;
      1 — session-only with a single observed run.
    A child run that explicitly records a parent call belonging to a different
    workflow is excluded from this workflow's claims even when no competing
    artifact is loaded; only missing parent evidence lets secondary sources claim it.
    Equal strength from different claimants is unresolvable: every claiming node is
    marked conflict and the run counts as unresolved instead of being attributed twice.
    """
    claims: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for workflow in workflows:
        parent_call = workflow["association"].get("parent_tool_call_id")
        for node in workflow["nodes"]:
            strength = node.get("_strength", 0)
            if not strength:
                continue
            for row in node["child_runs"]:
                key = (row["session_id"], row["run_id"])
                meta = child_meta.get(key) or {}
                boosted = strength
                if meta.get("parent_run_id") == run_id and meta.get("parent_tool_call_id"):
                    recorded_call = meta["parent_tool_call_id"]
                    if parent_call and recorded_call != parent_call:
                        # The child run's own record names a different workflow call:
                        # exclude the claim even when this is the only workflow loaded.
                        _mark_node_conflict(node, "parent_call_evidence_conflict")
                        continue
                    if parent_call == recorded_call:
                        boosted = 3
                    # A legacy artifact without a recorded parent call keeps its
                    # secondary evidence (node_runs / session-unique).
                claims[key].append({"workflow": workflow, "node": node, "strength": boosted})

    attributed: dict[tuple[str, str], dict] = {}
    conflicts: dict[tuple[str, str], dict] = {}
    for key, entries in claims.items():
        # Deterministic tie-breaks: file order must not change the diagnosis.
        entries.sort(key=lambda entry: (entry["workflow"]["workflow_id"], entry["node"]["task_id"]))
        top = max(entry["strength"] for entry in entries)
        winners = [entry for entry in entries if entry["strength"] == top]
        parties = {(entry["workflow"]["workflow_id"], entry["node"]["task_id"]) for entry in winners}
        if len(parties) == 1:
            attributed[key] = winners[0]
            for entry in entries:
                if entry["node"] is not winners[0]["node"]:
                    _mark_node_conflict(entry["node"], "run_claimed_by_another_workflow")
            continue
        for entry in winners:
            same_workflow = [item for item in winners if item["workflow"] is entry["workflow"]]
            reason = ("run_claimed_by_multiple_nodes" if len(same_workflow) > 1
                      else "run_claimed_by_multiple_workflows")
            _mark_node_conflict(entry["node"], reason)
            entry["workflow"]["_unresolved"].add(key)
        for entry in entries:
            if entry["strength"] < top:
                _mark_node_conflict(entry["node"], "run_claimed_by_another_workflow")
        conflicts[key] = {"entry": winners[0], "reason": ("run_claimed_by_multiple_nodes"
            if any(item["workflow"] is winners[0]["workflow"] for item in winners[1:])
            else "run_claimed_by_multiple_workflows")}
    return attributed, conflicts


def _finalize_workflows(workflows: list[dict], attributed: dict, child_calls: Counter) -> None:
    """Compute per-workflow totals from the shared attribution map; no double counting."""
    total = sum(child_calls.values())
    for workflow in workflows:
        referenced = set()
        for node in workflow["nodes"]:
            for row in node["child_runs"]:
                referenced.add((row["session_id"], row["run_id"]))
        attributable = 0
        for key in referenced:
            owner = attributed.get(key)
            if owner is not None and owner["workflow"] is workflow:
                attributable += child_calls.get(key, 0)
        unresolved = sum(
            child_calls.get(key, 0) for key in workflow["_unresolved"]
            if attributed.get(key) is None
        )
        workflow["model_calls"] = {
            "attributable": attributable,
            "unresolved": unresolved,
            "out_of_scope": max(total - attributable - unresolved, 0),
        }
        for node in workflow["nodes"]:
            node.pop("_strength", None)
        workflow.pop("_unresolved", None)


def _delegation_inputs(model: dict) -> dict[str, list[str]]:
    """Tool calls that reference a child session, read from the recorded response."""
    targets: dict[str, list[str]] = defaultdict(list)
    response = model.get("response")
    content = response.get("content") if isinstance(response, Mapping) else None
    for block in content if isinstance(content, list) else ():
        if not isinstance(block, Mapping) or block.get("type") != "tool_use":
            continue
        name = block.get("name")
        call_id = block.get("id")
        if not isinstance(call_id, str) or not call_id:
            continue
        if name != "call_sub_agent":
            continue
        tool_input = block.get("input")
        if not isinstance(tool_input, Mapping):
            continue
        child_session = tool_input.get("session_id")
        if isinstance(child_session, str) and child_session:
            targets[child_session].append(call_id)
    return targets


def _child_association(row: dict, run_id: str, run_tool_names: dict,
                       delegation_targets: dict[str, list[str]]) -> dict:
    parent_run_id = row.get("parent_run_id")
    parent_tool_call_id = row.get("parent_tool_call_id")
    parent_session_id = row.get("parent_session_id")
    if parent_run_id and parent_tool_call_id:
        if parent_run_id == row.get("run_id"):
            return {"status": "conflict", "reason": "run_is_own_parent"}
        if parent_run_id == run_id:
            tool = run_tool_names.get(parent_tool_call_id)
            if tool is None:
                return {"status": "unknown", "reason": "parent_tool_call_not_in_run",
                        "parent_tool": None}
            return {"status": "linked", "reason": None, "parent_tool": tool}
        return {"status": "linked", "reason": "parent_run_not_scanned", "parent_tool": None}
    if parent_run_id or parent_tool_call_id:
        return {"status": "unknown", "reason": "partial_parent_ids", "parent_tool": None}
    call_ids = delegation_targets.get(str(row.get("session_id") or "")) or []
    if call_ids:
        return {
            "status": "session_only",
            "reason": "multiple_delegations_share_session" if len(call_ids) > 1
            else "child_run_not_recorded_on_delegation",
            "parent_tool": None,
            "delegation_tool_call_ids": list(dict.fromkeys(call_ids))[:20],
        }
    if parent_session_id:
        return {"status": "session_only", "reason": "parent_session_only", "parent_tool": None}
    return {"status": "unknown", "reason": "parent_not_recorded", "parent_tool": None}


def _child_run_rows(calls: list[dict], child_meta: dict, session_id: str, run_id: str,
                    run_tool_names: dict, delegation_targets: dict[str, list[str]]) -> list[dict]:
    rows: dict[tuple[str, str], dict] = {}
    for call in calls:
        child_session = call.get("session_id")
        child_run = call.get("run_id")
        if not child_session or not child_run:
            continue
        if (child_session, child_run) == (session_id, run_id):
            continue
        key = (child_session, child_run)
        row = rows.setdefault(key, {
            "session_id": child_session, "run_id": child_run,
            **child_meta.get(key, {}), "model_calls": 0,
        })
        row["model_calls"] += 1
    result = []
    for row in rows.values():
        row["association"] = _child_association(row, run_id, run_tool_names, delegation_targets)
        result.append(row)
    return result


def assess_context_run(
    session_id: str, run_id: str, *,
    steps: ContextTrajectoryStore | None = None, models: ModelTrajectoryStore | None = None,
    workflow_records: list[dict] | None = None,
) -> dict:
    """Summarize the requested session's steps and its run's model-call mirrors."""
    steps = steps if steps is not None else ContextTrajectoryStore()
    models = models if models is not None else ModelTrajectoryStore()
    page = steps.read(session_id, run_id=run_id, limit=_MAX_RUN_STEPS, scan_limit=_MAX_SESSION_SCAN)
    records = page["records"]
    step_refs = defaultdict(list)
    run_tool_names: dict[str, str] = {}
    findings = []
    event_counts: Counter = Counter()
    malformed_refs = 0
    for step in records:
        findings.extend(_step_findings(step))
        for event in step.get("events") or []:
            event_counts[event["type"]] += 1
            if event["type"] == "model_call":
                request_id = event.get("request_id")
                if is_trajectory_record_id(request_id):
                    step_refs[request_id].append((step, event))
                else:
                    malformed_refs += 1
            elif event["type"] == "tool_use":
                call_id = event.get("tool_call_id")
                if isinstance(call_id, str) and call_id and event.get("tool"):
                    run_tool_names.setdefault(call_id, event["tool"])
    process_findings, process = _process_findings(records, session_id, steps)
    findings.extend(process_findings)

    unreadable_models = 0
    model_scan_truncated = False
    calls: dict[str, dict] = {}
    child_meta: dict[tuple[str, str], dict] = {}
    delegation_targets: dict[str, list[str]] = defaultdict(list)
    unlinked_local_calls = 0
    for index, model in enumerate(models.iter_session_records(session_id)):
        if index >= _MAX_SESSION_SCAN:
            model_scan_truncated = True
            break
        if model is None:
            unreadable_models += 1
            continue
        if not _in_run(model, session_id, run_id):
            continue
        request_id = model["request_id"]
        if request_id in calls:
            # The same request is mirrored into root and child directories.
            continue
        linked = next((ref for ref in step_refs.get(request_id, ()) if _matches_step(model, ref[0])), None)
        if linked:
            observation, details = _model_observation(*linked, model)
            findings.extend(details)
        else:
            observation = _model_metrics(model, {"request_id": request_id}, linked=False)
        response = model.get("response")
        for block in (response.get("content") if isinstance(response, Mapping) else []) or []:
            if isinstance(block, Mapping) and block.get("type") == "tool_use":
                call_id = block.get("id")
                if isinstance(call_id, str) and call_id and block.get("name"):
                    run_tool_names.setdefault(call_id, str(block["name"]))
        targets = _delegation_inputs(model)
        if (model.get("session_id"), model.get("run_id")) == (session_id, run_id):
            for child_session, call_ids in targets.items():
                delegation_targets[child_session].extend(call_ids)
        if (model.get("session_id"), model.get("run_id")) != (session_id, run_id):
            key = (model.get("session_id"), model.get("run_id"))
            child_meta.setdefault(key, {
                "parent_session_id": model.get("parent_session_id"),
                "parent_run_id": model.get("parent_run_id"),
                "parent_tool_call_id": model.get("parent_tool_call_id"),
            })
            observation["child_run"] = True
        elif not linked:
            unlinked_local_calls += 1
            findings.append(_finding({}, "model_call_link", "unknown", request_id=request_id))
        calls[request_id] = observation

    missing_models = 0
    for request_id, refs in step_refs.items():
        if request_id in calls:
            continue
        step, event = refs[0]
        observation, details = _model_observation(step, event, None)
        findings.extend(details)
        calls[request_id] = observation
        missing_models += 1

    child_calls: Counter = Counter()
    for call in calls.values():
        if not call.get("child_run"):
            continue
        child_session, child_run = call.get("session_id"), call.get("run_id")
        if child_session and child_run:
            child_calls[(child_session, child_run)] += 1
    child_rows = _child_run_rows(
        list(calls.values()), child_meta, session_id, run_id, run_tool_names, delegation_targets,
    )

    if workflow_records is None:
        loaded_workflows, workflow_scan = _workflow_records(session_id)
    else:
        loaded_workflows = [record for record in workflow_records if isinstance(record, dict)]
        workflow_scan = {"files_observed": len(loaded_workflows), "files_read": len(loaded_workflows),
                         "unreadable_files": 0, "skipped_oversized_files": 0, "truncated": False}
    workflows = []
    other_run_workflows = 0
    for workflow_record in loaded_workflows:
        association = _workflow_parent(workflow_record, session_id, run_id, run_tool_names)
        if association is None:
            other_run_workflows += 1
            continue
        workflows.append(_assess_workflow(
            workflow_record, association, session_id, run_id, child_calls, run_tool_names,
        ))

    attributed, conflicts = _resolve_workflow_attribution(workflows, child_meta, run_id)
    _finalize_workflows(workflows, attributed, child_calls)

    run_nodes: dict[tuple[str, str], dict] = {}
    for key, owner in attributed.items():
        node = owner["node"]
        run_nodes[key] = {
            "workflow_id": owner["workflow"]["workflow_id"],
            "task_id": node["task_id"],
            "attempts": node["attempts"],
            "execution_status": node["execution_status"],
            "result_status": node["result_status"],
            "association": node["association"],
        }
    for key, conflict in conflicts.items():
        if key in run_nodes:
            continue
        node = conflict["entry"]["node"]
        run_nodes[key] = {
            "workflow_id": conflict["entry"]["workflow"]["workflow_id"],
            "task_id": node["task_id"],
            "attempts": node["attempts"],
            "execution_status": node["execution_status"],
            "result_status": node["result_status"],
            "association": {"status": "conflict", "reason": conflict["reason"]},
        }
    for row in child_rows:
        node_info = run_nodes.get((row["session_id"], row["run_id"]))
        if node_info is not None:
            row["workflow"] = node_info

    association_counts = Counter(row["association"]["status"] for row in child_rows)
    workflow_scan_incomplete = bool(
        workflow_scan["unreadable_files"] or workflow_scan["skipped_oversized_files"]
        or workflow_scan["truncated"]
    )
    dropped = sum(step.get("dropped_events", 0) for step in records)
    lifecycle = _run_lifecycle(records)
    incomplete = bool(
        page["has_more"] or model_scan_truncated or page["unreadable_records"] or unreadable_models
        or dropped or malformed_refs or missing_models or unlinked_local_calls or lifecycle["status"] == "unknown"
        or workflow_scan_incomplete
    )
    by_source = defaultdict(list)
    for call in calls.values():
        by_source[call["source"] or "unknown"].append(call)
    # Failures are what a reviewer opens a run for; unknowns must not push them out of the sample.
    examples = [finding for finding in findings if finding["status"] == "fail"]
    examples += [finding for finding in findings if finding["status"] == "unknown"]
    return {
        "target": "agent_trace", "scope": "run", "run_id": run_id,
        "status": "unknown" if not records and not calls else ("partial" if incomplete else "available"),
        "evaluator": {"name": EVALUATOR_NAME, "version": EVALUATOR_VERSION, "method": "code"},
        "run": lifecycle,
        "coverage": {
            "session_steps": len(records), "session_steps_truncated": page["has_more"],
            "session_scan_truncated": page["scan_truncated"], "model_scan_truncated": model_scan_truncated,
            "unreadable_context_records_in_scan": page["unreadable_records"],
            "unreadable_model_records_in_scan": unreadable_models,
            "dropped_step_events": dropped, "malformed_model_references": malformed_refs,
            "missing_model_records": missing_models, "unlinked_session_model_calls": unlinked_local_calls,
            "child_runs_with_model_records": len(child_calls),
            "child_model_calls": sum(child_calls.values()),
            "child_runs_linked": association_counts["linked"],
            "child_runs_session_only": association_counts["session_only"],
            "child_runs_unknown": association_counts["unknown"],
            "child_runs_conflict": association_counts["conflict"],
            "workflow_files_observed": workflow_scan["files_observed"],
            "workflow_files_read": workflow_scan["files_read"],
            "workflow_files_unreadable": workflow_scan["unreadable_files"],
            "workflow_files_skipped_oversized": workflow_scan["skipped_oversized_files"],
            "workflow_files_truncated": workflow_scan["truncated"],
            "workflow_artifacts_skipped_other_run": other_run_workflows,
        },
        "child_runs": child_rows[:_MAX_CHILD_RUNS],
        "child_runs_truncated": len(child_rows) > _MAX_CHILD_RUNS,
        "workflows": workflows,
        "workflow_scan": workflow_scan,
        "event_counts": dict(event_counts),
        "models": _model_totals(list(calls.values()), partial=incomplete),
        "models_by_source": {name: _model_totals(rows, partial=incomplete) for name, rows in sorted(by_source.items())},
        "tools": _tool_totals(records),
        "process": process,
        "checks": _check_counts(findings), "checks_by_name": _checks_by_name(findings),
        "finding_examples": examples[:_MAX_FINDING_EXAMPLES],
        "finding_examples_truncated": len(examples) > _MAX_FINDING_EXAMPLES,
    }
