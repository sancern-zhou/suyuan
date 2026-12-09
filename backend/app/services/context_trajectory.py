"""Context composition and step events linked to the existing model trajectory."""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
import time
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import structlog

from app.utils.path_config import get_data_registry

logger = structlog.get_logger()
_MAX_EVENTS = 256
_RECORD_ID = re.compile(r"[0-9]{20}-[0-9a-f]{32}")
_step: ContextVar[ContextStep | None] = ContextVar("agent_context_step", default=None)


def is_trajectory_record_id(value: str) -> bool:
    return isinstance(value, str) and _RECORD_ID.fullmatch(value) is not None


def content_digest(value) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _tool_schema_name(schema: dict) -> str | None:
    return schema.get("name") or (schema.get("function") or {}).get("name")


def _schema_refs(schemas: list[dict], stubbed: set[str] | None = None) -> list[dict]:
    return [
        {"name": name, "schema_sha256": content_digest(schema), **({"stub": name in stubbed} if stubbed is not None else {})}
        for schema in schemas if (name := _tool_schema_name(schema))
    ]


def _assembly_summary(diagnostics, system, user_context, tools, stubbed, dynamic_sources, history):
    layers = diagnostics.get("context_layers", [])
    blocks = system if isinstance(system, list) else []
    rendered = {}
    for block in blocks:
        text = block.get("text", "") if isinstance(block, dict) else ""
        if isinstance(text, str) and text.startswith('<context_layer name="'):
            name = text[len('<context_layer name="'):].split('"', 1)[0]
            rendered[name] = content_digest(text)
    return {
        "token_estimates": diagnostics.get("totals", {}),
        "layers": [
            {**layer, "content_sha256": rendered[layer["name"]]} if layer.get("name") in rendered else layer
            for layer in layers
        ],
        "dynamic_sources": {name: content_digest(content) for name, content in dynamic_sources.items() if content},
        "system_sha256": content_digest(system),
        "current_turn_sha256": content_digest(user_context),
        "history_sha256": content_digest(history),
        "tools": _schema_refs(tools, stubbed),
    }


@dataclass(slots=True)
class ContextStep:
    step_id: str
    session_id: str
    run_id: str
    mode: str
    iteration: int
    phase: str
    started_at: str
    events: list[dict] = field(default_factory=list)
    dropped_events: int = 0
    closed: bool = False

    def record(self, kind: str, **data) -> None:
        if self.closed:
            return
        if len(self.events) == _MAX_EVENTS:
            self.dropped_events += 1
            return
        self.events.append({"type": kind, "sequence": len(self.events) + 1, **data})

    def record_model_call(self, request_id: str, source: str, tool_call_id: str | None) -> None:
        self.record("model_call", request_id=request_id, source=source, tool_call_id=tool_call_id)

    async def record_assembly(self, diagnostics, system, user_context, tools, stubbed, dynamic_sources, history) -> None:
        try:
            summary = await asyncio.to_thread(
                _assembly_summary, diagnostics, system, user_context, tools, stubbed, dynamic_sources, history
            )
        except Exception as exc:
            logger.warning("context_trajectory_assembly_unavailable", error_type=type(exc).__name__)
            self.record("assembly_unavailable")
            return
        self.record("assembly", **summary)

    async def record_runtime_event(self, event: dict) -> None:
        try:
            await self._record_runtime_event(event)
        except Exception as exc:
            logger.warning("context_trajectory_event_unavailable", error_type=type(exc).__name__)
            self.record("runtime_event_unavailable")

    async def _record_runtime_event(self, event: dict) -> None:
        event_type = event.get("type")
        if event_type not in {
            "tool_result", "tool_use", "skill_catalog", "steering_applied",
            "complete", "fatal_error", "interrupted", "delegation_status",
        }:
            return
        data = event.get("data") or {}
        if event_type in {"fatal_error", "interrupted"}:
            self.record("delivery", status="failed" if event_type == "fatal_error" else "cancelled",
                        error_type=data.get("error_type"))
            return
        if event_type == "skill_catalog":
            self.record("skill_catalog", fingerprints=list(data.get("fingerprints", ()))[:100])
            return
        if event_type == "steering_applied":
            self.record("steering_applied", count=data.get("count"))
            return
        if event_type == "complete":
            answer = data.get("answer")
            self.record("delivery", status=data.get("status", "completed"),
                        answer_sha256=await asyncio.to_thread(content_digest, answer) if answer else None)
            return
        if event_type == "delegation_status":
            runs = [{"run_id": row.get("run_id"), "status": row.get("status")} for row in (data.get("runs") or ())[:20]
                    if isinstance(row, dict)]
            self.record("delegation_status", phase=data.get("phase"), runs=runs)
            return
        tool_id = data.get("tool_use_id")
        tool = data.get("tool_name")
        if event_type == "tool_use":
            tool_input = data.get("input")
            self.record(
                "tool_use", tool_call_id=tool_id, tool=tool,
                input_sha256=await asyncio.to_thread(content_digest, tool_input) if tool_input is not None else None,
            )
            return
        result = data.get("result")
        result = result if isinstance(result, dict) else {}
        payload = result.get("data")
        payload = payload if isinstance(payload, dict) else {}
        success = result.get("success")
        if data.get("is_error") is True:
            success = False
        elif success is None and data.get("is_error") is False:
            success = True
        self.record("tool_result", tool_call_id=tool_id, tool=tool, success=success)
        if success is not True:
            return
        if tool == "tool_search" and isinstance(payload.get("tools"), list):
            schemas = [item["schema"] for item in payload["tools"][:10]
                       if isinstance(item, dict) and isinstance(item.get("schema"), dict)]
            self.record("tool_discovery", tool_call_id=tool_id, tools=await asyncio.to_thread(_schema_refs, schemas))
        if tool == "view_skill" and isinstance(payload.get("content"), str):
            digest = await asyncio.to_thread(content_digest, payload["content"])
            self.record("skill_read", tool_call_id=tool_id, name=str(payload.get("name") or "")[:160],
                        content_sha256=digest)
        tracking = result.get("resource_tracking")
        if isinstance(tracking, dict) and tracking.get("durable"):
            self.record("resources_published", tool_call_id=tool_id, resource_ids=(tracking.get("resource_ids") or [])[:30])
        if tool == "read_session_resource" and isinstance(result.get("resource_id"), str):
            self.record("resource_read", tool_call_id=tool_id, resource_id=result["resource_id"])


def current_context_step(session_id: str | None = None, run_id: str | None = None) -> ContextStep | None:
    step = _step.get()
    if step is None or step.closed or (session_id is not None and session_id != step.session_id):
        return None
    if run_id is not None and run_id != step.run_id:
        return None
    return step


class ContextTrajectoryStore:
    def __init__(self, directory: Path | None = None):
        self.directory = Path(directory) if directory is not None else get_data_registry() / "context_trajectory"

    def _session_path(self, session_id: str) -> Path:
        return self.directory / hashlib.sha256(session_id.encode("utf-8")).hexdigest()

    def write(self, record: dict) -> None:
        directory = self._session_path(record["session_id"])
        directory.mkdir(parents=True, exist_ok=True)
        step_id = record["step_id"]
        if not is_trajectory_record_id(step_id):
            raise ValueError("Invalid context step ID")
        target = directory / f"{step_id}.json"
        descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".pending-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(record, stream, ensure_ascii=False)
            os.replace(temporary, target)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def read(
        self, session_id: str, *, run_id: str | None = None, before: str | None = None,
        limit: int = 50, scan_limit: int | None = None,
    ) -> dict:
        candidates = sorted(self._session_path(session_id).glob("*.json"), reverse=True)
        records = []
        scanned, unreadable = 0, 0
        scan_truncated = False
        last_scanned = None
        for path in candidates:
            if before is not None and path.stem >= before:
                continue
            if scan_limit is not None and scanned >= scan_limit:
                scan_truncated = True
                break
            scanned += 1
            last_scanned = path.stem
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                logger.warning("context_trajectory_record_unreadable", step_id=path.stem)
                unreadable += 1
                continue
            if not isinstance(record, dict) or record.get("session_id") != session_id or record.get("step_id") != path.stem:
                unreadable += 1
                continue
            if run_id is not None and record.get("run_id") != run_id:
                continue
            records.append(record)
            if len(records) > limit:
                break
        selected = records[:limit]
        cursor = last_scanned if scan_truncated else selected[-1]["step_id"] if selected else None
        return {"records": selected[::-1], "has_more": scan_truncated or len(records) > limit,
                "oldest_step_id": cursor, "scan_truncated": scan_truncated, "unreadable_records": unreadable}


def _write_step(record: dict) -> None:
    try:
        ContextTrajectoryStore().write(record)
    except Exception as exc:
        logger.warning("context_trajectory_write_failed", error_type=type(exc).__name__)


@asynccontextmanager
async def capture_context_step(
    session_id: str, run_id: str, mode: str, iteration: int, *,
    phase: str = "iteration", cancellation_error: type[BaseException] = asyncio.CancelledError,
):
    started = time.monotonic()
    step = ContextStep(f"{time.time_ns():020d}-{uuid4().hex}", session_id, run_id, mode, iteration, phase,
                       datetime.now(timezone.utc).isoformat())
    token = _step.set(step)
    status = "completed"
    try:
        yield step
    except BaseException as exc:
        cancelled = isinstance(exc, (cancellation_error, asyncio.CancelledError, GeneratorExit))
        delivered = any(event["type"] == "delivery" and event["status"] == "completed" for event in step.events)
        if cancelled and delivered:
            status = "completed"
        else:
            status = "cancelled" if cancelled else "failed"
            step.record("step_ended", error_type=type(exc).__name__)
        raise
    finally:
        step.closed = True
        try:
            _step.reset(token)
        except ValueError:
            # Async generators may be closed by a task other than the original consumer.
            pass
        record = {"schema_version": 1, "session_id": session_id, "run_id": run_id, "step_id": step.step_id,
                  "mode": mode, "phase": phase, "iteration": iteration, "started_at": step.started_at,
                  "finished_at": datetime.now(timezone.utc).isoformat(),
                  "status": status, "duration_ms": round((time.monotonic() - started) * 1000, 2),
                  "events": list(step.events), "dropped_events": step.dropped_events}
        await asyncio.to_thread(_write_step, record)


def summarize_provider_request(payload: dict) -> dict:
    """Project the adapter's outgoing payload into fingerprints and protocol references."""
    messages = payload.get("messages") or []
    system = payload.get("system") or [msg for msg in messages if msg.get("role") == "system"]
    result_ids = []
    for message in messages:
        if message.get("role") == "tool" and message.get("tool_call_id"):
            result_ids.append(message["tool_call_id"])
        content = message.get("content")
        if isinstance(content, list):
            result_ids.extend(
                block["tool_use_id"] for block in content
                if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("tool_use_id")
            )
    return {
        "payload_sha256": content_digest(payload),
        "message_count": len(messages),
        "tools": _schema_refs(payload.get("tools") or []),
        "system_sha256": content_digest(system) if system else None,
        "tool_result_count": len(result_ids),
        "recent_tool_result_ids": result_ids[-64:],
        "max_output_tokens": next((payload[key] for key in ("max_tokens", "max_completion_tokens", "max_output_tokens")
                                   if key in payload), None),
    }
