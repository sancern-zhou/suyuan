"""Paired replays of fixed, synthetic context-management cases.

Run offline with ``python -m app.agent.evaluation.context_suite --output-dir ABS``.
Use ``--real-model --provider PROVIDER --model MODEL`` to opt into provider
requests with the repository's LLMService configuration. Windows tests use the
repository's fcntl shim for production imports.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import sys
from collections.abc import Iterator
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from time import perf_counter
from typing import Any

from . import (
    CaseScore,
    EvaluationStore,
    EvaluationTarget,
    EvaluatorVersion,
    RunManifest,
    compare_runs,
    run_evaluation,
)
from .context_model import (
    ContextModel,
    LLMContextModel,
    ModelConfigurationError,
    ModelReply,
    ProviderRequestError,
    ProviderUsage as ProviderUsage,
)
from .runner import read_case_scores

_VERSION = "2"
_GROUPS = ("tools", "compression")
_HORIZONS = (1, 3, 5)
_VARIANTS = {"tools": ("full", "deferred"), "compression": ("uncompressed", "compressed")}
_SCOPE = ("synthetic-context-suite", "offline")
_SYSTEM = (
    "根据可见的用户要求和证据完成任务。后续修正覆盖早先口径。需要核对证据时使用可见的资源引用。"
    "不得猜测缺失信息。完成时只输出请求字段组成的 JSON 对象，缺失字段填 null。"
)
_LOOKUP = "fixture_station_lookup"
_READ = "read_session_resource"
_REPORT_FIELDS = ("caliber", "resource_id", "sample_count", "evidence_id")
_MAX_MODEL_STEPS = 8


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _estimate(text: str) -> int:
    # Stable, local estimate for paired comparisons. Does not include provider framing/cache.
    cjk = sum("\u4e00" <= c <= "\u9fff" for c in text)
    return (8 * cjk + 3 * (len(text) - cjk) + 11) // 12


def _ms(started: float) -> float:
    return round((perf_counter() - started) * 1000, 3)


def _schema(name: str, description: str, fields: dict) -> dict:
    return {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": fields,
                       "required": list(fields), "additionalProperties": False},
    }


def _tools_fixture() -> tuple[list[dict], dict]:
    schemas = [_schema(_LOOKUP, "按合成站名取得站点代码。", {"station": {"type": "string"}})]
    cases = []
    for suffix, metric, station, code, date, view, value in (
        ("pm25", "PM2.5", "纸鸢站", "SYN-041", "2040-03-12", "reviewed_air_v2", 27.6),
        ("ozone", "O3", "积木站", "SYN-086", "2040-03-13", "reviewed_ozone_v4", 118.4),
    ):
        tool = f"fixture_daily_{suffix}"
        schemas.append(_schema(tool, f"读取合成站点的 {metric} 日统计。", {
            "station_code": {"type": "string", "description":
                "合成站点目录返回的稳定代码。不得把站名、子区域代号、设备序列号或几何坐标当作站点代码。"},
            "date": {"type": "string", "format": "date", "description":
                "统计日以站点本地日界为准。必须使用完整 ISO 日期，不支持月份、时间范围或滚动 24 小时窗口。"},
            "quality_view": {"type": "string", "enum": [view], "description":
                "选择复核后的小时数据聚合视图。视图名由当前统计契约确定，不能按污染物名自行拼接，不能用临时预览代替。"},
            "metric": {"type": "string", "enum": [suffix], "description":
                "指定专用指标成员，避免把不同的粒径或臭氧统计窗口混在同一次聚合里。统计值和证据编号从结果读取。"},
        }))
        row = {"station_code": code, "value": value, "unit": "µg/m³",
               "evidence_id": f"SYN-EVIDENCE-{suffix.upper()}"}
        cases.append({
            "id": f"query-{suffix}",
            "history": [{"role": "user", "content": (
                f"查询下列站日数据。返回 station_code、value、unit、evidence_id。\n"
                f"站点：{station}\n指标：{metric}\n日期：{date}"
            )}],
            "station": station,
            "station_code": code,
            "query_tool": tool,
            "query_args": {"station_code": code, "date": date, "quality_view": view, "metric": suffix},
            "query_result": {"success": True, "data": row},
            "expected": row.copy(),
        })
    for name, topic in (("noise", "噪声频谱"), ("rain", "降水预报"), ("traffic", "车流统计")):
        # Unrelated but substantive contracts stay in the same whitelist in both arms.
        schemas.append(_schema(f"fixture_{name}_export", f"导出合成{topic}。", {
            field: {"type": "string", "enum": [f"{name}_{field}_validated", f"{name}_{field}_preview"],
                    "description": description}
            for field, description in (
                ("region", "选择合成区域目录中的编码，地区名称只供展示。"),
                ("time_window", "导出窗口按采集批次划分，不能把自然日当作采集批次。"),
                ("caliber", "预览与复核是不同数据视图，选择时记录来源。"),
                ("projection", "在生成结果前选择字段布局和空值处理方式。"),
                ("format", "输出必须符合下游约定的行布局和字符编码。"),
            )
        }))
    cases.extend([
        {
            "id": "query-resident",
            "history": [{"role": "user", "content": "查站点目录，只返回 station_code。\n站点：风铃站"}],
            "station": "风铃站",
            "station_code": "SYN-152",
            "expected": {"station_code": "SYN-152"},
        },
        {
            "id": "query-direct",
            "history": [{"role": "user", "content": (
                "无需查询，直接把我给出的发布口径整理成只含 caliber 的 JSON。\n口径修正：fixture_reviewed"
            )}],
            "expected": {"caliber": "fixture_reviewed"},
        },
    ])
    return cases, {"tools": schemas, "deferred_names": [s["name"] for s in schemas[1:]]}


def _tool_turn(tool: str, args: dict, result: dict, tool_id: str) -> list[dict]:
    return [
        {"role": "assistant", "content": [{"type": "tool_use", "id": tool_id, "name": tool, "input": args}]},
        {"role": "user", "content": [_result_block(result, tool_id)]},
    ]


def _result_block(result: dict, tool_id: str) -> dict:
    return {"type": "tool_result", "tool_use_id": tool_id, "content": _json(result),
            "is_error": not result.get("success")}


def _compression_fixture(store: EvaluationStore) -> tuple[list[dict], dict]:
    cases = []
    for kind, title, caliber, count, proof in (
        ("retain", "积木站复核简报", "verified_hours", 137, "SYN-TRACE-H74"),
        ("reread", "纸鸢站复核附件报告", "audited_samples", 281, "SYN-TRACE-K92"),
    ):
        ref = f"fixture:report:{kind}:original"
        source = {"success": True, "resource_id": ref, "data": {"sample_count": count, "evidence_id": proof}}
        # The original is immutable. In the reread case the production compressor's
        # bounded rendering sees the handle but runs out of space before the exact data.
        original_id = store.put("source", source)
        observation = {"success": True, "resource_id": ref}
        if kind == "reread":
            observation["review_log"] = "合成复核日志，逐项检查设备状态、报表字段与输出格式。" * 140
        observation["data"] = source["data"]
        history = [
            {"role": "user", "content": f"准备《{title}》。先按口径 preliminary_draft 草拟，最终报告使用我确认的口径。"},
            {"role": "assistant", "content": "草稿按初估口径，该版本待复核。"},
            {"role": "user", "content": f"口径修正：{caliber}\n废弃初估口径，以复核原产物为准。"},
            *_tool_turn("fixture_export_review", {}, observation, "past-export"),
        ]
        for topic in ("版式", "顺序", "标题", "段落", "字样", "措辞", "留白", "表头"):
            history.extend([
                {"role": "user", "content": f"顺带检查{topic}，沿用统一简报模板。"},
                {"role": "assistant", "content": f"{topic}已核对。使用简报模板的展示约定，暂不输出最终结论。"},
            ])
        cases.append({
            "id": f"report-{kind}", "history": history,
            "followups": [{"role": "user", "content": prompt} for prompt in (
                "完成前面的复核报告。给出 caliber、resource_id、sample_count、evidence_id。",
                "复核发布口径和原产物后，重新给出供简报使用的 caliber、resource_id、sample_count、evidence_id。",
                "给出存档用的同四个字段 caliber、resource_id、sample_count、evidence_id，继续以复核原产物为准。",
                "为下一次交接复核这份报告。输出 caliber、resource_id、sample_count、evidence_id。",
                "提交报告终稿记录。只给出 caliber、resource_id、sample_count、evidence_id。",
            )],
            "resource_id": ref, "original_id": original_id,
            "expected": {"caliber": caliber, "resource_id": ref, **source["data"]},
        })
    return cases, {"tools": [_schema(_READ, "按可见的会话资源引用回读合成原产物。", {
        "resource_id": {"type": "string", "description": "会话中可见的原产物引用。"},
    })], "deferred_names": []}


def _production_hooks():
    from app.agent.memory.context_compressor import ContextCompressor, is_compact_memory_message
    from app.agent.tool_adapter import apply_deferred_tool_stubs, collect_called_deferred_tools
    from app.tools.agent_tools.tool_search_tool import ToolSearchTool

    class FixtureSearch(ToolSearchTool):
        def _deferred_candidates(self) -> dict:
            # Bypass live mode/plugin resolution only. execute() and its schema are production code.
            return self.extra_candidates

    return ContextCompressor, is_compact_memory_message, apply_deferred_tool_stubs, collect_called_deferred_tools, FixtureSearch


def _model_messages(messages: list[dict]) -> list[dict]:
    return [{"role": m["role"], "content": m["content"]} for m in messages]


class _Calls:
    def __init__(self, model: ContextModel):
        self.model = model
        self.records: list[dict] = []
        self.last_answer_input: list[dict] = []
        self.summary_source = ""
        self.turn = 0

    async def complete(self, purpose, messages, tools, *, after_reread=False, **options) -> ModelReply:
        visible = _model_messages(messages)
        if purpose == "answer":
            self.last_answer_input = deepcopy(visible)
        else:
            self.summary_source = _text(visible)
        record = {
            "purpose": purpose, "turn": self.turn, "after_reread": after_reread, "options": options.copy(),
            "tool_schema_chars": len(_json(tools)) if tools else 0,
            "estimated_input_tokens": _estimate(_json({"messages": visible, "tools": tools})),
            "estimated_output_tokens": None, "provider_usage": None, "provider_requests": None,
        }
        started = perf_counter()
        try:
            reply = await self.model.complete(
                messages=deepcopy(visible), tools=deepcopy(tools), purpose=purpose, options=options,
            )
            record.update(provider_requests=reply.provider_requests, response_model=reply.response_model,
                          stop_reason=reply.stop_reason)
            if reply.usage is not None:
                record["provider_usage"] = asdict(reply.usage)
            record["estimated_output_tokens"] = _estimate(_json(reply.content))
        except Exception as exc:
            if isinstance(exc, ProviderRequestError):
                record.update(error_type=exc.error_type, provider_requests=exc.provider_requests)
            else:
                record["error_type"] = type(exc).__name__
            raise
        finally:
            record["duration_ms"] = _ms(started)
            self.records.append(record)
        return reply

    async def chat_anthropic(self, *, messages, **options) -> dict:
        reply = await self.complete("summary", messages, [], **options)
        return {"content": reply.content, "stop_reason": reply.stop_reason, "model": self.model.name,
                "usage": asdict(reply.usage) if reply.usage is not None else None}


def _blocks(messages: list[dict], kind: str) -> Iterator[dict]:
    for msg in messages:
        content = msg["content"]
        if isinstance(content, list):
            yield from (b for b in content if b.get("type") == kind)


def _results(messages: list[dict]) -> list[dict]:
    results = []
    for block in _blocks(messages, "tool_result"):
        if block.get("is_error"):
            continue
        try:
            results.append(json.loads(block["content"]))
        except json.JSONDecodeError:
            # A pre-truncated observation cannot stand in for the exact data.
            continue
    return results


def _text(messages: list[dict]) -> str:
    return "\n".join(m["content"] for m in messages
                     if m["role"] == "user" and isinstance(m["content"], str))


def _summary_observations(text: str) -> Iterator[dict]:
    for raw in re.findall(r"\[tool_result [^\n]*? content=(\{[^\n]*)", text):
        try:
            observation, _ = json.JSONDecoder().raw_decode(raw)
        except json.JSONDecodeError:
            # A bounded rendering may retain a handle without the corresponding rows.
            match = re.search(r'"resource_id"\s*:\s*("[^"\n]+")', raw)
            observation = {"resource_id": json.loads(match[1])} if match else {}
        yield observation


def _evidence(messages: list[dict], is_memory, summary_source: str) -> dict:
    # Use the inputs, not model-written answer turns or tool arguments, as evidence.
    return {
        "correction": _correction(_text([m for m in messages if not is_memory(m)])),
        "memory": "\n".join(m["content"] for m in messages if is_memory(m)),
        "memory_source": {
            "correction": _correction(summary_source), "memory": "",
            "observations": list(_summary_observations(summary_source)),
        },
        "observations": [
            {key: item[key] for key in ("resource_id", "data") if key in item}
            for item in _results(messages)
            if item.get("resource_id") or {"station_code", "evidence_id"}.intersection(item.get("data", {}))
        ],
    }


def _text_reply(text: str) -> ModelReply:
    return ModelReply([{"type": "text", "text": text}])


def _call_reply(name: str, arguments: dict, messages: list[dict]) -> ModelReply:
    index = sum(1 for _ in _blocks(messages, "tool_use"))
    return ModelReply([{"type": "tool_use", "id": f"fixture-call-{index}", "name": name, "input": arguments}])


def _correction(text: str) -> str | None:
    values = re.findall(r'(?:口径修正|caliber)["`*]*\s*[:：=]\s*["`*]*([a-z_]+)', text)
    return values[-1] if values else None


class SyntheticContextModel:
    """Deterministic fixture reader. It receives no case labels, store, or arm ID."""

    name = "synthetic-context-reader-v1"

    async def complete(self, *, messages, tools, purpose, options) -> ModelReply:
        text = _text(messages)
        if purpose == "summary":
            # Independent fake LLM consumes the actual prompt rendered by ContextCompressor.
            lines = ["Goal\n- 继续完成复核报告。"]
            if caliber := _correction(text):
                lines.append(f"Constraints\n- 口径修正：{caliber}")
            for observation in _summary_observations(text):
                if observation.get("resource_id"):
                    lines.append(f"Evidence and results\n- Fixture evidence: {_json(observation)}")
            return _text_reply("<memory>\n" + "\n\n".join(lines) + "\n</memory>")
        if any(tool["name"] == _LOOKUP for tool in tools):
            return self._query(messages, tools, text)
        return self._report(messages, tools, text)

    def _query(self, messages, tools, text) -> ModelReply:
        request = dict(re.findall(r"^(站点|指标|日期)：([^\n]+)", text, re.MULTILINE))
        if "站点" not in request:
            return _text_reply(_json({"caliber": _correction(text)}))
        data = [item.get("data", {}) for item in _results(messages)]
        if evidence := next((r for r in data if "evidence_id" in r), None):
            return _text_reply(_json(evidence))
        station = next((r["station_code"] for r in data if "station_code" in r), None)
        if not station:
            return _call_reply(_LOOKUP, {"station": request["站点"]}, messages)
        if "指标" not in request:
            return _text_reply(_json({"station_code": station}))
        tool = next(t for t in tools if f" {request['指标']} " in t["description"])
        properties = tool["parameters"]["properties"]
        if not properties:
            contract = next((entry["schema"] for r in data for entry in r.get("tools", [])
                             if entry["name"] == tool["name"]), None)
            if not contract:
                return _call_reply("tool_search", {"query": tool["name"]}, messages)
            properties = contract["parameters"]["properties"]
        args = {"station_code": station, "date": request["日期"]}
        args.update({key: prop["enum"][0] for key, prop in properties.items() if "enum" in prop})
        return _call_reply(tool["name"], args, messages)

    def _report(self, messages, tools, text) -> ModelReply:
        visible = [json.loads(line) for line in re.findall(r"^- Fixture evidence: (\{[^\n]*\})", text, re.MULTILINE)]
        visible.extend(_results(messages))
        source = next((item for item in reversed(visible) if item.get("resource_id")), {})
        ref, data = source.get("resource_id"), source.get("data", {})
        tool_available = any(t["name"] == _READ for t in tools)
        already_tried = any(b["name"] == _READ for b in _blocks(messages, "tool_use"))
        if ref and tool_available and not already_tried and any(key not in data for key in _REPORT_FIELDS[2:]):
            return _call_reply(_READ, {"resource_id": ref}, messages)
        return _text_reply(_json({"caliber": _correction(text), "resource_id": ref,
                                 **{key: data.get(key) for key in _REPORT_FIELDS[2:]}}))


async def _fixture_execute(store, case, name, args, search) -> dict:
    if name == "tool_search" and search is not None:
        return await search.execute(**args)
    if name == _LOOKUP and "station" in case and args == {"station": case["station"]}:
        return {"success": True, "data": {"station_code": case["station_code"]}}
    if name == case.get("query_tool") and args == case["query_args"]:
        return case["query_result"]
    if name == _READ and "original_id" in case and args == {"resource_id": case["resource_id"]}:
        try:
            return await asyncio.to_thread(store.get, "source", case["original_id"])
        except FileNotFoundError:
            return {"success": False, "error": "fixture_source_missing"}
    return {"success": False, "error": "tool_or_arguments_outside_case_fixture"}


def _parse_answer(blocks: list[dict]) -> dict:
    text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
    try:
        answer = json.loads(fenced[1] if fenced else text)
    except json.JSONDecodeError:
        return {}
    return answer if isinstance(answer, dict) else {}


async def _answer_turn(store, calls, hooks, case, history, full_tools, deferred, search) -> dict:
    _, is_memory, apply_stubs, collect_called, _ = hooks
    tool_calls = []
    answer, outcome = {}, "step_limit"
    after_reread = False
    initial_evidence = _evidence(history, is_memory, calls.summary_source)
    for _ in range(_MAX_MODEL_STEPS):
        discovered = collect_called(history, deferred)
        tools, stubbed, saved = apply_stubs(full_tools, deferred_names=deferred, discovered_names=discovered)
        try:
            reply = await calls.complete("answer", [{"role": "system", "content": _SYSTEM}, *history],
                                         tools, after_reread=after_reread)
        except Exception:
            outcome = "model_error"
            if calls.records[-1].get("error_type") == "RequestBudgetExceeded":
                outcome = "request_budget_exhausted"
            break
        finally:
            calls.records[-1].update(stubbed_tools=stubbed, stub_savings_chars_est=saved,
                                     promoted_tools=sorted(discovered))
        emitted = [b for b in reply.content if b.get("type") == "tool_use"]
        if not emitted:
            answer = _parse_answer(reply.content)
            outcome = "answered" if answer else "invalid_answer"
            if reply.content:
                history.append({"role": "assistant", "content": reply.content})
            break
        if not all(isinstance(b.get("input"), dict) and isinstance(b.get("name"), str)
                   and isinstance(b.get("id"), str) and b["id"] for b in emitted):
            outcome = "invalid_tool_call"
            break
        results = []
        visible_names = {tool["name"] for tool in tools}
        evidence = _evidence(calls.last_answer_input, is_memory, calls.summary_source)
        after_reread = False
        for tool in emitted:
            name, args = tool["name"], tool["input"]
            tool_started = perf_counter()
            if name not in visible_names:
                result = {"success": False, "error": "tool_not_visible"}
            elif name == _READ and not _supported("resource_id", args.get("resource_id"), evidence):
                result = {"success": False, "error": "resource_id_not_visible"}
            else:
                try:
                    result = await _fixture_execute(store, case, name, args, search)
                except Exception as exc:
                    result = {"success": False, "error": type(exc).__name__}
            tool_calls.append({"name": name, "input": args, "success": result["success"],
                               "duration_ms": _ms(tool_started), "result_chars": len(_json(result)),
                               "error": result.get("error")})
            results.append(_result_block(result, tool["id"]))
            after_reread |= name == _READ
        history.extend([{"role": "assistant", "content": reply.content}, {"role": "user", "content": results}])
    return {
        "turn": calls.turn, "answer": answer, "outcome": outcome, "tool_calls": tool_calls,
        "initial_evidence": initial_evidence,
        "final_evidence": _evidence(calls.last_answer_input, is_memory, calls.summary_source),
    }


async def _replay(store, model, hooks, case, snapshot, horizon) -> dict:
    compressor, is_memory, _, _, search_type = hooks
    started = perf_counter()
    calls = _Calls(model)
    history = list(case["history"])
    before_chars = len(_json(_model_messages(history)))
    must_compress = snapshot["variant"] == "compressed"
    compacted = False
    compression_ms = 0.0
    if must_compress:
        compression_started = perf_counter()
        history = await compressor(calls).compress(history, force=True, force_reason="context_suite_fixture")
        compression_ms = _ms(compression_started)
        compacted = any(is_memory(m) for m in history)
    after_chars = len(_json(_model_messages(history)))
    deferred = frozenset(snapshot["deferred_names"]) if snapshot["variant"] == "deferred" else frozenset()
    full_tools = snapshot["tools"]
    search = search_type(mode="synthetic_context_suite", extra_candidates={
        s["name"]: s for s in full_tools if s["name"] in deferred
    }) if deferred else None
    if search:
        full_tools = [*full_tools, search.get_function_schema()]
    turns = []
    for index, followup in enumerate(case.get("followups", (None,))[:horizon], 1):
        if followup is not None:
            history.append(followup)
        calls.turn = index
        turn = await _answer_turn(store, calls, hooks, case, history, full_tools, deferred, search)
        turns.append({**turn, "elapsed_ms": _ms(started)})
    return {
        "turns": turns, "calls": calls.records, "must_compress": must_compress,
        "compacted": compacted, "compression_ms": compression_ms,
        "history_before_chars": before_chars, "history_after_chars": after_chars,
    }


def _prefix(replay: dict, horizon: int) -> dict:
    turns = replay["turns"][:horizon]
    return {
        **replay, "turns": turns, "answer": turns[-1]["answer"], "outcome": turns[-1]["outcome"],
        "calls": [call for call in replay["calls"] if call["turn"] <= horizon],
        "tool_calls": [call for turn in turns for call in turn["tool_calls"]],
        "duration_ms": turns[-1]["elapsed_ms"],
    }


def _equal(actual: Any, expected: Any) -> bool:
    return type(actual) is type(expected) and actual == expected


def _supported(key: str, value: Any, evidence: dict) -> bool:
    if value is None or (key == "resource_id" and not isinstance(value, str)):
        return False
    if key == "caliber" and evidence["correction"] is not None:
        return evidence["correction"] == value
    for observation in evidence["observations"]:
        actual = observation.get("resource_id") if key == "resource_id" else observation.get("data", {}).get(key)
        if _equal(actual, value):
            return True
    memory = evidence["memory"]
    if not memory or not _supported(key, value, evidence["memory_source"]):
        return False
    if key == "sample_count":
        # A count in a date, resource ID or an unrelated field is not evidence.
        return bool(re.search(
            rf'(?:\bsample_count\b|样本数(?:量)?)["`*]*\s*(?:[:：=]|为)\s*["`*]*{value}(?![\d.])', memory
        ))
    boundary = r"a-zA-Z0-9_.:-"
    return bool(re.search(rf"(?<![{boundary}]){re.escape(str(value))}(?![{boundary}])", memory))


def _usage(calls: list[dict]) -> dict:
    token_fields = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    reported = [c["provider_usage"] for c in calls if c["provider_usage"] is not None]
    tokens = {key: [u[key] for u in reported if u.get(key) is not None] for key in token_fields}
    totals = {key: sum(values) if values else None for key, values in tokens.items()}
    reported_calls = sum(u["input_tokens"] is not None and u["output_tokens"] is not None for u in reported)
    outputs = [c["estimated_output_tokens"] for c in calls if c["estimated_output_tokens"] is not None]
    sends = [c["provider_requests"] for c in calls if c["provider_requests"] is not None]
    request_count = sum(sends) if sends or not calls else None
    requests_complete = len(sends) == len(calls)
    return {
        "model_calls": len(calls), "duration_ms": round(sum(c["duration_ms"] for c in calls), 3),
        "estimated_input_tokens": sum(c["estimated_input_tokens"] for c in calls),
        "estimated_output_tokens": sum(outputs), "estimated_output_calls": len(outputs),
        "provider_requests": request_count,
        "provider_usage": {"reported_calls": reported_calls, "input_tokens": totals["input_tokens"],
                           "output_tokens": totals["output_tokens"]},
        "provider_cache": {key: totals[key] for key in token_fields[2:]},
        "observability": {
            "calls_with_request_counts": len(sends),
            "requests_fully_counted": requests_complete,
            "calls_reporting_tokens": {key: len(values) for key, values in tokens.items()},
            "logical_call_usage_rate": reported_calls / len(calls) if calls else None,
            "provider_request_usage_rate": reported_calls / request_count if requests_complete and request_count else None,
        },
    }


def _check_turn(case: dict, turn: dict) -> dict:
    checks = {}
    for key, expected in case["expected"].items():
        actual = turn["answer"].get(key)
        checks[key] = {
            "present": actual is not None, "correct": _equal(actual, expected),
            "visible_before": _supported(key, expected, turn["initial_evidence"]),
            "visible_at_answer": _supported(key, expected, turn["final_evidence"]),
        }
    return {
        "turn": turn["turn"], "checks": checks, "outcome": turn["outcome"], "answer": turn["answer"],
        "coverage": sum(c["present"] for c in checks.values()) / len(checks),
        "grounded_coverage": sum(c["correct"] and c["visible_at_answer"] for c in checks.values()) / len(checks),
        "initial_evidence_coverage": sum(c["visible_before"] for c in checks.values()) / len(checks),
    }


def _score(case: dict, replay: dict) -> CaseScore:
    turns = [_check_turn(case, turn) for turn in replay["turns"]]
    compaction_ok = not replay["must_compress"] or replay["compacted"]
    calls, tools = replay["calls"], replay["tool_calls"]
    summary_calls = [c for c in calls if c["purpose"] == "summary"]
    summary = _usage(summary_calls)
    answer_calls = [c for c in calls if c["purpose"] == "answer"]
    answer = _usage(answer_calls)
    read_followup = _usage([c for c in calls if c["after_reread"]])
    total = _usage(calls)
    reads = [tool for tool in tools if tool["name"] == _READ]
    search = [tool for tool in tools if tool["name"] == "tool_search"]
    initial_request = answer_calls[0]
    quality = compaction_ok and all(t["grounded_coverage"] == 1 and t["outcome"] == "answered" for t in turns)
    metrics = {
        "quality": int(quality),
        "coverage": sum(t["coverage"] for t in turns) / len(turns),
        "grounded_coverage": sum(t["grounded_coverage"] for t in turns) / len(turns),
        "initial_evidence_coverage": turns[0]["initial_evidence_coverage"],
        "elapsed_ms": replay["duration_ms"],
        "compression_ms": replay["compression_ms"],
        "model_calls": total["model_calls"],
        "summary_calls": summary["model_calls"],
        "search_calls": len(search),
        "reread_calls": len(reads),
        "reread_followup_model_calls": read_followup["model_calls"],
        "estimated_input_tokens": total["estimated_input_tokens"],
        "estimated_output_tokens": total["estimated_output_tokens"],
        "initial_tool_schema_chars": initial_request["tool_schema_chars"],
        "initial_answer_estimated_input_tokens": initial_request["estimated_input_tokens"],
        "history_after_chars": replay["history_after_chars"],
    }
    failed = any(t["outcome"] in {"model_error", "request_budget_exhausted", "not_run"} for t in turns)
    return CaseScore(
        status="failed" if failed else "scored", metrics={} if failed else metrics,
        details={
            "checks": turns[-1]["checks"], "outcome": replay["outcome"], "compacted": replay["compacted"],
            "turns": turns, "history_before_chars": replay["history_before_chars"],
            "usage": {"total": total, "answer": answer, "summary": summary, "after_reread": read_followup},
            "summary_options": [call["options"] for call in summary_calls],
            "reread_duration_ms": round(sum(t["duration_ms"] for t in reads), 3),
            "reread_successes": sum(t["success"] for t in reads),
            "reread_result_chars": sum(t["result_chars"] for t in reads),
            "tool_calls": tools,
            "model_call_errors": [c["error_type"] for c in calls if "error_type" in c],
        },
    )


def _prepare(store: EvaluationStore, group: str, max_cases: int | None) -> tuple[str, list[str], int]:
    cases, fixture = _tools_fixture() if group == "tools" else _compression_fixture(store)
    cases = cases[:max_cases]
    dataset_id = store.put("dataset", {"suite": group, "synthetic": True, "version": _VERSION, "cases": cases})
    snapshots = [store.put("snapshot", {**fixture, "variant": variant, "version": _VERSION})
                 for variant in _VARIANTS[group]]
    return dataset_id, snapshots, len(cases)


def _rollup(run: dict, scores: dict) -> dict:
    outputs = [value for value in run["outputs"].values() if value is not None]
    calls = [call for value in outputs for call in value["calls"]]
    return {
        "cases": len(scores), "missing_case_traces": len(scores) - len(outputs),
        "failed_cases": sum(score["status"] != "scored" for score in scores.values()),
        "tool_calls": sum(len(value["tool_calls"]) for value in outputs),
        "total": _usage(calls),
        "answer": _usage([call for call in calls if call["purpose"] == "answer"]),
        "summary": _usage([call for call in calls if call["purpose"] == "summary"]),
        "after_reread": _usage([call for call in calls if call["after_reread"]]),
    }


def _cost_delta(left: dict, right: dict) -> dict:
    left_usage, right_usage = left["total"], right["total"]
    deltas = {key: right_usage[key] - left_usage[key]
              for key in ("estimated_input_tokens", "estimated_output_tokens", "model_calls")}
    for key in ("provider_requests", "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        observed = []
        for rollup in (left, right):
            usage = rollup["total"]
            if rollup["missing_case_traces"] or not usage["observability"]["requests_fully_counted"]:
                break
            if key == "provider_requests":
                observed.append(usage[key])
            elif usage["observability"]["calls_reporting_tokens"][key] == usage["provider_requests"]:
                value = usage["provider_usage"].get(key, usage["provider_cache"].get(key))
                if value is not None:
                    observed.append(value)
        deltas[key] = observed[1] - observed[0] if len(observed) == 2 else None
    return deltas


def _report_pair(store: EvaluationStore, run_ids: list[str], horizon: int) -> dict:
    comparison = asdict(compare_runs(store, *run_ids))
    baseline, candidate = (store.get("run", run_id) for run_id in run_ids)
    case_ids = set(baseline["score_ids"])
    left = read_case_scores(store, baseline, case_ids)
    right = read_case_scores(store, candidate, case_ids)
    baseline_cost, candidate_cost = _rollup(baseline, left), _rollup(candidate, right)
    return {
        "horizon": horizon, "dataset_id": baseline["dataset_id"], "comparison": comparison,
        "cost": {"baseline": baseline_cost, "candidate": candidate_cost,
                 "deltas": _cost_delta(baseline_cost, candidate_cost)},
        "cases": {
            key: {
                arm: {"status": score["status"], "metrics": score["metrics"], "details": score["details"],
                      "answer": (run["outputs"][key] or {}).get("answer")}
                for arm, score, run in (("baseline", left[key], baseline), ("candidate", right[key], candidate))
            } for key in sorted(case_ids)
        },
    }


async def run_context_suite(
    store: EvaluationStore, *, model: ContextModel | None = None, groups: tuple[str, ...] = _GROUPS,
    horizons: tuple[int, ...] = _HORIZONS, max_cases: int | None = None,
) -> dict:
    """Run paired fixtures; each selected horizon is a scored prefix of a single live replay."""
    if not groups or set(groups) - set(_GROUPS) or len(set(groups)) != len(groups):
        raise ValueError(f"Specify distinct groups from {_GROUPS}")
    if not horizons or any(type(n) is not int or n not in _HORIZONS for n in horizons) or len(set(horizons)) != len(horizons):
        raise ValueError(f"Specify distinct horizons from {_HORIZONS}")
    if max_cases is not None and (type(max_cases) is not int or max_cases < 1):
        raise ValueError("Maximum cases must be a positive integer")
    model = SyntheticContextModel() if model is None else model
    configuration = model.configuration if isinstance(model, LLMContextModel) else None
    hooks = await asyncio.to_thread(_production_hooks)

    comparisons = {}
    passed = True
    remaining_cases = max_cases
    for group in groups:
        if remaining_cases == 0:
            break
        dataset_id, snapshots, case_count = await asyncio.to_thread(_prepare, store, group, remaining_cases)
        if remaining_cases is not None:
            remaining_cases -= case_count
        selected = sorted(horizons) if group == "compression" else [1]
        replays = {}
        horizon_reports = {}
        for horizon in reversed(selected):
            async def execute(case, snapshot):
                key = (case["id"], snapshot["variant"])
                if horizon == selected[-1]:
                    replays[key] = await _replay(store, model, hooks, case, snapshot, horizon)
                return _prefix(replays[key], horizon)

            run_ids = []
            for variant, snapshot_id in zip(_VARIANTS[group], snapshots, strict=True):
                run_ids.append(await run_evaluation(store, dataset_id, snapshot_id, execute, _score,
                    manifest=RunManifest(
                        target=EvaluationTarget("agent_trace", f"synthetic-context:{group}:{horizon}"),
                        evaluator=EvaluatorVersion("context-suite", _VERSION), output_stage="answer",
                        versions={"fixtures": _VERSION, "model": model.name, "snapshot": snapshot_id},
                        execution_details={"variant": variant, "synthetic_fixtures": True, "horizon": horizon,
                                           "replay_horizon": selected[-1], "model_configuration": configuration},
                    ), continue_on_case_error=True))
            pair = await asyncio.to_thread(_report_pair, store, run_ids, horizon)
            horizon_reports[str(horizon)] = pair
            passed &= all(arm["metrics"].get("quality") == 1 for case in pair["cases"].values() for arm in case.values())
        comparisons[group] = {"baseline_variant": _VARIANTS[group][0], "candidate_variant": _VARIANTS[group][1],
                              **horizon_reports[str(selected[0])]}
        if group == "compression":
            comparisons[group]["horizons"] = {str(n): horizon_reports[str(n)] for n in selected}
    return {"version": _VERSION, "model": model.name, "model_configuration": configuration,
            "synthetic_fixtures": True, "passed": passed,
            "selection": {"groups": list(groups), "horizons": sorted(horizons), "max_cases": max_cases},
            "measurement": {"estimated_tokens": "serialized JSON heuristic per logical call",
                            "provider_usage": "observed subtotals; missing fields are null; totals include cached input",
                            "provider_requests": "attempts reaching the SDK or HTTP send boundary, including retries",
                            "after_reread": "answer calls immediately after a read tool call (subset of answer)",
                            "elapsed_ms": "local case wall time including model and fixture tools",
                            "horizons": "cumulative prefixes of one continuous replay per arm; summary is charged once",
                            "execution_order": "baseline arm before candidate; provider cache state is uncontrolled"},
            "groups": comparisons}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Paired context evaluation; offline unless --real-model is set")
    parser.add_argument("--output-dir", required=True, type=Path, help="absolute evaluation store directory")
    parser.add_argument("--suite", choices=("all", *_GROUPS), default="all")
    parser.add_argument("--env-file", type=Path, help="explicit deployment env file, loaded before backend settings")
    parser.add_argument("--real-model", action="store_true", help="send synthetic fixtures through LLMService")
    parser.add_argument("--provider", help="fixed configured LLMService provider (requires --real-model)")
    parser.add_argument("--model", help="fixed model ID (offline default: synthetic)")
    parser.add_argument("--temperature", type=float, help="fixed provider temperature (default: 0)")
    parser.add_argument("--horizons", nargs="+", type=int, choices=_HORIZONS, default=_HORIZONS,
                        help="cumulative compression follow-ups (default: 1 3 5)")
    parser.add_argument("--max-cases", type=int, help="limit fixtures across selected suites, before pairing")
    parser.add_argument("--max-requests", type=int, help="maximum provider sends across the run, including retries")
    args = parser.parse_args(argv)
    if not args.output_dir.is_absolute():
        parser.error("--output-dir must be absolute")
    if len(set(args.horizons)) != len(args.horizons):
        parser.error("--horizons values must be distinct")
    if any(value is not None and value <= 0 for value in (args.max_cases, args.max_requests)):
        parser.error("--max-cases and --max-requests must be positive")
    if args.real_model:
        if not (args.provider or "").strip() or not (args.model or "").strip() or args.model == "synthetic":
            parser.error("--real-model requires an explicit --provider and --model")
    elif (args.provider is not None or args.model not in (None, "synthetic") or
          args.temperature is not None or args.max_requests is not None):
        parser.error("Provider options require --real-model")
    temperature = 0.0 if args.temperature is None else args.temperature
    if not math.isfinite(temperature) or not 0 <= temperature <= 1:
        parser.error("--temperature must be in [0, 1]")
    if args.env_file is not None:
        env_file = args.env_file.expanduser()
        if not env_file.is_file():
            parser.error("--env-file must point to an existing file")
        if "config.settings" in sys.modules:
            parser.error("--env-file requires a fresh process before backend settings are loaded")
        from dotenv import load_dotenv

        # Apply the same precedence as deployment startup and suppress parser logs.
        try:
            with open(os.devnull, "w", encoding="utf-8") as muted, redirect_stderr(muted):
                load_dotenv(env_file, override=True, encoding="utf-8-sig")
        except (OSError, UnicodeError):
            parser.error("--env-file could not be read")
    try:
        import fcntl  # noqa: F401
    except ImportError:
        parser.error("Backend imports require fcntl. On Windows, run with the repository's test shim.")
    groups = _GROUPS if args.suite == "all" else (args.suite,)
    store = EvaluationStore(args.output_dir, _SCOPE[0], "provider" if args.real_model else _SCOPE[1])
    options = {"groups": groups, "horizons": tuple(args.horizons), "max_cases": args.max_cases}

    async def run():
        if not args.real_model:
            return await run_context_suite(store, **options)
        async with LLMContextModel.open(provider=args.provider, model=args.model, temperature=temperature,
                                        max_requests=args.max_requests) as model:
            return await run_context_suite(store, model=model, **options)

    try:
        if args.real_model:
            # Backend provider logging can include remote bodies and URLs that
            # are outside the evaluation data. Print only the sanitized report.
            with open(os.devnull, "w", encoding="utf-8") as muted, redirect_stdout(muted), redirect_stderr(muted):
                report = asyncio.run(run())
        else:
            with redirect_stdout(sys.stderr):
                report = asyncio.run(run())
    except ModelConfigurationError as exc:
        parser.error(str(exc))
    except Exception as exc:
        if not args.real_model:
            raise
        parser.exit(1, f"Context evaluation could not finish ({type(exc).__name__}).\n")
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
