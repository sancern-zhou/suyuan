"""Model trace report: scan, summarize and compare over synthetic stores."""
import json
import subprocess
import sys
from pathlib import Path

from app.agent.evaluation.model_trace_report import (
    build_report,
    compare_reports,
    scan_store,
    summarize,
)
from app.services.model_trajectory import ModelTrajectoryStore


def _request_id(name: str) -> str:
    return f"0000000000000-{name:0<32}"


def _write_call(
    store: ModelTrajectoryStore,
    session_id: str,
    request_name: str,
    *,
    messages=None,
    tools=None,
    usage=None,
    status="completed",
    started_at="2026-12-09T08:00:00+00:00",
    duration_ms=5_000.0,
    response=None,
    error=None,
):
    record = {
        "session_id": session_id,
        "root_session_id": session_id,
        "run_id": "run-" + session_id[-4:],
        "source": "main",
        "request_id": _request_id(request_name),
        "started_at": started_at,
        "status": status,
        "provider": "testprov",
        "model": "test-model",
        "token_usage_mode": "chat_completions",
        "request": {"messages": messages or [], "tools": tools or []},
        "response": {"content": (response or {}).get("content", []), "usage": usage or {}},
        "duration_ms": duration_ms,
    }
    if error:
        record["error"] = error
    store.write(record)


def _read_call(store, session_id, request_name):
    return store.read_request(session_id, _request_id(request_name))


def test_scan_dedupes_tool_calls_across_resends(tmp_path):
    """同一 tool_use_id 随上下文重发多次：按调用去重，只算一次结果。"""
    store = ModelTrajectoryStore(directory=tmp_path)
    tool = {"type": "function", "function": {"name": "read_file", "parameters": {}}}
    assistant = {"role": "assistant", "content": [
        {"type": "tool_use", "id": "call-1", "name": "read_file", "input": {"path": "a.md"}}]}
    result = {"role": "tool", "tool_call_id": "call-1", "content": "正文"}
    session = "session_a"
    for index in range(3):
        _write_call(
            store, session, f"call{index}",
            messages=[{"role": "user", "content": "问题"}, *[assistant] * (index + 1), *([result] if index else [])],
            tools=[tool],
            usage={"input_tokens": 100, "output_tokens": 10},
        )

    rows, tools, unreadable = scan_store(store)

    assert unreadable == {}
    assert len(rows) == 3
    assert len(tools) == 1
    assert tools["call-1"].tool == "read_file"
    assert tools["call-1"].result_chars == len("正文")
    assert tools["call-1"].is_error is False
    report = summarize(rows, tools)
    assert report["tool_calls"]["unique"] == 1
    assert report["tool_calls"]["by_tool"]["read_file"]["calls"] == 1
    assert report["tool_calls"]["by_tool"]["read_file"]["errors"] == 0


def test_scan_extracts_failure_causes_and_monthly_trend(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    error_result = {
        "role": "user",
        "content": [{
            "type": "tool_result", "tool_use_id": "call-err", "is_error": True,
            "content": json.dumps({"success": False, "summary": "文件不存在: facts。请确认路径拼写"}, ensure_ascii=False),
        }],
    }
    _write_call(
        store, "session_b", "callerr",
        messages=[
            {"role": "assistant", "content": [
                {"type": "tool_use", "id": "call-err", "name": "read_file", "input": {"path": "facts"}}]},
            error_result,
        ],
        usage={"input_tokens": 0, "output_tokens": 5},
        status="completed", started_at="2026-12-05T01:00:00+00:00",
    )

    rows, tools, _ = scan_store(store)
    report = summarize(rows, tools)

    assert report["tool_calls"]["by_tool"]["read_file"]["errors"] == 1
    assert report["tool_calls"]["error_rate"] == 1.0
    causes = report["tool_calls"]["failure_causes"]
    assert causes and "文件不存在: facts" in causes[0]["cause"]
    assert causes[0]["example"].startswith("read_file")
    assert report["usage_reporting"]["input_reported_share"] == 0.0
    assert report["monthly"]["model_calls"] == {"2026-12": 1}
    assert report["monthly"]["tool_errors"] == {"2026-12": 1}


def test_repeated_identical_tool_calls_within_one_run_are_flagged(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    same_input = {"path": "report.md"}
    messages = [
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "call-a", "name": "read_file", "input": same_input},
            {"type": "tool_use", "id": "call-b", "name": "read_file", "input": same_input},
            {"type": "tool_use", "id": "call-c", "name": "read_file", "input": {"path": "other.md"}},
        ]},
    ]
    _write_call(store, "session_c", "callrep", messages=messages, usage={"input_tokens": 5})

    rows, tools, _ = scan_store(store)
    report = summarize(rows, tools)

    assert report["tool_calls"]["repeated_calls"]["redundant_total"] == 1
    assert report["tool_calls"]["repeated_calls"]["by_tool"] == {"read_file": 1}
    worst = report["tool_calls"]["repeated_calls"]["worst_groups"]
    assert worst and worst[0]["tool"] == "read_file"


def test_context_composition_and_largest_contexts(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    big_text = "x" * 40_000
    _write_call(
        store, "session_d", "callbig",
        messages=[{"role": "user", "content": big_text}],
        tools=[{"type": "function", "function": {"name": "t1", "parameters": {}}}],
        usage={"input_tokens": 900, "output_tokens": 100},
        duration_ms=12_000.0,
    )
    _write_call(
        store, "session_d", "callsmall",
        messages=[{"role": "user", "content": "小"}],
        usage={"input_tokens": 50, "output_tokens": 5},
        duration_ms=2_000.0,
    )

    rows, tools, _ = scan_store(store)
    report = summarize(rows, tools)

    assert report["overview"]["model_calls"] == 2
    assert report["context_composition"]["message_chars"] > report["context_composition"]["tool_schema_chars"]
    assert report["context_composition"]["share"]["tool_schema_chars"] < 0.05
    largest = report["largest_contexts"]
    assert largest[0]["msgs_chars"] == 40_000
    assert report["duration_ms_by_provider"]["testprov/test-model"]["p50"] == 12000.0


def test_failed_model_calls_surface_error_types(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    _write_call(
        store, "session_e", "callfail",
        messages=[{"role": "user", "content": "hi"}],
        status="failed", error={"type": "HTTPStatusError", "message": "429"},
        usage={"input_tokens": 10},
    )

    rows, tools, _ = scan_store(store)
    report = summarize(rows, tools)

    assert report["status"] == {"failed": 1}
    assert report["failed_model_calls_by_error_type"] == {"HTTPStatusError": 1}


def test_compare_reports_deltas_for_before_after(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    messages = [
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "call-e", "name": "execute_sql_query", "input": {"sql": "SELECT 1"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "call-e", "is_error": True, "content": "SQL执行失败"}]},
    ]
    _write_call(store, "session_f", "callbase", messages=messages, usage={"input_tokens": 10})

    rows, tools, _ = scan_store(store)
    baseline = summarize(rows, tools)
    assert baseline["tool_calls"]["error_rate"] == 1.0

    # 修复后：同一批次无错误、无重复
    fixed = json.loads(json.dumps(baseline))
    fixed["tool_calls"]["error_rate"] = 0.0
    fixed["tool_calls"]["repeated_calls"]["redundant_total"] = 0
    comparison = compare_reports(baseline, fixed)
    assert comparison["delta"]["tool_error_rate"] == -1.0
    assert comparison["delta"]["redundant_tool_calls"] == 0


def test_unreadable_records_are_counted_not_swallowed(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    _write_call(store, "session_g", "callok", messages=[], usage={"input_tokens": 1})
    broken = tmp_path / ("b" * 64) / "garbage.json"
    broken.parent.mkdir()
    broken.write_text("{not json", encoding="utf-8")

    rows, tools, unreadable = scan_store(store)

    assert len(rows) == 1
    assert unreadable["unreadable_records"] == 1
    report = summarize(rows, tools, unreadable=unreadable)
    assert report["overview"]["unreadable_records"] == {"unreadable_records": 1}


def test_cli_main_writes_report(tmp_path):
    store_dir = tmp_path / "store"
    store = ModelTrajectoryStore(directory=store_dir)
    _write_call(store, "session_h", "callcli", messages=[], usage={"input_tokens": 1})

    from app.agent.evaluation import model_trace_report

    output = tmp_path / "report.json"
    assert model_trace_report.main(["--store-dir", str(store_dir), "--output", str(output)]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["evaluator"]["name"] == "model_trace_report"
    assert report["overview"]["model_calls"] == 1

    since_report = model_trace_report.build_report(
        ModelTrajectoryStore(directory=store_dir), since="2026-12-31"
    )
    assert since_report["overview"]["model_calls"] == 0


def test_missing_store_directory_is_empty_report(tmp_path):
    report = build_report(ModelTrajectoryStore(directory=tmp_path / "absent"))
    assert report["overview"]["model_calls"] == 0
    assert report["tool_calls"]["unique"] == 0
