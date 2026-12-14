"""Model trace report: scan, summarize and compare over synthetic stores."""
import calendar
import dataclasses
import json
import os
from pathlib import Path

from app.agent.evaluation import model_trace_report
from app.agent.evaluation.model_trace_report import (
    COMPOSITION_PARTS,
    ModelCallRow,
    ToolCallRow,
    build_report,
    compare_reports,
    scan_store,
    summarize,
)
from app.services.model_trajectory import ModelTrajectoryStore


def _request_id(name: str) -> str:
    return f"0000000000000-{name:0<32}"


def _largest_string(value) -> int:
    """Longest text reachable from a field: what the report could leak or hoard."""
    if isinstance(value, dict):
        return max((_largest_string(item) for item in value.values()), default=0)
    if isinstance(value, (str, bytes)):
        return len(value)
    if isinstance(value, (list, tuple)):
        return max((_largest_string(item) for item in value), default=0)
    return 0


def _write_call(
    store: ModelTrajectoryStore,
    session_id: str,
    request_name: str,
    *,
    root_session_id=None,
    run_id=None,
    messages=None,
    system=None,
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
        "root_session_id": root_session_id or session_id,
        "run_id": run_id or "run-" + session_id[-4:],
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
    if system is not None:
        record["request"]["system"] = system
    if error:
        record["error"] = error
    store.write(record)


def _tool_use(call_id: str, name: str, arguments) -> dict:
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


def _tool_result(call_id: str, content, *, is_error=False) -> dict:
    return {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": call_id, "is_error": is_error, "content": content}]}


def _error_envelope(summary: str) -> str:
    return json.dumps({"success": False, "summary": summary}, ensure_ascii=False)


def test_scan_dedupes_tool_calls_across_resends(tmp_path):
    """同一 tool_use_id 随上下文重发多次：按调用去重，只算一次结果。"""
    store = ModelTrajectoryStore(directory=tmp_path)
    tool = {"type": "function", "function": {"name": "read_file", "parameters": {}}}
    issued = _tool_use("call-1", "read_file", {"path": "a.md"})
    result = _tool_result("call-1", "正文")
    session = "session_a"
    for index in range(3):
        _write_call(
            store, session, f"call{index}",
            messages=[{"role": "user", "content": "问题"}, *[result] * index],
            tools=[tool],
            response={"content": [issued] if index == 0 else []},
            usage={"input_tokens": 100, "output_tokens": 10},
        )

    calls, tools, unreadable = scan_store(store)

    assert unreadable == {}
    assert len(calls) == 3
    assert len(tools) == 1
    assert tools["call-1"].tool == "read_file"
    assert tools["call-1"].result_chars == len("正文")
    assert tools["call-1"].is_error is False
    assert tools["call-1"].started_at == "2026-12-09T08:00:00+00:00"
    report = summarize(calls, tools)
    assert report["tool_calls"]["unique"] == 1
    assert report["tool_calls"]["by_tool"]["read_file"]["calls"] == 1
    assert report["tool_calls"]["by_tool"]["read_file"]["errors"] == 0


def test_sub_agent_record_copied_into_root_directory_is_counted_once(tmp_path):
    """存储层把子代理调用同时写进子会话目录和根会话目录：按 request_id 去重。"""
    store = ModelTrajectoryStore(directory=tmp_path)
    _write_call(
        store, "session_sub", "callsub", root_session_id="session_root",
        messages=[{"role": "user", "content": "子任务"}],
        usage={"input_tokens": 10, "output_tokens": 2},
    )
    copied = [path for path in tmp_path.glob("*/*.json")]
    assert len(copied) == 2

    calls, tools, unreadable = scan_store(store)
    report = summarize(calls, tools, unreadable=unreadable)

    assert len(calls) == 1
    assert report["overview"]["model_calls"] == 1
    assert report["overview"]["sessions"] == 1
    assert unreadable == {}


def test_scan_extracts_failure_causes_and_monthly_trend(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    summary = "文件不存在: facts。请确认路径拼写"
    _write_call(
        store, "session_b", "callerr",
        messages=[{"role": "user", "content": "读取记忆"}],
        response={"content": [_tool_use("call-err", "read_file", {"path": "facts"})]},
        usage={"input_tokens": 0, "output_tokens": 5},
        status="completed", started_at="2026-12-05T01:00:00+00:00",
    )
    # 结果在发起记录之后才回到上下文：由后续记录补上结果。
    _write_call(
        store, "session_b", "callnext",
        messages=[_tool_result("call-err", _error_envelope(summary), is_error=True)],
        started_at="2026-12-05T01:00:05+00:00",
    )

    calls, tools, _ = scan_store(store)
    report = summarize(calls, tools)

    assert report["tool_calls"]["by_tool"]["read_file"]["errors"] == 1
    assert report["tool_calls"]["error_rate"] == 1.0
    causes = report["tool_calls"]["failure_causes"]
    assert causes and "文件不存在: facts" in causes[0]["cause"]
    assert causes[0]["count"] == 1
    assert causes[0]["tools"] == {"read_file": 1}
    assert causes[0]["first_seen"] == "2026-12-05T01:00:00+00:00"
    assert causes[0]["last_seen"] == "2026-12-05T01:00:00+00:00"
    assert causes[0]["by_month"] == {"2026-12": 1}
    assert causes[0]["example"].startswith("read_file")
    assert report["usage_reporting"]["input_reported_share"] == 0.0
    assert report["monthly"]["2026-12"] == {
        "model_calls": 2, "tool_calls": 1, "tool_errors": 1, "tool_error_rate": 1.0,
    }


def test_failure_cause_timeline_spans_months(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    for index, started in enumerate(("2026-10-20T00:00:00+00:00", "2026-11-03T00:00:00+00:00",
                                     "2026-12-08T00:00:00+00:00")):
        call_id = f"call-x{index}"
        _write_call(
            store, "session_b1", f"callx{index}", run_id="run-timeline",
            messages=[_tool_result(call_id, _error_envelope("目录 backend/data 不存在"), is_error=True)],
            response={"content": [_tool_use(call_id, "read_file", {"path": f"p{index}"})]},
            started_at=started,
        )

    calls, tools, _ = scan_store(store)
    cause = summarize(calls, tools)["tool_calls"]["failure_causes"][0]

    assert cause["count"] == 3
    assert cause["first_seen"].startswith("2026-10-20")
    assert cause["last_seen"].startswith("2026-12-08")
    assert cause["by_month"] == {"2026-10": 1, "2026-11": 1, "2026-12": 1}


def test_tool_error_rate_per_month_uses_unique_tool_calls(tmp_path):
    """每个工具调用 = 发起记录 + 回结果的后续记录；结果随上下文重发不重复计数。"""
    store = ModelTrajectoryStore(directory=tmp_path)
    for index in range(4):
        call_id = f"call-m{index}"
        failed = index == 0
        _write_call(
            store, "session_m", f"callm{index}a", run_id="run-months",
            messages=[{"role": "user", "content": f"查询 {index}"}],
            response={"content": [_tool_use(call_id, "execute_sql_query", {"sql": f"SELECT {index}"})]},
            started_at=f"2026-11-{index + 1:02d}T00:00:00+00:00",
        )
        for round_index in range(2):  # 同一结果在后两条请求里各出现一次
            _write_call(
                store, "session_m", f"callm{index}b{round_index}", run_id="run-months",
                messages=[_tool_result(call_id, _error_envelope("失败") if failed else "ok",
                                       is_error=failed)],
                started_at=f"2026-11-{index + 1:02d}T00:00:0{round_index + 1}+00:00",
            )

    report = build_report(store)

    assert report["monthly"] == {
        "2026-11": {"model_calls": 12, "tool_calls": 4, "tool_errors": 1, "tool_error_rate": 0.25},
    }
    assert report["tool_calls"]["by_tool"]["execute_sql_query"] == {
        "calls": 4, "errors": 1, "without_result": 0, "error_rate": 0.25,
    }


def test_report_separates_declared_result_status_from_runtime_error_flag(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    results = [
        ("legacy-empty", {"status": "empty", "success": False, "data": []}, True),
        ("valid-empty", {"status": "empty", "success": True, "data": []}, False),
        ("failure", {"status": "failed", "success": False, "data": None}, True),
        ("partial", {"status": "partial", "success": True}, False),
        ("zero", {"status": "success", "success": True, "data": [{"count": 0}]}, False),
        ("created", {"status": "created", "success": True}, False),
        ("legacy", "legacy result", False),
    ]
    _write_call(store, "session", "issued", response={
        "content": [_tool_use(call_id, "query", {}) for call_id, _, _ in results]
        + [_tool_use("no-result", "query", {})],
    })
    messages = [
        _tool_result(call_id, json.dumps(value), is_error=marked)
        for call_id, value, marked in results
    ]
    _write_call(store, "session", "result", messages=messages)
    _write_call(store, "session", "resent", messages=messages + [
        _tool_result("legacy", '{"status":"empty"}'),
        _tool_result("legacy", '{"status":"success"}'),
    ])

    tools = build_report(store)["tool_calls"]
    assert tools["unique"] == 8
    assert tools["errors"] == 2
    assert tools["by_result_status"] == {
        "conflicting": {"calls": 1, "error_flags": 0},
        "created": {"calls": 1, "error_flags": 0},
        "empty": {"calls": 2, "error_flags": 1},
        "failed": {"calls": 1, "error_flags": 1},
        "missing": {"calls": 1, "error_flags": 0},
        "partial": {"calls": 1, "error_flags": 0},
        "success": {"calls": 1, "error_flags": 0},
    }


def test_repeated_identical_tool_calls_within_one_run_are_flagged(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    same_input = {"path": "report.md"}
    _write_call(
        store, "session_c", "callrep",
        response={"content": [
            _tool_use("call-a", "read_file", same_input),
            _tool_use("call-b", "read_file", same_input),
            _tool_use("call-c", "read_file", {"path": "other.md"}),
        ]},
        messages=[{"role": "user", "content": "读文件"}], usage={"input_tokens": 5},
    )

    calls, tools, _ = scan_store(store)
    report = summarize(calls, tools)

    assert report["tool_calls"]["unique"] == 3
    assert report["tool_calls"]["repeated_calls"]["redundant_total"] == 1
    assert report["tool_calls"]["repeated_calls"]["groups"] == 1
    assert report["tool_calls"]["repeated_calls"]["by_tool"] == {"read_file": 1}
    worst = report["tool_calls"]["repeated_calls"]["worst_groups"]
    assert worst and worst[0]["tool"] == "read_file"


def test_context_composition_splits_every_request_part(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    image_payload = "A" * 30_000
    _write_call(
        store, "session_d", "callbig",
        system="你是助手",
        messages=[
            {"role": "user", "content": [
                {"type": "text", "text": "看图"}, {"type": "image", "source": {"data": image_payload}}]},
            {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "想一想"}, {"type": "text", "text": "好的"}]},
            _tool_result("call-old", [{"type": "text", "text": "表格正文"},
                                      {"type": "image", "source": {"data": image_payload}}]),
        ],
        tools=[{"type": "function", "function": {"name": "t1", "parameters": {}}}],
        usage={"input_tokens": 900, "output_tokens": 100},
        duration_ms=12_000.0,
    )

    calls, tools, _ = scan_store(store)
    report = summarize(calls, tools)
    composition = report["context_composition"]

    assert set(COMPOSITION_PARTS) <= set(composition)
    assert composition["system"] == len("你是助手")
    assert composition["user_text"] == len("看图")
    assert composition["assistant_text"] == len("好的")
    assert composition["assistant_thinking"] == len("想一想")
    assert composition["tool_result"] == len("表格正文")
    assert composition["multimodal"] == 2 * (len("type") + len("image") + len("source")
                                              + len("data") + len(image_payload))
    assert composition["tool_schema"] > 0
    assert composition["share"]["multimodal"] > 0.99
    # 请求体 6 万字符（≥5 万，计入分布），工具结果只占其中 4 个字符。
    assert composition["tool_result_share_per_request"]["count"] == 1
    assert composition["tool_result_share_per_request"]["p50"] == round(4 / 60_049, 4)
    assert calls[0].msgs_chars == composition["multimodal"] + composition["tool_result"] \
        + composition["user_text"] + composition["assistant_text"] + composition["assistant_thinking"]
    assert calls[0].tool_result_n == 1


def test_system_messages_inside_messages_are_counted_once(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    _write_call(store, "session_s1", "callsys1",
                messages=[{"role": "system", "content": "系统提示"}, {"role": "user", "content": "问题"}])
    _write_call(store, "session_s2", "callsys2",
                messages=[{"role": "user", "content": "问题"}], system="系统提示")

    calls, _, _ = scan_store(store)

    assert [call.parts["system"] for call in calls] == [len("系统提示")] * 2


def test_large_payloads_are_measured_never_retained(tmp_path):
    """报告保留的是特征，不是原文：数 MB 的图片、超长工具参数只留下长度和短头。"""
    store = ModelTrajectoryStore(directory=tmp_path)
    _write_call(
        store, "session_p", "callpayload",
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "data": "B" * 2_000_000}}]}],
        response={"content": [_tool_use("call-big", "write_file",
                                        {"path": "a.py", "content": "print(1)\n" * 60_000})]},
        usage={"input_tokens": 1},
    )

    calls, tools, _ = scan_store(store)

    assert calls[0].parts["multimodal"] > 2_000_000
    assert len(tools["call-big"].input_key) == 2000
    assert len(tools["call-big"].input_head) == 600
    assert not hasattr(calls[0], "record")
    for row_type, row in ((ModelCallRow, calls[0]), (ToolCallRow, tools["call-big"])):
        for field in dataclasses.fields(row_type):
            assert _largest_string(getattr(row, field.name)) <= 2000, field.name


def test_largest_contexts_and_duration_by_context_bucket(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    _write_call(
        store, "session_d", "callbig",
        messages=[{"role": "user", "content": "x" * 40_000}],
        usage={"input_tokens": 900, "output_tokens": 100},
        duration_ms=12_000.0,
    )
    _write_call(
        store, "session_d", "callmedium",
        messages=[{"role": "user", "content": "y" * 60_000}],
        usage={"input_tokens": 50, "output_tokens": 5},
        duration_ms=9_000.0,
    )
    _write_call(
        store, "session_d", "callsmall",
        messages=[{"role": "user", "content": "小"}],
        usage={"input_tokens": 50, "output_tokens": 5},
        duration_ms=2_000.0,
    )

    report = build_report(store)

    assert report["overview"]["model_calls"] == 3
    largest = report["largest_contexts"]
    assert [(item["msgs_chars"], item["msgs_n"]) for item in largest[:2]] == [(60_000, 1), (40_000, 1)]
    duration = report["duration_ms_by_provider"]["testprov/test-model"]
    assert duration["overall"]["p50"] == 9000.0
    assert duration["by_context_bucket"]["<50K"] == {
        "count": 2, "p50": 12000.0, "p90": 12000.0, "p99": 12000.0,
        "max": 12000.0, "mean": 7000.0, "sum": 14000.0,
    }
    assert duration["by_context_bucket"]["50-150K"]["count"] == 1
    assert duration["by_context_bucket"]["≥400K"] == {"count": 0}


def test_tool_result_share_per_request_ignores_tiny_requests(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    _write_call(store, "session_t", "calltiny", messages=[{"role": "user", "content": "小"}])
    _write_call(
        store, "session_t", "callbig",
        messages=[{"role": "user", "content": "问" * 25_000},
                  _tool_result("call-r1", "结" * 75_000)],
        response={"content": [_tool_use("call-r1", "read_file", {"path": "a"})]},
    )

    report = build_report(store)

    assert report["context_composition"]["tool_result_share_per_request"]["count"] == 1
    assert report["context_composition"]["tool_result_share_per_request"]["p50"] == 0.75


def test_failed_model_calls_surface_error_types(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    _write_call(
        store, "session_e", "callfail",
        messages=[{"role": "user", "content": "hi"}],
        status="failed", error={"type": "HTTPStatusError", "message": "429"},
        usage={"input_tokens": 10},
    )

    report = build_report(store)

    assert report["status"] == {"failed": 1}
    assert report["failed_model_calls_by_error_type"] == {"HTTPStatusError": 1}


def test_result_without_issuing_record_keeps_outcome_and_recovers_name(tmp_path):
    """发起记录不可读时结果不丢：先留 outcome，再从上下文里的 tool_use 补回工具名。"""
    store = ModelTrajectoryStore(directory=tmp_path)
    issued = _tool_use("call-orphan", "execute_python", {"code": "print(1)"})
    _write_call(
        store, "session_o", "callorphan",
        messages=[{"role": "assistant", "content": [issued]},
                  _tool_result("call-orphan", _error_envelope("沙箱未声明该路径"), is_error=True)],
    )

    calls, tools, _ = scan_store(store)
    report = summarize(calls, tools)

    tool = tools["call-orphan"]
    assert tool.tool == "execute_python"
    assert tool.is_error is True
    assert tool.input_key is None  # 无发起记录：参数未知，不参与重复判定
    assert report["tool_calls"]["unique"] == 1
    assert report["tool_calls"]["failure_causes"][0]["cause"].startswith("沙箱未声明该路径")
    assert report["tool_calls"]["repeated_calls"]["redundant_total"] == 0


def test_compare_reports_deltas_for_before_after(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    messages = [
        _tool_result("call-e", "SQL执行失败", is_error=True),
    ]
    _write_call(store, "session_f", "callbase", messages=messages,
                response={"content": [_tool_use("call-e", "execute_sql_query", {"sql": "SELECT 1"})]},
                usage={"input_tokens": 10})

    baseline = build_report(store)
    assert baseline["tool_calls"]["error_rate"] == 1.0

    # 修复后：同一批次无错误、无重复，该根因不再出现
    fixed = json.loads(json.dumps(baseline))
    fixed["tool_calls"]["error_rate"] = 0.0
    fixed["tool_calls"]["repeated_calls"]["redundant_total"] = 0
    fixed["tool_calls"]["failure_causes"] = []
    comparison = compare_reports(baseline, fixed)
    assert comparison["delta"]["tool_error_rate"] == -1.0
    assert comparison["delta"]["redundant_tool_calls"] == 0
    assert comparison["failure_cause_deltas"] == [{
        "cause": "SQL执行失败", "baseline": 1, "candidate": 0, "delta": -1,
    }]


def test_unreadable_records_are_counted_not_swallowed(tmp_path):
    store = ModelTrajectoryStore(directory=tmp_path)
    _write_call(store, "session_g", "callok", messages=[], usage={"input_tokens": 1})
    broken = tmp_path / ("b" * 64) / "garbage.json"
    broken.parent.mkdir()
    broken.write_text("{not json", encoding="utf-8")

    calls, tools, unreadable = scan_store(store)

    assert len(calls) == 1
    assert unreadable == {"unreadable_records": 1}
    report = summarize(calls, tools, unreadable=unreadable)
    assert report["overview"]["unreadable_records"] == {"unreadable_records": 1}


def test_cli_main_writes_report(tmp_path):
    store_dir = tmp_path / "store"
    store = ModelTrajectoryStore(directory=store_dir)
    _write_call(store, "session_h", "callcli", messages=[], usage={"input_tokens": 1})

    output = tmp_path / "report.json"
    assert model_trace_report.main(["--store-dir", str(store_dir), "--output", str(output)]) == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["evaluator"] == {"name": "model_trace_report", "version": "3", "method": "code"}
    assert report["overview"]["model_calls"] == 1
    assert report["scan_seconds"] >= 0
    assert not list(tmp_path.glob("*.tmp"))  # 临时文件已让位给完整报告


def test_cli_output_replace_retries_while_a_reader_holds_the_file(tmp_path, monkeypatch):
    target = tmp_path / "report.json"
    target.write_text("old", encoding="utf-8")
    attempts = []
    real_replace = os.replace

    def replace(source, destination):
        attempts.append(source)
        if len(attempts) == 1:
            raise PermissionError(13, "being used by another process")
        real_replace(source, destination)

    monkeypatch.setattr(model_trace_report.os, "replace", replace)
    monkeypatch.setattr(model_trace_report.time, "sleep", lambda _seconds: None)

    assert model_trace_report.main([
        "--store-dir", str(tmp_path / "absent"), "--output", str(target),
    ]) == 0
    assert len(attempts) == 2
    assert json.loads(target.read_text(encoding="utf-8"))["overview"]["model_calls"] == 0


def test_since_window_counts_calls_issued_inside_it_only(tmp_path):
    store_dir = tmp_path / "store"
    store = ModelTrajectoryStore(directory=store_dir)
    old_call = "call-old"
    _write_call(
        store, "session_w", "callw0", run_id="run-window",
        messages=[{"role": "user", "content": "旧请求"}],
        response={"content": [_tool_use(old_call, "read_file", {"path": "before.md"})]},
        started_at="2026-11-20T00:00:00+00:00",
    )
    _write_call(
        store, "session_w", "callw1", run_id="run-window",
        messages=[_tool_result(old_call, "旧结果", is_error=True),
                  {"role": "user", "content": "窗口内请求"}],
        response={"content": [_tool_use("call-new", "read_file", {"path": "after.md"})]},
        started_at="2026-12-02T00:00:00+00:00",
    )
    _write_call(
        store, "session_w", "callw2", run_id="run-window",
        messages=[_tool_result(old_call, "旧结果", is_error=True),
                  _tool_result("call-new", "新结果")],
        started_at="2026-12-02T00:00:05+00:00",
    )

    since = "2026-12-01"
    calls, tools, unreadable = scan_store(store, since=since)

    assert unreadable == {}
    assert [call.request_id for call in calls] == [_request_id("callw1"), _request_id("callw2")]
    assert set(tools) == {"call-new"}
    assert tools["call-new"].result_chars == len("新结果")
    assert summarize(calls, tools)["monthly"]["2026-12"]["tool_error_rate"] == 0.0


def test_since_skips_older_files_before_parsing(tmp_path, monkeypatch):
    store_dir = tmp_path / "store"
    store = ModelTrajectoryStore(directory=store_dir)
    _write_call(store, "session_w", "callfresh", messages=[], usage={"input_tokens": 1})
    stale = store_dir / ("c" * 64) / "stale.json"
    stale.parent.mkdir()
    stale.write_text("{not json", encoding="utf-8")
    epoch = calendar.timegm((2026, 11, 15, 0, 0, 0))
    os.utime(stale, (epoch, epoch))
    real_read_text = Path.read_text
    parsed = []

    def read_text(self, *args, **kwargs):
        parsed.append(self.name)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)

    calls, _, unreadable = scan_store(store, since="2026-12-01")

    assert len(calls) == 1
    assert unreadable == {}
    assert [name for name in parsed if name.endswith(".json")] == [_request_id("callfresh") + ".json"]


def test_index_runs_locates_failures_and_repeats_per_run(tmp_path):
    """全局报告回答"哪类问题多"；按运行索引回答"发生在哪一次运行、是哪几次调用"。"""
    store = ModelTrajectoryStore(directory=tmp_path)
    arguments = {"path": "facts"}
    _write_call(
        store, "session_i", "calli0", run_id="run-i",
        messages=[{"role": "user", "content": "读取"}],
        response={"content": [_tool_use("call-a1", "read_file", arguments),
                              _tool_use("call-p1", "execute_python", {"code": "print(1)"})]},
        started_at="2026-12-09T08:00:00+00:00", duration_ms=1_000.0,
    )
    _write_call(
        store, "session_i", "calli1", run_id="run-i",
        messages=[_tool_result("call-a1", "文件不存在: facts", is_error=True),
                  _tool_result("call-p1", "ok")],
        response={"content": [_tool_use("call-a2", "read_file", arguments)]},
        started_at="2026-12-09T08:00:10+00:00", duration_ms=2_000.0,
    )
    _write_call(
        store, "session_i", "calli2", run_id="run-i",
        messages=[_tool_result("call-a1", "文件不存在: facts", is_error=True),
                  _tool_result("call-p1", "ok"),
                  _tool_result("call-a2", "文件不存在: facts", is_error=True)],
        started_at="2026-12-09T08:00:20+00:00", status="failed",
        error={"type": "ReadTimeout", "message": "timeout"}, duration_ms=30_000.0,
    )
    _write_call(store, "session_j", "callj0", run_id="run-j",
                messages=[{"role": "user", "content": "顺利的一次"}],
                started_at="2026-12-09T08:05:00+00:00")

    calls, tools, _ = scan_store(store)
    runs = model_trace_report.index_runs(calls, tools)

    assert [run["run_id"] for run in runs] == ["run-j", "run-i"]
    assert runs[1]["model_calls"] == 3 and runs[1]["model_failures"] == 1
    assert runs[1]["tool_calls"] == 3 and runs[1]["tool_errors"] == 2
    assert runs[1]["redundant_calls"] == 1
    assert runs[1]["duration_ms"] == 3000.0  # 失败的那次不计入
    assert runs[1]["first_call"].startswith("2026-12-09T08:00:00")
    assert runs[1]["last_call"].startswith("2026-12-09T08:00:20")
    assert runs[1]["failures"] == [
        {"tool": "read_file", "at": "2026-12-09T08:00:10+00:00", "call_id": "call-a2",
         "cause": "文件不存在: facts", "input_head": '{"path": "facts"}'},
        {"tool": "read_file", "at": "2026-12-09T08:00:00+00:00", "call_id": "call-a1",
         "cause": "文件不存在: facts", "input_head": '{"path": "facts"}'},
    ]
    assert runs[1]["repeats"] == [{"tool": "read_file", "count": 2, "input_head": '{"path": "facts"}'}]
    assert runs[1]["max_context_chars"] == max(call.msgs_chars for call in calls if call.run_id == "run-i")
    assert runs[0]["failures"] == [] and runs[0]["tool_calls"] == 0
    # 与全局报告口径一致：逐运行冗余之和 = 全局重复调用数
    assert sum(run["redundant_calls"] for run in runs) == summarize(calls, tools)["tool_calls"]["repeated_calls"]["redundant_total"]
    assert json.loads(json.dumps(runs, ensure_ascii=False)) == runs


def test_cli_writes_runs_index_next_to_the_report(tmp_path):
    store_dir = tmp_path / "store"
    store = ModelTrajectoryStore(directory=store_dir)
    _write_call(store, "session_k", "callk0", run_id="run-k",
                response={"content": [_tool_use("call-k1", "read_file", {"path": "x"})]})

    output, runs_output = tmp_path / "report.json", tmp_path / "runs.json"
    assert model_trace_report.main([
        "--store-dir", str(store_dir), "--output", str(output), "--runs-output", str(runs_output),
    ]) == 0
    index = json.loads(runs_output.read_text(encoding="utf-8"))

    assert index["since"] is None
    assert [run["run_id"] for run in index["runs"]] == ["run-k"]
    assert index["runs"][0]["tool_calls"] == 1 and index["runs"][0]["failures"] == []


def test_report_rows_link_back_to_their_run_with_whole_identifiers(tmp_path):
    """会话 ID 可达 50+ 字符：报告里的标识不能截断，否则页面无法回链到运行诊断。"""
    store = ModelTrajectoryStore(directory=tmp_path)
    session_id = "expert_session_1796867471777_c1701ej8a_consolidation_10_20" + "_padding"
    run_id = "09332941ffd2467d95e8e61a11bb6dfe" * 2
    arguments = {"path": "x" * 300}
    for index in range(2):
        _write_call(
            store, session_id, f"calll{index}", run_id=run_id,
            messages=[{"role": "user", "content": "大" * 70_000}],
            response={"content": [_tool_use(f"call-l{index}", "read_file", arguments)]},
        )

    report = build_report(store)

    largest = report["largest_contexts"][0]
    assert largest["session_id"] == session_id and largest["run_id"] == run_id
    group = report["tool_calls"]["repeated_calls"]["worst_groups"][0]
    assert group["session"] == session_id and group["run_id"] == run_id and group["count"] == 1  # 2 次相同调用 = 1 次冗余
    assert [run["session_id"] for run in model_trace_report.index_runs(*scan_store(store)[:2])] == [session_id]


def test_error_message_names_the_first_warning_of_a_list_envelope(tmp_path):
    """没有 summary 的结果包只带告警列表：归因到第一条告警，而不是一串 JSON 原文。"""
    store = ModelTrajectoryStore(directory=tmp_path)
    envelope = {
        "status": "empty", "success": False,
        "warnings": [{"code": "HISTORY_BACKFILL_PENDING", "message": "广州市边界层高度仍有缺口；补采状态：pending。"}],
    }
    for index in range(2):
        call_id = f"call-w{index}"
        _write_call(
            store, "session_w1", f"callw{index}", run_id="run-warn",
            messages=[_tool_result(call_id, "ok")] if index else [{"role": "user", "content": "取数"}],
            response={"content": [_tool_use(call_id, "get_weather_data", {"city": f"市{index}"})]},
            started_at=f"2026-12-0{index + 1}T00:00:00+00:00",
        )
    _write_call(
        store, "session_w1", "callw9", run_id="run-warn",
        messages=[_tool_result("call-w0", json.dumps(envelope, ensure_ascii=False), is_error=True),
                  _tool_result("call-w1", json.dumps(envelope, ensure_ascii=False), is_error=True)],
        started_at="2026-12-03T00:00:00+00:00",
    )

    causes = build_report(store)["tool_calls"]["failure_causes"]

    assert [cause["cause"] for cause in causes] == [
        "HISTORY_BACKFILL_PENDING；广州市边界层高度仍有缺口；补采状态：pending。"]
    assert causes[0]["count"] == 2

    # 结果包超过保留头长（2000 字符）时 JSON 已截断：仍按第一条告警归因。
    long_envelope = {**envelope, "warnings": [
        {"code": "HISTORY_BACKFILL_PENDING", "message": "广州市边界层高度仍有缺口；补采状态：pending。"},
        *({"code": f"FILL_{index}", "message": "补" * 60} for index in range(60)),
    ]}
    assert len(json.dumps(long_envelope, ensure_ascii=False)) > 2000
    _write_call(
        store, "session_w2", "callwx", run_id="run-warn-long",
        messages=[_tool_result("call-x", json.dumps(long_envelope, ensure_ascii=False), is_error=True)],
        response={"content": [_tool_use("call-x", "get_weather_data", {"city": "市"})]},
    )

    merged = build_report(store)["tool_calls"]["failure_causes"][0]
    assert merged["cause"] == "HISTORY_BACKFILL_PENDING；广州市边界层高度仍有缺口；补采状态：pending。"
    assert merged["count"] == 3 and merged["tools"] == {"get_weather_data": 3}
    # 原始证据不归一数字，保留原样便于检索
    run = model_trace_report.index_runs(*scan_store(store)[:2])[0]
    assert run["failures"][0]["cause"].startswith("HISTORY_BACKFILL_PENDING；广州市边界层高度仍有缺口；补采状态：pending")


def test_missing_store_directory_is_empty_report(tmp_path):
    report = build_report(ModelTrajectoryStore(directory=tmp_path / "absent"))
    assert report["overview"]["model_calls"] == 0
    assert report["tool_calls"]["unique"] == 0
    assert report["monthly"] == {}


def test_sample_04_result_state_counts_are_rebuilt_from_fields(tmp_path):
    """样本 04 的 110 条观测 / 47 条错误标记按脱敏字段重建（模拟，不读现场库）。"""
    store = ModelTrajectoryStore(directory=tmp_path)
    counts = {"success": 39, "empty": 36, "created": 22, "failed": 11, "partial": 2}
    results = []
    number = 0
    for status, count in counts.items():
        for _ in range(count):
            call_id = f"sample4-{number}"
            results.append((call_id, status, status in {"empty", "failed"}))
            number += 1
    _write_call(store, "sample-04", "issued", response={
        "content": [_tool_use(call_id, "query", {}) for call_id, _, _ in results],
    })
    messages = [
        _tool_result(call_id, json.dumps({"status": status, "success": status != "failed"}),
                     is_error=is_error)
        for call_id, status, is_error in results
    ]
    _write_call(store, "sample-04", "results", messages=messages)

    report = build_report(store)
    tool_calls = report["tool_calls"]
    assert tool_calls["unique"] == 110
    assert tool_calls["errors"] == 47
    assert tool_calls["by_result_status"] == {
        "created": {"calls": 22, "error_flags": 0},
        "empty": {"calls": 36, "error_flags": 36},
        "failed": {"calls": 11, "error_flags": 11},
        "partial": {"calls": 2, "error_flags": 0},
        "success": {"calls": 39, "error_flags": 0},
    }
