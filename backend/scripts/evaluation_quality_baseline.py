"""Read-only trajectory baseline. Run from backend with -m scripts.evaluation_quality_baseline."""
import argparse
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from app.agent.evaluation.model_trace_report import REPORT_VERSION, _distribution, scan_store

ZONE = timezone(timedelta(hours=8))
RESULTS = {"success", "empty", "partial", "failed", "created", "conflicting"}
TOOLS = {"get_weather_data", "get_observed_meteorology", "read_file", "execute_python",
         "execute_sql_query", "query_city_standard_report",
         "call_sub_agent", "run_agent_workflow", "tool_search"}


def local_day(value):
    try:
        moment = datetime.fromisoformat(value)
        return moment.astimezone(ZONE).date() if moment.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None


def aggregate(calls, tools, start, end):
    def inside(row):
        day = local_day(row.started_at)
        return day is not None and start <= day < end

    rows = [item for item in calls if inside(item)]
    by_tool = defaultdict(Counter)
    grouped = defaultdict(list)
    statuses = Counter()
    for item in tools.values():
        if not inside(item):
            continue
        name = item.tool if item.tool in TOOLS else "other"
        status = getattr(item, "result_status", None)
        status = status if status in RESULTS else "unknown"
        bucket = by_tool[name]
        bucket["calls"] += 1
        bucket["error_flags"] += int(item.is_error is True)
        bucket["missing_flag"] += int(item.is_error is None)
        bucket[status] += 1
        if item.input_key is not None and item.session_id and item.run_id:
            grouped[item.session_id, item.run_id, item.tool, item.input_key].append(status)
    for (_, _, tool, _), outcomes in grouped.items():
        if len(outcomes) < 2:
            continue
        bucket = by_tool[tool if tool in TOOLS else "other"]
        bucket["repeat_groups"] += 1
        bucket["repeat_extra_calls"] += len(outcomes) - 1
        if set(outcomes) == {"empty"}:
            bucket["all_empty_groups"] += 1
        if "success" in outcomes and set(outcomes) & {"empty", "partial", "failed"}:
            bucket["mixed_with_success_groups"] += 1
    for row in rows:
        statuses[row.status if row.status in {"completed", "cancelled", "failed", "running",
                                              "error", "pending"} else "other"] += 1
    per_run = Counter((r.session_id, r.run_id) for r in rows if r.session_id and r.run_id)
    return {
        "model_calls": len(rows), "model_status": statuses,
        "sessions": len({r.session_id for r in rows if r.session_id}),
        "runs": len(per_run), "calls_per_run": _distribution(list(per_run.values())),
        "duration_ms": _distribution([r.duration_ms for r in rows if r.duration_ms is not None]),
        "message_chars": _distribution([r.msgs_chars for r in rows]),
        "tool_result_chars": _distribution([r.parts.get("tool_result", 0) for r in rows]),
        "tokens": {k: _distribution([r.usage[k] for r in rows
                                     if type(r.usage.get(k)) is int and r.usage[k] > 0])
                   for k in ("input_tokens", "output_tokens")},
        "tools": dict(by_tool),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store-dir", type=Path, required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True, help="exclusive, UTC+8")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    src, out = args.store_dir, args.output
    if not src.is_absolute() or not src.is_dir() or src.name != "model_trajectory":
        parser.error("Use the existing absolute model_trajectory directory")
    if not out.is_absolute() or out.resolve().is_relative_to(src.resolve()) or out.exists():
        parser.error("Choose a new absolute output file outside the trajectory store")
    if args.start >= args.end:
        parser.error("Expected start < end")
    # Include a buffer for UTC timestamps. Filter precisely by creation time after scanning.
    calls, tools, unreadable = scan_store(SimpleNamespace(directory=src),
                                          since=(args.start - timedelta(days=2)).isoformat())
    report = aggregate(calls, tools, args.start, args.end)
    if not report["model_calls"]:
        parser.error("No dated model calls in this window. Check deployment and dates.")
    report.update(report_version=REPORT_VERSION, start=str(args.start), end_exclusive=str(args.end),
                  timezone="UTC+08:00", unreadable_in_scan=sum(unreadable.values()),
                  undated_in_scan=sum(local_day(c.started_at) is None for c in calls),
                  generated_at=datetime.now(ZONE).isoformat())
    payload = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
    with out.open("x", encoding="utf-8") as handle:
        handle.write(payload + "\n")


if __name__ == "__main__":
    main()
