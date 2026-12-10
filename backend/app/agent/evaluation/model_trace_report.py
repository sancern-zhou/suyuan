"""Deterministic evaluation report over historical model-call trajectories.

Phase-3 (调用轨迹评测) offline analyzer for the ``model_trajectory`` store. It
compresses every recorded provider call into bounded feature rows and derives
the checks that matter for context management:

- request composition (system / tool schemas / messages / tool results),
- unique tool-call outcomes and failure causes (deduped across resends),
- repeated identical tool calls inside one run (redundant provider work),
- usage-reporting gaps per provider and token-usage mode,
- duration distributions and the largest single contexts.

Run offline with::

    python -m app.agent.evaluation.model_trace_report --store-dir ABS [--since YYYY-MM-DD]

Everything is read-only and dependency-free; the same code backs the tests and
lets a deployment re-measure after a fix and ``compare_reports`` the runs.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Iterator

from app.services.model_trajectory import ModelTrajectoryStore

REPORT_VERSION = "1"
_MAX_TOOL_INPUT_HEAD = 600
_MAX_ERROR_HEAD = 800
_MAX_LISTED = 12


@dataclass(slots=True)
class ModelCallRow:
    session_id: str
    root_session_id: str
    run_id: str
    source: str | None
    request_id: str
    started_at: str
    status: str
    provider: str | None
    model: str | None
    usage_mode: str | None
    duration_ms: float | None
    usage: dict
    system_chars: int
    tools_n: int
    tools_chars: int
    msgs_n: int
    msgs_chars: int
    tool_result_chars: int
    tool_result_n: int
    tool_result_errors: int
    text_chars: int
    thinking_chars: int
    tool_uses: list
    error_type: str | None


@dataclass(slots=True)
class ToolCallRow:
    tool: str
    call_id: str
    session_id: str
    run_id: str
    input_key: str | None
    input_head: str | None
    result_chars: int | None
    is_error: bool | None
    error_head: str
    started_at: str | None


def _text_length(content: Any) -> int:
    if content is None:
        return 0
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(
            _text_length(item.get("text") if isinstance(item, dict) else item) for item in content
        )
    return len(json.dumps(content, ensure_ascii=False, default=str))


def _tool_name(schema: dict) -> str:
    return schema.get("name") or (schema.get("function") or {}).get("name") or "?"


def _block_text(block: dict) -> int:
    for key in ("text", "thinking", "content"):
        if key in block:
            return _text_length(block.get(key))
    return len(json.dumps(block, ensure_ascii=False, default=str))


def _scan_record(record: dict, tools: dict[str, ToolCallRow]) -> ModelCallRow | None:
    request = record.get("request") or {}
    messages = request.get("messages") or []
    schemas = request.get("tools") or []
    usage = (record.get("response") or {}).get("usage") or {}
    id_to_name: dict[str, str] = {}
    row = ModelCallRow(
        session_id=str(record.get("session_id") or ""),
        root_session_id=str(record.get("root_session_id") or record.get("session_id") or ""),
        run_id=str(record.get("run_id") or ""),
        source=record.get("source"),
        request_id=str(record.get("request_id") or ""),
        started_at=str(record.get("started_at") or ""),
        status=str(record.get("status") or "unknown"),
        provider=record.get("provider"),
        model=record.get("model"),
        usage_mode=record.get("token_usage_mode"),
        duration_ms=record.get("duration_ms") if isinstance(record.get("duration_ms"), (int, float)) else None,
        usage={key: usage.get(key) for key in (
            "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")},
        system_chars=0,
        tools_n=len(schemas),
        tools_chars=0,
        msgs_n=len(messages),
        msgs_chars=0,
        tool_result_chars=0,
        tool_result_n=0,
        tool_result_errors=0,
        text_chars=0,
        thinking_chars=0,
        tool_uses=[],
        error_type=(record.get("error") or {}).get("type") if record.get("error") else None,
    )
    system = request.get("system")
    if system is None:
        system = [message for message in messages if message.get("role") == "system"]
    row.system_chars = _text_length(system)
    row.tools_chars = len(json.dumps(schemas, ensure_ascii=False, default=str))

    tool_results: dict[str, int] = {}
    for message in messages:
        role = message.get("role")
        content = message.get("content")
        if role == "tool":
            blocks = [{"type": "tool_result", "tool_use_id": message.get("tool_call_id"),
                       "content": content, "is_error": False}]
        elif isinstance(content, list):
            blocks = list(content)
        else:
            row.msgs_chars += _text_length(content)
            continue
        for block in blocks:
            if not isinstance(block, dict):
                row.msgs_chars += _text_length(block)
                continue
            kind = block.get("type")
            if kind == "tool_result":
                call_id = block.get("tool_use_id")
                size = _text_length(block.get("content"))
                is_error = bool(block.get("is_error"))
                row.tool_result_chars += size
                row.tool_result_n += 1
                row.tool_result_errors += int(is_error)
                if call_id:
                    tool_results[str(call_id)] = size
            elif kind == "tool_use":
                call_id = str(block.get("id") or "")
                name = block.get("name") or "unknown"
                if call_id:
                    id_to_name[call_id] = name
                input_head = json.dumps(block.get("input"), ensure_ascii=False, default=str)
                existing = tools.get(call_id)
                if existing is None:
                    tools[call_id] = ToolCallRow(
                        tool=name, call_id=call_id,
                        session_id=row.session_id, run_id=row.run_id,
                        input_key=input_head[:2000], input_head=input_head[:_MAX_TOOL_INPUT_HEAD],
                        result_chars=None, is_error=None, error_head="",
                        started_at=row.started_at,
                    )
                elif existing.tool == "unknown":
                    existing.tool = name
                row.msgs_chars += len(input_head)
            else:
                row.msgs_chars += _block_text(block)
    # Messages recorded for chat-completions providers keep results in role=tool
    # entries that the loop above already handled; assistant text/thinking flow
    # through the generic branch.
    response = record.get("response") or {}
    for block in response.get("content") or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            row.text_chars += _text_length(block.get("text"))
        elif kind == "thinking":
            row.thinking_chars += _text_length(block.get("thinking"))
        elif kind == "tool_use":
            call_id = str(block.get("id") or "")
            name = block.get("name") or "unknown"
            row.tool_uses.append({"name": name, "call_id": call_id})
            if call_id:
                existing = tools.get(call_id)
                if existing is None:
                    input_head = json.dumps(block.get("input"), ensure_ascii=False, default=str)
                    tools[call_id] = ToolCallRow(
                        tool=name, call_id=call_id,
                        session_id=row.session_id, run_id=row.run_id,
                        input_key=input_head[:2000], input_head=input_head[:_MAX_TOOL_INPUT_HEAD],
                        result_chars=None, is_error=None, error_head="",
                        started_at=row.started_at,
                    )
                elif existing.tool == "unknown":
                    existing.tool = name
    for call_id, size in tool_results.items():
        tool = tools.get(call_id)
        if tool is None:
            tools[call_id] = ToolCallRow(
                tool=id_to_name.get(call_id) or "unknown", call_id=call_id,
                session_id=row.session_id, run_id=row.run_id,
                input_key=None, input_head=None,
                result_chars=size, is_error=False, error_head="",
                started_at=row.started_at,
            )
        elif tool.result_chars is None:
            tool.result_chars = size
            tool.is_error = False
    return row


def _error_message(head: str) -> str | None:
    try:
        data = json.loads(head)
    except ValueError:
        found = re.search(r'"summary"\s*:\s*"((?:[^"\\]|\\.){0,160})', head)
        return found.group(1)[:160] if found else None
    for key in ("summary", "result", "error", "message"):
        value = data.get(key)
        if isinstance(value, str) and value:
            return value[:160]
    if isinstance(data.get("data"), dict):
        for key in ("error", "message"):
            if isinstance(data["data"].get(key), str):
                return data["data"][key][:160]
    return None


def _distribution(values: Iterable[float]) -> dict:
    values = sorted(values)
    if not values:
        return {"count": 0}
    def percentile(q: float) -> float:
        return values[min(len(values) - 1, int(q * len(values)))]
    return {
        "count": len(values),
        "p50": percentile(0.5), "p90": percentile(0.9), "p99": percentile(0.99),
        "max": values[-1], "mean": round(sum(values) / len(values), 1),
        "sum": round(sum(values), 1),
    }


def scan_store(
    store: ModelTrajectoryStore, *, since: str | None = None
) -> tuple[list[dict], dict[str, ToolCallRow], Counter]:
    """One bounded pass; rows carry no payloads, tools carry bounded heads only."""
    rows: list[dict] = []
    tools: dict[str, ToolCallRow] = {}
    unreadable = Counter()
    directory = Path(store.directory)
    if not directory.is_dir():
        return rows, tools, unreadable
    for session_dir in directory.iterdir():
        if not session_dir.is_dir():
            continue
        for path in session_dir.glob("*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                unreadable["unreadable_records"] += 1
                continue
            if not isinstance(record, dict) or not record.get("request_id"):
                unreadable["unreadable_records"] += 1
                continue
            if since and str(record.get("started_at") or "")[:10] < since:
                continue
            row = _scan_record(record, tools)
            if row is None:
                unreadable["unreadable_records"] += 1
                continue
            rows.append({"row": row, "record": record})
    _attach_error_heads(rows, tools)
    return rows, tools, unreadable


def _attach_error_heads(rows: list[dict], tools: dict[str, ToolCallRow]) -> None:
    """Fill error_head from the request that carried the failing tool result."""
    for entry in rows:
        record = entry["record"]
        messages = (record.get("request") or {}).get("messages") or []
        for message in messages:
            content = message.get("content")
            blocks = (
                [{"type": "tool_result", "tool_use_id": message.get("tool_call_id"),
                  "content": content, "is_error": False}]
                if message.get("role") == "tool"
                else content if isinstance(content, list) else []
            )
            for block in blocks:
                if not isinstance(block, dict) or block.get("type") != "tool_result":
                    continue
                if not block.get("is_error"):
                    continue
                tool = tools.get(str(block.get("tool_use_id") or ""))
                if tool is None or tool.error_head:
                    continue
                tool.is_error = True
                tool.error_head = _text_length_head(block.get("content"), _MAX_ERROR_HEAD)


def _text_length_head(content: Any, limit: int) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        text = "".join(
            item.get("text") if isinstance(item, dict) and isinstance(item.get("text"), str)
            else json.dumps(item, ensure_ascii=False, default=str)
            for item in content
        )
    else:
        text = json.dumps(content, ensure_ascii=False, default=str)
    return text[:limit]


def summarize(rows: list[dict], tools: dict[str, ToolCallRow], *, unreadable: Counter | None = None) -> dict:
    calls = [entry["row"] for entry in rows]
    completed = [call for call in calls if call.status == "completed"]
    reported = [call for call in calls if call.usage.get("input_tokens")]
    composition = {
        "system_chars": sum(call.system_chars for call in calls),
        "tool_schema_chars": sum(call.tools_chars for call in calls),
        "message_chars": sum(call.msgs_chars for call in calls),
        "tool_result_chars": sum(call.tool_result_chars for call in calls),
    }
    composition_total = sum(composition.values()) or 1

    tool_outcome: dict[str, dict] = defaultdict(lambda: {"calls": 0, "errors": 0, "without_result": 0})
    for tool in tools.values():
        cell = tool_outcome[tool.tool]
        cell["calls"] += 1
        cell["errors"] += int(bool(tool.is_error))
        cell["without_result"] += int(tool.is_error is None)

    causes: Counter = Counter()
    cause_examples: dict[str, str] = {}
    for tool in tools.values():
        if not tool.is_error:
            continue
        message = _error_message(tool.error_head) or "（未能解析错误正文）"
        message = re.sub(r"\d+", "N", message)
        causes[message] += 1
        cause_examples.setdefault(message, f"{tool.tool} {tool.session_id[:40]} {tool.call_id}")

    repeats: Counter = Counter()
    seen: dict[tuple, int] = {}
    for tool in tools.values():
        if tool.input_key is None:
            continue
        key = (tool.session_id, tool.run_id, tool.tool, tool.input_key)
        seen[key] = seen.get(key, 0) + 1
    repeats = Counter({key: count - 1 for key, count in seen.items() if count > 1})

    by_provider: dict[str, dict] = defaultdict(lambda: {"calls": 0, "input_reported": 0})
    for call in calls:
        key = f"{call.provider}/{call.model} [{call.usage_mode}]"
        cell = by_provider[key]
        cell["calls"] += 1
        cell["input_reported"] += int(bool(call.usage.get("input_tokens")))

    monthly: Counter = Counter(call.started_at[:7] for call in calls)
    monthly_errors: Counter = Counter()
    for tool in tools.values():
        if tool.is_error:
            monthly_errors[(tool.started_at or "????-??")[:7]] += 1

    tool_use_frequency: Counter = Counter(
        use["name"] for call in calls for use in call.tool_uses
    )
    largest = sorted(calls, key=lambda call: -call.msgs_chars)[:_MAX_LISTED]
    duration_by_provider: dict[str, dict] = {}
    for call in completed:
        if call.duration_ms is None:
            continue
        duration_by_provider.setdefault(f"{call.provider}/{call.model}", []).append(call.duration_ms)

    redundant_by_tool: Counter = Counter()
    for (session, run, name, _input), count in repeats.items():
        redundant_by_tool[name] += count
    return {
        "evaluator": {"name": "model_trace_report", "version": REPORT_VERSION, "method": "code"},
        "scope": "model_trajectory_store",
        "generated_at": date.today().isoformat(),
        "overview": {
            "model_calls": len(calls),
            "sessions": len({call.session_id for call in calls}),
            "root_sessions": len({call.root_session_id for call in calls}),
            "runs": len({(call.session_id, call.run_id) for call in calls}),
            "first_call": min((call.started_at for call in calls), default=None),
            "last_call": max((call.started_at for call in calls), default=None),
            "unreadable_records": dict(unreadable or {}),
        },
        "status": dict(Counter(call.status for call in calls)),
        "context_composition": {
            **composition,
            "share": {key: round(value / composition_total, 4) for key, value in composition.items()},
        },
        "tool_calls": {
            "unique": len(tools),
            "by_tool": dict(sorted(
                ((name, cell) for name, cell in tool_outcome.items()),
                key=lambda item: -item[1]["calls"],
            )),
            "error_rate": round(
                sum(cell["errors"] for cell in tool_outcome.values()) / max(1, len(tools)), 4
            ),
            "failure_causes": [
                {"count": count, "cause": cause, "example": cause_examples.get(cause, "")}
                for cause, count in causes.most_common(30)
            ],
            "repeated_calls": {
                "redundant_total": sum(repeats.values()),
                "groups": len(repeats),
                "by_tool": dict(redundant_by_tool.most_common(12)),
                "worst_groups": [
                    {"count": count, "tool": key[2], "session": key[0][:48],
                     "input_head": _find_input_head(tools, key) or key[3][:120]}
                    for key, count in repeats.most_common(6)
                ],
            },
        },
        "usage_reporting": {
            "input_reported_share": round(len(reported) / max(1, len(calls)), 4),
            "unreported_calls": len(calls) - len(reported),
            "by_provider": dict(sorted(by_provider.items(), key=lambda item: -item[1]["calls"])),
        },
        "tool_use_frequency": dict(tool_use_frequency.most_common(40)),
        "monthly": {
            "model_calls": dict(sorted(monthly.items())),
            "tool_errors": dict(sorted(monthly_errors.items())),
        },
        "duration_ms_by_provider": {
            key: _distribution(values) for key, values in duration_by_provider.items()
        },
        "largest_contexts": [
            {"msgs_chars": call.msgs_chars, "msgs_n": call.msgs_n, "tool_result_chars": call.tool_result_chars,
             "source": call.source, "started_at": call.started_at, "session_id": call.session_id[:48]}
            for call in largest
        ],
        "failed_model_calls_by_error_type": dict(Counter(
            call.error_type for call in calls if call.error_type).most_common(12)),
    }


def _find_input_head(tools: dict[str, ToolCallRow], key: tuple) -> str | None:
    session, run, name, input_key = key
    for tool in tools.values():
        if (tool.session_id, tool.run_id, tool.tool, tool.input_key) == key:
            return tool.input_head
    return None


def compare_reports(baseline: dict, candidate: dict) -> dict:
    """Delta of the KPIs a fix should move; suitable for before/after re-measures."""
    def kpis(report: dict) -> dict:
        tools = report["tool_calls"]
        return {
            "model_calls": report["overview"]["model_calls"],
            "tool_error_rate": tools["error_rate"],
            "redundant_tool_calls": tools["repeated_calls"]["redundant_total"],
            "input_reported_share": report["usage_reporting"]["input_reported_share"],
            "composition_share": report["context_composition"]["share"],
        }
    base, cand = kpis(baseline), kpis(candidate)
    deltas = {}
    for key in base:
        if key == "composition_share":
            deltas[key] = {
                layer: round(cand["composition_share"].get(layer, 0) - base["composition_share"].get(layer, 0), 4)
                for layer in base["composition_share"]
            }
        elif isinstance(base[key], (int, float)):
            deltas[key] = round(cand[key] - base[key], 4)
    return {"baseline": base, "candidate": cand, "delta": deltas}


def build_report(store: ModelTrajectoryStore, *, since: str | None = None) -> dict:
    rows, tools, unreadable = scan_store(store, since=since)
    return summarize(rows, tools, unreadable=unreadable)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--store-dir", help="model_trajectory directory (default: deployment registry)")
    parser.add_argument("--since", help="only include calls started on/after YYYY-MM-DD")
    parser.add_argument("--output", help="write the JSON report here instead of stdout")
    args = parser.parse_args(argv)
    store = ModelTrajectoryStore(directory=args.store_dir) if args.store_dir else ModelTrajectoryStore()
    report = build_report(store, since=args.since)
    text = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    if args.output:
        Path(args.output).write_text(text + "\n", encoding="utf-8")
    else:
        sys.stdout.write(text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
