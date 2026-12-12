"""Deterministic checks and metrics for an authorized session's context trace."""
from __future__ import annotations

import math
from collections import Counter, defaultdict

from app.services.context_trajectory import ContextTrajectoryStore, is_trajectory_record_id
from app.services.model_trajectory import ModelTrajectoryStore

EVALUATOR_NAME = "context_trajectory_checks"
EVALUATOR_VERSION = "3"
_MAX_RUN_STEPS = 1000
_MAX_SESSION_SCAN = 5000
_MAX_FINDING_EXAMPLES = 50
_MAX_CHILD_RUNS = 100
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


def assess_context_run(
    session_id: str, run_id: str, *,
    steps: ContextTrajectoryStore | None = None, models: ModelTrajectoryStore | None = None,
) -> dict:
    """Summarize the requested session's steps and its run's model-call mirrors."""
    steps = steps if steps is not None else ContextTrajectoryStore()
    models = models if models is not None else ModelTrajectoryStore()
    page = steps.read(session_id, run_id=run_id, limit=_MAX_RUN_STEPS, scan_limit=_MAX_SESSION_SCAN)
    records = page["records"]
    step_refs = defaultdict(list)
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
    process_findings, process = _process_findings(records, session_id, steps)
    findings.extend(process_findings)

    unreadable_models = 0
    model_scan_truncated = False
    calls: dict[str, dict] = {}
    child_runs: dict[tuple[str, str], dict] = {}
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
        linked = next((ref for ref in step_refs.get(request_id, ()) if _matches_step(model, ref[0])), None)
        if linked:
            observation, details = _model_observation(*linked, model)
            findings.extend(details)
        else:
            observation = _model_metrics(model, {"request_id": request_id}, linked=False)
        if (model.get("session_id"), model.get("run_id")) != (session_id, run_id):
            child = child_runs.setdefault((model.get("session_id"), model.get("run_id")), {
                "session_id": model.get("session_id"), "run_id": model.get("run_id"),
                "parent_run_id": model.get("parent_run_id"), "parent_tool_call_id": model.get("parent_tool_call_id"),
                "model_calls": 0,
            })
            child["model_calls"] += 1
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
    dropped = sum(step.get("dropped_events", 0) for step in records)
    lifecycle = _run_lifecycle(records)
    incomplete = bool(
        page["has_more"] or model_scan_truncated or page["unreadable_records"] or unreadable_models
        or dropped or malformed_refs or missing_models or unlinked_local_calls or lifecycle["status"] == "unknown"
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
            "child_runs_with_model_records": len(child_runs),
            "child_model_calls": sum(bool(call.get("child_run")) for call in calls.values()),
        },
        "child_runs": list(child_runs.values())[:_MAX_CHILD_RUNS],
        "child_runs_truncated": len(child_runs) > _MAX_CHILD_RUNS,
        "event_counts": dict(event_counts),
        "models": _model_totals(list(calls.values()), partial=incomplete),
        "models_by_source": {name: _model_totals(rows, partial=incomplete) for name, rows in sorted(by_source.items())},
        "tools": _tool_totals(records),
        "process": process,
        "checks": _check_counts(findings), "checks_by_name": _checks_by_name(findings),
        "finding_examples": examples[:_MAX_FINDING_EXAMPLES],
        "finding_examples_truncated": len(examples) > _MAX_FINDING_EXAMPLES,
    }
