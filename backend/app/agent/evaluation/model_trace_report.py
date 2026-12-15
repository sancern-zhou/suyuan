"""Deterministic evaluation report over recorded model calls.

Phase-3 (调用轨迹评测) offline analyzer for the ``model_trajectory`` store. One
bounded pass compresses every provider call into a payload-free feature row and
every tool call (deduped by ``tool_use_id`` across resends) into one outcome
row, then derives the checks that matter for context management:

- request composition (system / tool schemas / user text / thinking / tool
  arguments / tool results / multimodal payloads),
- unique tool-call outcomes, failure causes and when each cause was active,
- repeated identical tool calls inside one run (redundant provider work),
- usage-reporting gaps per provider and token-usage mode,
- duration distributions per provider and per context-size bucket.

Run offline with::

    python -m app.agent.evaluation.model_trace_report --store-dir ABS [--since YYYY-MM-DD]

Everything is read-only and dependency-free. The web admin route runs the same
CLI in a subprocess, so a multi-gigabyte store never parses inside a web worker.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from app.services.model_trajectory import ModelTrajectoryStore

REPORT_VERSION = "3"
_MAX_STATUS_PAYLOAD_CHARS = 65_536
_RESULT_STATUSES = {"success", "empty", "partial", "failed", "created"}
_MAX_TOOL_INPUT_HEAD = 600
# Error envelopes put long metadata before "summary"; a short head hides the cause.
_MAX_ERROR_HEAD = 2000
_MAX_LISTED = 12
_MAX_CAUSES = 30
_SIZABLE_CONTEXT = 50_000

#: Request parts, in rendering order. Their sum is the whole context sent.
COMPOSITION_PARTS = (
    "system", "tool_schema", "user_text", "assistant_text", "assistant_thinking",
    "tool_use_args", "tool_result", "multimodal",
)
_CONTEXT_BUCKETS = (
    ("<50K", 0, 50_000), ("50-150K", 50_000, 150_000),
    ("150-400K", 150_000, 400_000), ("≥400K", 400_000, None),
)
_TEXT_PART_BY_ROLE = {"user": "user_text", "assistant": "assistant_text", "system": "system"}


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
    tools_n: int
    msgs_n: int
    tool_result_n: int
    tool_result_errors: int
    text_chars: int
    thinking_chars: int
    tool_uses: list
    error_type: str | None
    parts: dict

    @property
    def msgs_chars(self) -> int:
        """Message-body chars: everything except the system prompt and tool schemas."""
        return sum(value for key, value in self.parts.items() if key not in {"system", "tool_schema"})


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
    result_status: str | None = None


def _result_status(content: Any) -> str | None:
    if isinstance(content, str):
        if len(content) > _MAX_STATUS_PAYLOAD_CHARS or not content.lstrip().startswith("{"):
            return None
        try:
            content = json.loads(content)
        except (ValueError, RecursionError):
            return None
    if isinstance(content, dict):
        status = content.get("status")
        if isinstance(status, str) and status in _RESULT_STATUSES:
            return status
    return None


def _text_length(content: Any) -> int:
    if content is None:
        return 0
    if isinstance(content, str):
        return len(content)
    if isinstance(content, list):
        return sum(_text_length(item.get("text") if isinstance(item, dict) else item) for item in content)
    return _value_length(content)


def _value_length(value: Any) -> int:
    """Payload size without serializing: base64 images are megabytes per block."""
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value)
    if isinstance(value, dict):
        return sum(len(str(key)) + _value_length(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return sum(_value_length(item) for item in value)
    return len(str(value))


def _head(content: Any, limit: int) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content[:limit]
    if isinstance(content, list):
        text = "".join(
            item["text"] if isinstance(item, dict) and isinstance(item.get("text"), str)
            else json.dumps(item, ensure_ascii=False, default=str)
            for item in content
        )
    else:
        text = json.dumps(content, ensure_ascii=False, default=str)
    return text[:limit]


def _error_message(head: str) -> str | None:
    """The human-facing line of a tool error: envelope summary, else the raw text."""
    if not head:
        return None
    data = None
    if head.lstrip()[:1] == "{":
        try:
            data = json.loads(head)
        except ValueError:
            # Truncated JSON (long envelopes): take the summary, else the first named problem.
            found = re.search(r'"summary"\s*:\s*"((?:[^"\\]|\\.){0,160})', head)
            if found:
                return found.group(1)[:160]
            code = re.search(r'"code"\s*:\s*"([^"]{1,80})"', head)
            message = re.search(r'"message"\s*:\s*"((?:[^"\\]|\\.){0,120})', head)
            named = "；".join(part for part in (code.group(1) if code else None,
                                                message.group(1) if message else None) if part)
            return (named or head)[:160]
        if not isinstance(data, dict):
            return head[:160]
        for key in ("summary", "result", "error", "message", "detail", "reason", "msg"):
            value = data.get(key)
            if isinstance(value, str) and value:
                return value[:160]
        for key in ("data", "error", "detail"):
            inner = data.get(key)
            if isinstance(inner, dict):
                for name in ("error", "message", "summary"):
                    if isinstance(inner.get(name), str):
                        return inner[name][:160]
        # Some envelopes only carry a list of problems: name the first one.
        for key in ("warnings", "errors", "issues", "problems"):
            items = data.get(key)
            if isinstance(items, list) and items and isinstance(items[0], dict):
                first = items[0]
                text = "；".join(str(first[name]) for name in ("code", "message", "error", "msg")
                                if isinstance(first.get(name), str))
                return (text or head)[:160]
    return head[:160]


def _issue_tool_call(
    tools: dict[str, ToolCallRow], call_id: str, name: str, input_text: str, row: ModelCallRow
) -> None:
    """Register a call from the record whose response issued it."""
    tool = tools.get(call_id)
    if tool is None:
        tools[call_id] = ToolCallRow(
            tool=name, call_id=call_id, session_id=row.session_id, run_id=row.run_id,
            input_key=input_text[:2000] or None, input_head=input_text[:_MAX_TOOL_INPUT_HEAD] or None,
            result_chars=None, is_error=None, error_head="", started_at=row.started_at,
        )
        return
    # The result was scanned before the issuing record: the outcome row exists as
    # "unknown". The issuing record owns identity, arguments and the real start time.
    tool.tool = name
    tool.session_id, tool.run_id = row.session_id, row.run_id
    tool.input_key, tool.input_head = input_text[:2000] or None, input_text[:_MAX_TOOL_INPUT_HEAD] or None
    tool.started_at = row.started_at


def _scan_record(
    record: dict, tools: dict[str, ToolCallRow], names: dict[str, str], *, keep_orphans: bool
) -> ModelCallRow:
    request = record.get("request") or {}
    messages = request.get("messages") or []
    schemas = request.get("tools") or []
    usage = (record.get("response") or {}).get("usage") or {}
    started_at = str(record.get("started_at") or "")
    session_id = str(record.get("session_id") or "")
    run_id = str(record.get("run_id") or "")
    error = record.get("error")
    parts: Counter = Counter()
    row = ModelCallRow(
        session_id=session_id,
        root_session_id=str(record.get("root_session_id") or session_id),
        run_id=run_id,
        source=record.get("source"),
        request_id=str(record.get("request_id") or ""),
        started_at=started_at,
        status=str(record.get("status") or "unknown"),
        provider=record.get("provider"),
        model=record.get("model"),
        usage_mode=record.get("token_usage_mode"),
        duration_ms=record.get("duration_ms") if isinstance(record.get("duration_ms"), (int, float)) else None,
        usage={key: usage.get(key) for key in (
            "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")},
        tools_n=len(schemas),
        msgs_n=len(messages),
        tool_result_n=0,
        tool_result_errors=0,
        text_chars=0,
        thinking_chars=0,
        tool_uses=[],
        error_type=error.get("type") if isinstance(error, dict) else None,
        parts={},
    )
    system = request.get("system")
    if system is not None:
        parts["system"] += _text_length(system)  # else: system-role messages, counted in the loop
    parts["tool_schema"] += len(json.dumps(schemas, ensure_ascii=False, default=str))

    tool_results: dict[str, int] = {}
    error_heads: dict[str, str] = {}
    result_statuses: dict[str, str] = {}

    def take_result(call_id: str, content: Any, is_error: bool) -> None:
        size = 0
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and isinstance(item.get("text"), str):
                    size += len(item["text"])
                else:
                    parts["multimodal"] += _value_length(item)
        else:
            size = _text_length(content)
        parts["tool_result"] += size
        row.tool_result_n += 1
        if call_id:
            tool_results[call_id] = size
            status = _result_status(content)
            if status is not None:
                previous = result_statuses.setdefault(call_id, status)
                if previous != status:
                    result_statuses[call_id] = "conflicting"
        if not is_error:
            return
        row.tool_result_errors += 1
        head = _head(content, _MAX_ERROR_HEAD)
        tool = tools.get(call_id) if call_id else None
        if tool is None:
            # The issuing record is not scanned yet: keep the head until it is.
            error_heads[call_id] = head
        elif not tool.error_head:
            tool.is_error = True
            tool.error_head = head

    for message in messages:
        role = message.get("role")
        content = message.get("content")
        if role == "tool":
            take_result(str(message.get("tool_call_id") or ""), content, False)
            continue
        text_part = _TEXT_PART_BY_ROLE.get(role, "user_text")
        if not isinstance(content, list):
            parts[text_part] += _text_length(content)
            continue
        for block in content:
            if not isinstance(block, dict):
                parts[text_part] += _text_length(block)
                continue
            kind = block.get("type")
            if kind == "tool_result":
                take_result(str(block.get("tool_use_id") or ""), block.get("content"), bool(block.get("is_error")))
            elif kind == "tool_use":
                parts["tool_use_args"] += len(json.dumps(block.get("input"), ensure_ascii=False, default=str))
                call_id = str(block.get("id") or "")
                if call_id:
                    names.setdefault(call_id, str(block.get("name") or "unknown"))
            elif kind in {"thinking", "redacted_thinking"}:
                parts["assistant_thinking"] += _text_length(block.get("thinking"))
            elif kind == "text":
                parts[text_part] += _text_length(block.get("text"))
            else:
                # image / document / unknown blocks: payload size, never serialized.
                parts["multimodal"] += _value_length(block)

    response = record.get("response") or {}
    for block in response.get("content") or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            row.text_chars += _text_length(block.get("text"))
        elif kind in {"thinking", "redacted_thinking"}:
            row.thinking_chars += _text_length(block.get("thinking"))
        elif kind == "tool_use":
            call_id = str(block.get("id") or "")
            name = str(block.get("name") or "unknown")
            row.tool_uses.append({"name": name, "call_id": call_id})
            if call_id:
                _issue_tool_call(
                    tools, call_id, name,
                    json.dumps(block.get("input"), ensure_ascii=False, default=str), row,
                )

    for call_id, size in tool_results.items():
        tool = tools.get(call_id)
        status = result_statuses.get(call_id)
        if tool is None:
            if keep_orphans:
                # No scanned record issued it (unreadable or inherited history): keep the outcome.
                tools[call_id] = ToolCallRow(
                    tool="unknown", call_id=call_id, session_id=session_id, run_id=run_id,
                    input_key=None, input_head=None, result_chars=size,
                    is_error=call_id in error_heads,
                    error_head=error_heads.get(call_id, ""), started_at=started_at,
                    result_status=status,
                )
            continue
        head = error_heads.get(call_id)
        if head is not None:
            tool.is_error = True
            if len(head) > len(tool.error_head):
                tool.error_head = head
        if status is not None:
            tool.result_status = (
                "conflicting" if tool.result_status not in (None, status) else status
            )
        if tool.result_chars is None or size > tool.result_chars:
            tool.result_chars = size
            if tool.is_error is None:
                tool.is_error = bool(tool.error_head)
        if tool.input_key is None and started_at and tool.started_at and started_at < tool.started_at:
            tool.started_at = started_at
    row.parts = dict(parts)
    return row


def _distribution(values: list[float]) -> dict:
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


def _since_epoch(since: str) -> float:
    return datetime.strptime(since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()


def scan_store(
    store: ModelTrajectoryStore, *, since: str | None = None
) -> tuple[list[ModelCallRow], dict[str, ToolCallRow], Counter]:
    """One pass over the store. Rows carry no payloads; nothing raw is retained.

    A record is written twice (session directory and root-session directory)
    when the call belongs to a sub-agent, so files are deduped by request id.

    Files older than ``since`` are skipped by mtime before parsing: a record is
    first written when its call starts and rewritten until it finishes, so its
    mtime is never earlier than ``started_at``.
    """
    rows: list[ModelCallRow] = []
    tools: dict[str, ToolCallRow] = {}
    names: dict[str, str] = {}
    unreadable: Counter = Counter()
    directory = Path(store.directory)
    if not directory.is_dir():
        return rows, tools, unreadable
    mtime_floor = _since_epoch(since) if since else None
    seen: set[str] = set()
    for session_dir in directory.iterdir():
        if not session_dir.is_dir():
            continue
        for path in session_dir.glob("*.json"):
            request_id = path.stem
            if request_id in seen:
                continue
            seen.add(request_id)
            try:
                if mtime_floor is not None and path.stat().st_mtime < mtime_floor:
                    continue
                text = path.read_text(encoding="utf-8")
            except OSError:
                unreadable["unreadable_records"] += 1
                continue
            try:
                record = json.loads(text)
            except ValueError:
                unreadable["unreadable_records"] += 1
                continue
            if not isinstance(record, dict) or not record.get("request_id"):
                unreadable["unreadable_records"] += 1
                continue
            if since and str(record.get("started_at") or "")[:10] < since:
                continue
            rows.append(_scan_record(record, tools, names, keep_orphans=not since))
    for tool in tools.values():
        if tool.tool == "unknown" and tool.call_id in names:
            tool.tool = names[tool.call_id]
    return rows, tools, unreadable


def summarize(
    calls: list[ModelCallRow], tools: dict[str, ToolCallRow], *, unreadable: Counter | None = None
) -> dict:
    composition = {part: sum(call.parts.get(part, 0) for call in calls) for part in COMPOSITION_PARTS}
    composition_total = sum(composition.values()) or 1

    tool_outcome: dict[str, dict] = defaultdict(lambda: {"calls": 0, "errors": 0, "without_result": 0})
    result_outcome: dict[str, dict] = defaultdict(lambda: {"calls": 0, "error_flags": 0})
    for tool in tools.values():
        cell = tool_outcome[tool.tool]
        cell["calls"] += 1
        cell["errors"] += int(bool(tool.is_error))
        cell["without_result"] += int(tool.is_error is None)
        status = tool.result_status or ("missing" if tool.result_chars is None else "unknown")
        result_outcome[status]["calls"] += 1
        result_outcome[status]["error_flags"] += int(tool.is_error is True)
    for cell in tool_outcome.values():
        cell["error_rate"] = round(cell["errors"] / cell["calls"], 4) if cell["calls"] else 0.0

    causes: dict[str, dict] = {}
    for tool in tools.values():
        if not tool.is_error:
            continue
        message = re.sub(r"\d+", "N", _error_message(tool.error_head) or "（未能解析错误正文）")[:160]
        cause = causes.setdefault(message, {
            "cause": message, "count": 0, "tools": Counter(), "first_seen": tool.started_at,
            "last_seen": tool.started_at, "by_month": Counter(), "example": "",
        })
        cause["count"] += 1
        cause["tools"][tool.tool] += 1
        month = (tool.started_at or "")[:7]
        if month:
            cause["by_month"][month] += 1
        if tool.started_at:
            cause["first_seen"] = min(cause["first_seen"] or tool.started_at, tool.started_at)
            cause["last_seen"] = max(cause["last_seen"] or tool.started_at, tool.started_at)
        cause["example"] = cause["example"] or f"{tool.tool} · {tool.input_head or ''}"[:200]
    failure_causes = [
        {**cause, "tools": dict(cause["tools"].most_common(4)),
         "by_month": dict(sorted(cause["by_month"].items()))}
        for cause in sorted(causes.values(), key=lambda item: -item["count"])[:_MAX_CAUSES]
    ]

    seen: Counter = Counter(
        (tool.session_id, tool.run_id, tool.tool, tool.input_key)
        for tool in tools.values() if tool.input_key is not None
    )
    repeats = {key: count - 1 for key, count in seen.items() if count > 1}
    redundant_by_tool: Counter = Counter()
    for (_session, _run, name, _input), count in repeats.items():
        redundant_by_tool[name] += count
    input_heads = {
        (tool.session_id, tool.run_id, tool.tool, tool.input_key): tool.input_head
        for tool in tools.values() if tool.input_key is not None
    }

    by_provider: dict[str, dict] = defaultdict(lambda: {"calls": 0, "input_reported": 0})
    durations: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    sizable_shares: list[float] = []
    for call in calls:
        key = f"{call.provider}/{call.model} [{call.usage_mode}]"
        by_provider[key]["calls"] += 1
        by_provider[key]["input_reported"] += int(bool(call.usage.get("input_tokens")))
        body = call.msgs_chars
        if body >= _SIZABLE_CONTEXT and body >= call.parts.get("tool_result", 0):
            sizable_shares.append(round(call.parts.get("tool_result", 0) / body, 4))
        if call.status != "completed" or call.duration_ms is None:
            continue
        for label, low, high in _CONTEXT_BUCKETS:
            if body >= low and (high is None or body < high):
                durations[f"{call.provider}/{call.model}"][label].append(call.duration_ms)
                break

    months = sorted({call.started_at[:7] for call in calls if call.started_at}
                    | {(tool.started_at or "")[:7] for tool in tools.values() if tool.started_at})
    model_by_month = Counter(call.started_at[:7] for call in calls if call.started_at)
    tool_by_month = Counter((tool.started_at or "")[:7] for tool in tools.values())
    errors_by_month = Counter((tool.started_at or "")[:7] for tool in tools.values() if tool.is_error)
    monthly: dict[str, dict] = {}
    for month in months:
        monthly[month] = {
            "model_calls": model_by_month[month], "tool_calls": tool_by_month[month],
            "tool_errors": errors_by_month[month],
            "tool_error_rate": round(errors_by_month[month] / tool_by_month[month], 4) if tool_by_month[month] else None,
        }

    largest = sorted(calls, key=lambda call: -call.msgs_chars)[:_MAX_LISTED]
    reported = [call for call in calls if call.usage.get("input_tokens")]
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
            "tool_result_share_per_request": _distribution(sizable_shares),
            "tool_result_share_basis": f"requests whose message body is >= {_SIZABLE_CONTEXT:,} chars",
        },
        "tool_calls": {
            "unique": len(tools),
            "errors": sum(cell["errors"] for cell in tool_outcome.values()),
            "error_rate": round(
                sum(cell["errors"] for cell in tool_outcome.values()) / max(1, len(tools)), 4
            ),
            "by_tool": dict(sorted(tool_outcome.items(), key=lambda item: (-item[1]["errors"], -item[1]["calls"]))),
            "by_result_status": dict(sorted(result_outcome.items())),
            "failure_causes": failure_causes,
            "repeated_calls": {
                "redundant_total": sum(repeats.values()),
                "groups": len(repeats),
                "by_tool": dict(redundant_by_tool.most_common(12)),
                "worst_groups": [
                    {"count": count, "tool": key[2], "session": key[0], "run_id": key[1],
                     "input_head": input_heads.get(key) or key[3][:120]}
                    for key, count in sorted(repeats.items(), key=lambda item: -item[1])[:6]
                ],
            },
        },
        "usage_reporting": {
            "input_reported_share": round(len(reported) / max(1, len(calls)), 4),
            "unreported_calls": len(calls) - len(reported),
            "by_provider": dict(sorted(by_provider.items(), key=lambda item: -item[1]["calls"])),
        },
        "tool_use_frequency": dict(Counter(
            use["name"] for call in calls for use in call.tool_uses
        ).most_common(40)),
        "monthly": monthly,
        "duration_ms_by_provider": {
            key: {
                "overall": _distribution([ms for bucket in buckets.values() for ms in bucket]),
                "by_context_bucket": {
                    label: _distribution(buckets.get(label, [])) for label, _, _ in _CONTEXT_BUCKETS
                },
            }
            for key, buckets in durations.items()
        },
        # Identifiers stay whole: the page links a row back to its run diagnosis.
        "largest_contexts": [
            {"msgs_chars": call.msgs_chars, "msgs_n": call.msgs_n, "source": call.source,
             "started_at": call.started_at, "session_id": call.session_id,
             "run_id": call.run_id, "tool_result_chars": call.parts.get("tool_result", 0),
             "multimodal_chars": call.parts.get("multimodal", 0)}
            for call in largest
        ],
        "failed_model_calls_by_error_type": dict(Counter(
            call.error_type for call in calls if call.error_type).most_common(12)),
    }


def build_report(store: ModelTrajectoryStore, *, since: str | None = None) -> dict:
    calls, tools, unreadable = scan_store(store, since=since)
    return summarize(calls, tools, unreadable=unreadable)


_MAX_RUN_FAILURES = 10
_MAX_RUN_REPEATS = 5


def index_runs(calls: list[ModelCallRow], tools: dict[str, ToolCallRow]) -> list[dict]:
    """One row per run, newest first, carrying the evidence a diagnosis needs.

    The store-wide report says *what* goes wrong; these rows say *where*: which
    run hit a failure cause, with the tool and the head of its arguments. They
    are payload-free like the feature rows, so an admin page can serve them
    from the cached file without touching the store.
    """
    runs: dict[tuple[str, str], dict] = {}
    for call in calls:
        run = runs.setdefault((call.session_id, call.run_id), {
            "session_id": call.session_id, "root_session_id": call.root_session_id,
            "run_id": call.run_id, "source": call.source,
            "first_call": call.started_at, "last_call": call.started_at,
            "model_calls": 0, "model_failures": 0, "provider": call.provider, "model": call.model,
            "tool_calls": 0, "tool_errors": 0, "redundant_calls": 0,
            "context_chars": 0, "max_context_chars": 0, "max_multimodal_chars": 0,
            "duration_ms": 0.0, "failures": [], "repeats": [],
        })
        run["model_calls"] += 1
        run["model_failures"] += int(call.status == "failed")
        if call.started_at:
            run["first_call"] = min(run["first_call"] or call.started_at, call.started_at)
            run["last_call"] = max(run["last_call"] or call.started_at, call.started_at)
        if call.provider and call.model:
            run["provider"], run["model"] = call.provider, call.model
        body = call.msgs_chars
        run["context_chars"] += body
        run["max_context_chars"] = max(run["max_context_chars"], body)
        run["max_multimodal_chars"] = max(run["max_multimodal_chars"], call.parts.get("multimodal", 0))
        if call.status == "completed" and call.duration_ms is not None:
            run["duration_ms"] += call.duration_ms

    grouped: dict[tuple[str, str], Counter] = defaultdict(Counter)
    heads: dict[tuple, str] = {}
    for tool in tools.values():
        run = runs.get((tool.session_id, tool.run_id))
        if run is None:
            continue
        run["tool_calls"] += 1
        run["tool_errors"] += int(bool(tool.is_error))
        if tool.is_error:
            run["failures"].append({
                "tool": tool.tool, "at": tool.started_at, "call_id": tool.call_id,
                "cause": _error_message(tool.error_head) or "（空结果）",
                "input_head": (tool.input_head or "")[:200],
            })
        if tool.input_key is None:
            continue
        key = (tool.session_id, tool.run_id, tool.tool, tool.input_key)
        grouped[(tool.session_id, tool.run_id)][key] += 1
        heads[key] = tool.input_head or ""
    for (session_id, run_id), groups in grouped.items():
        run = runs[(session_id, run_id)]
        repeated = sorted((item for item in groups.items() if item[1] > 1), key=lambda item: -item[1])
        run["redundant_calls"] = sum(count - 1 for _key, count in repeated)
        run["repeats"] = [
            {"tool": key[2], "count": count, "input_head": (heads.get(key) or "")[:200]}
            for key, count in repeated[:_MAX_RUN_REPEATS]
        ]
    for run in runs.values():
        run["failures"].sort(key=lambda item: item["at"] or "", reverse=True)
        del run["failures"][_MAX_RUN_FAILURES:]
        run["duration_ms"] = round(run["duration_ms"], 1)
    return sorted(runs.values(), key=lambda run: run["last_call"] or "", reverse=True)


def _write_text_atomically(target: str, text: str) -> None:
    # Readers only ever see a complete file, whichever process wrote it.
    temporary = Path(f"{target}.{os.getpid()}.tmp")
    temporary.write_text(text + "\n", encoding="utf-8")
    for attempt in range(10):
        try:
            os.replace(temporary, target)
            return
        except PermissionError:
            # Windows refuses the swap while a reader holds the target open.
            if attempt == 9:
                temporary.unlink(missing_ok=True)
                raise
            time.sleep(0.2)


def compare_reports(baseline: dict, candidate: dict) -> dict:
    """Delta of the KPIs a fix should move; suitable for before/after re-measures."""
    def kpis(report: dict) -> dict:
        return {
            "model_calls": report["overview"]["model_calls"],
            "tool_error_rate": report["tool_calls"]["error_rate"],
            "redundant_tool_calls": report["tool_calls"]["repeated_calls"]["redundant_total"],
            "input_reported_share": report["usage_reporting"]["input_reported_share"],
            "composition_share": report["context_composition"]["share"],
        }

    def cause_counts(report: dict) -> dict[str, int]:
        return {cause["cause"]: cause["count"] for cause in report["tool_calls"]["failure_causes"]}

    base, cand = kpis(baseline), kpis(candidate)
    deltas = {}
    for key, value in base.items():
        if key == "composition_share":
            deltas[key] = {
                layer: round(cand["composition_share"].get(layer, 0) - value.get(layer, 0), 4)
                for layer in value
            }
        else:
            deltas[key] = round(cand[key] - value, 4)
    base_causes, cand_causes = cause_counts(baseline), cause_counts(candidate)
    cause_deltas = sorted(
        ({"cause": cause, "baseline": base_causes.get(cause, 0), "candidate": cand_causes.get(cause, 0),
          "delta": cand_causes.get(cause, 0) - base_causes.get(cause, 0)}
         for cause in set(base_causes) | set(cand_causes)),
        key=lambda item: (-abs(item["delta"]), -item["candidate"]),
    )[:_MAX_CAUSES]
    return {"baseline": base, "candidate": cand, "delta": deltas, "failure_cause_deltas": cause_deltas}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Report over recorded model calls (read-only).")
    parser.add_argument("--store-dir", help="model_trajectory directory (default: deployment registry)")
    parser.add_argument("--since", help="only include calls started on/after YYYY-MM-DD")
    parser.add_argument("--output", help="write the JSON report here instead of stdout")
    parser.add_argument("--runs-output", help="also write the per-run index (JSON) here")
    args = parser.parse_args(argv)
    store = ModelTrajectoryStore(directory=args.store_dir) if args.store_dir else ModelTrajectoryStore()
    started = datetime.now(timezone.utc)
    calls, tools, unreadable = scan_store(store, since=args.since)
    report = summarize(calls, tools, unreadable=unreadable)
    report["scan_seconds"] = round((datetime.now(timezone.utc) - started).total_seconds(), 1)
    report["since"] = args.since
    if not args.output:
        sys.stdout.write(json.dumps(report, ensure_ascii=False, indent=2, default=str) + "\n")
        return 0
    _write_text_atomically(args.output, json.dumps(report, ensure_ascii=False, indent=2, default=str))
    if args.runs_output:
        runs = index_runs(calls, tools)
        _write_text_atomically(args.runs_output, json.dumps({
            "since": args.since, "generated_at": datetime.now(timezone.utc).isoformat(),
            "runs": runs,
        }, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
