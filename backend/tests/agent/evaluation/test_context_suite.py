import json
import os
import subprocess
import sys
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from app.agent.evaluation import EvaluationStore
from app.agent.evaluation.context_model import LLMContextModel, ProviderRequestError
from app.agent.evaluation.context_suite import (
    ModelReply,
    ProviderUsage,
    SyntheticContextModel,
    main,
    run_context_suite,
)


@pytest.fixture
def store(tmp_path):
    return EvaluationStore(tmp_path, "synthetic-context-suite-test", "test")


@pytest.mark.asyncio
async def test_full_vs_deferred_uses_same_cases_and_promotes_only_on_call(store):
    report = await run_context_suite(store, groups=("tools",))
    assert report["passed"]
    pair = report["groups"]["tools"]
    comparison = pair["comparison"]
    assert comparison["paired_count"] == 4
    assert comparison["deltas"]["quality"] == 0
    assert comparison["deltas"]["initial_tool_schema_chars"] < 0
    baseline = store.get("run", comparison["baseline_run_id"])
    candidate = store.get("run", comparison["candidate_run_id"])
    assert baseline["dataset_id"] == candidate["dataset_id"] == pair["dataset_id"]
    left = store.get("snapshot", baseline["snapshot_id"])
    right = store.get("snapshot", candidate["snapshot_id"])
    assert left.pop("variant") == "full"
    assert right.pop("variant") == "deferred"
    assert left == right

    for case_id, case in pair["cases"].items():
        assert case["baseline"]["answer"] == case["candidate"]["answer"]
        metrics = case["candidate"]["metrics"]
        assert metrics["coverage"] == metrics["grounded_coverage"] == metrics["quality"] == 1
        calls = candidate["outputs"][case_id]["calls"]
        if case_id in {"query-direct", "query-resident"}:
            expected_tools = [] if case_id == "query-direct" else ["fixture_station_lookup"]
            for arm in case.values():
                assert arm["metrics"]["search_calls"] == 0
                assert arm["metrics"]["model_calls"] == len(expected_tools) + 1
                assert [call["name"] for call in arm["details"]["tool_calls"]] == expected_tools
            assert all(not call["promoted_tools"] and call["stubbed_tools"] == 5 for call in calls)
        else:
            assert metrics["model_calls"] == case["baseline"]["metrics"]["model_calls"] + 1
            assert metrics["search_calls"] == 1
            assert [call["stubbed_tools"] for call in calls] == [5, 5, 5, 4]
            business_tool = f"fixture_daily_{case_id.removeprefix('query-')}"
            assert [call["promoted_tools"] for call in calls] == [[], [], [], [business_tool]]
            assert [call["name"] for call in case["candidate"]["details"]["tool_calls"]] == [
                "fixture_station_lookup", "tool_search", business_tool,
            ]
        assert case["candidate"]["details"]["usage"]["total"]["provider_usage"] == {
            "reported_calls": 0, "input_tokens": None, "output_tokens": None,
        }


@pytest.mark.asyncio
async def test_compression_preserves_correction_and_rereads_original(store):
    report = await run_context_suite(store, groups=("compression",))
    assert report["passed"]
    pair = report["groups"]["compression"]
    assert pair["comparison"]["paired_count"] == 2
    retain = pair["cases"]["report-retain"]["candidate"]
    reread = pair["cases"]["report-reread"]["candidate"]
    for arm in (retain, reread):
        assert arm["details"]["compacted"]
        assert arm["details"]["checks"]["caliber"]["visible_before"]
        assert arm["details"]["checks"]["resource_id"]["visible_before"]
        assert arm["metrics"]["summary_calls"] == 1
        assert arm["metrics"]["history_after_chars"] < arm["details"]["history_before_chars"]
    assert retain["metrics"]["initial_evidence_coverage"] == 1
    assert retain["metrics"]["reread_calls"] == 0
    assert retain["metrics"]["model_calls"] == 2
    assert reread["metrics"]["initial_evidence_coverage"] == 0.5
    assert reread["metrics"]["grounded_coverage"] == 1
    assert reread["metrics"]["reread_calls"] == reread["metrics"]["reread_followup_model_calls"] == 1
    assert reread["metrics"]["model_calls"] == 3
    for field in ("sample_count", "evidence_id"):
        check = reread["details"]["checks"][field]
        assert not check["visible_before"] and check["visible_at_answer"]
    assert reread["answer"] == pair["cases"]["report-reread"]["baseline"]["answer"]
    assert reread["details"]["usage"]["summary"]["estimated_input_tokens"] > 0
    assert reread["details"]["usage"]["after_reread"]["estimated_input_tokens"] > 0


@pytest.mark.asyncio
async def test_missing_reference_blocks_reread_and_unguarded_guesses_cannot_pass(store):
    class LossyModel(SyntheticContextModel):
        async def complete(self, *, messages, tools, purpose, options):
            if purpose == "summary":
                return ModelReply([{"type": "text", "text": "<memory>Continue the report.</memory>"}])
            return await super().complete(messages=messages, tools=tools, purpose=purpose, options=options)

    report = await run_context_suite(store, groups=("compression",), model=LossyModel())
    assert not report["passed"]
    pair = report["groups"]["compression"]
    assert pair["comparison"]["paired_count"] == 2
    for arms in pair["cases"].values():
        case = arms["candidate"]
        assert case["details"]["compacted"]
        assert case["metrics"]["reread_calls"] == case["metrics"]["quality"] == 0
        assert all(value is None for value in case["answer"].values())

    class GuessingModel(LossyModel):
        async def complete(self, *, messages, tools, purpose, options):
            visible = str(messages)
            if purpose == "answer" and "<compact_memory_context>" in visible and "积木站" in visible:
                answer = {"caliber": "verified_hours", "resource_id": "fixture:report:retain:original",
                          "sample_count": 137, "evidence_id": "SYN-TRACE-H74"}
                return ModelReply([{"type": "text", "text": json.dumps(answer)}])
            return await super().complete(messages=messages, tools=tools, purpose=purpose, options=options)

    report = await run_context_suite(store, groups=("compression",), model=GuessingModel())
    guessed = report["groups"]["compression"]["cases"]["report-retain"]["candidate"]
    assert guessed["metrics"]["coverage"] == 1
    assert guessed["metrics"]["quality"] == guessed["metrics"]["grounded_coverage"] == 0
    assert all(item["correct"] and not item["visible_at_answer"] for item in guessed["details"]["checks"].values())


@pytest.mark.asyncio
async def test_missing_original_cannot_be_recovered_from_label(store, monkeypatch):
    get = EvaluationStore.get

    def without_sources(self, kind, artifact_id):
        if kind == "source":
            raise FileNotFoundError
        return get(self, kind, artifact_id)

    monkeypatch.setattr(EvaluationStore, "get", without_sources)
    report = await run_context_suite(store, groups=("compression",))
    reread = report["groups"]["compression"]["cases"]["report-reread"]["candidate"]
    assert not report["passed"]
    assert reread["metrics"]["reread_calls"] == 1
    assert reread["details"]["tool_calls"][0]["error"] == "fixture_source_missing"
    assert reread["metrics"]["quality"] == 0
    assert reread["metrics"]["grounded_coverage"] == reread["metrics"]["coverage"] == 0.5
    assert reread["answer"]["sample_count"] is None


@pytest.mark.asyncio
async def test_injected_model_separates_reported_usage_and_summary_retry(store):
    class UsageModel(SyntheticContextModel):
        name = "usage-test-adapter"

        async def complete(self, *, messages, tools, purpose, options):
            assert all(set(message) == {"role", "content"} for message in messages)
            if purpose == "summary":
                assert not tools and options["thinking"] is False
                if "Continue with a concise valid <memory>" not in messages[0]["content"]:
                    return ModelReply([], ProviderUsage(19, 0), "max_tokens")
            result = await super().complete(messages=messages, tools=tools, purpose=purpose, options=options)
            return replace(result, usage=ProviderUsage(13, 7)) if purpose == "summary" else result

    report = await run_context_suite(store, groups=("compression",), model=UsageModel())
    assert report["model"] == "usage-test-adapter"
    assert report["passed"]
    case = report["groups"]["compression"]["cases"]["report-retain"]["candidate"]
    usage = case["details"]["usage"]
    assert case["metrics"]["model_calls"] == 3
    assert case["metrics"]["summary_calls"] == 2
    assert usage["summary"]["provider_usage"] == usage["total"]["provider_usage"] == {
        "reported_calls": 2, "input_tokens": 32, "output_tokens": 7,
    }
    assert usage["summary"]["estimated_input_tokens"] > 32
    assert usage["answer"]["provider_usage"]["input_tokens"] is None


@pytest.mark.asyncio
async def test_compression_horizons_are_prefixes_of_same_replay_with_one_summary(store):
    class CountingModel(SyntheticContextModel):
        def __init__(self):
            self.sent = []

        async def complete(self, *, messages, tools, purpose, options):
            self.sent.append((purpose, deepcopy(messages)))
            reply = await super().complete(messages=messages, tools=tools, purpose=purpose, options=options)
            return replace(reply, usage=ProviderUsage(17, 0, 3, 0), provider_requests=1)

    model = CountingModel()
    report = await run_context_suite(store, groups=("compression",), model=model)
    assert report["passed"]
    horizons = report["groups"]["compression"]["horizons"]
    assert list(horizons) == ["1", "3", "5"]
    assert len({row["dataset_id"] for row in horizons.values()}) == 1
    assert sum(purpose == "summary" for purpose, _ in model.sent) == 2
    assert len(model.sent) == 23  # 10 baseline, 10 candidate, 2 summaries, 1 read continuation
    long_case = horizons["5"]["cases"]["report-reread"]["candidate"]
    assert long_case["metrics"]["reread_calls"] == 1
    assert all(turn["grounded_coverage"] == 1 for turn in long_case["details"]["turns"])
    candidate_turns = [messages for purpose, messages in model.sent
                       if purpose == "answer" and "<compact_memory_context>" in str(messages)]
    assert any(sum(m["role"] == "assistant" and isinstance(m["content"], list)
                   and any(b.get("type") == "text" for b in m["content"])
                   for m in messages) == 4 for messages in candidate_turns)
    for n in (1, 3, 5):
        pair = horizons[str(n)]
        baseline = pair["cost"]["baseline"]["total"]
        candidate = pair["cost"]["candidate"]["total"]
        assert baseline["provider_requests"] == baseline["model_calls"] == 2 * n
        assert candidate["provider_requests"] == candidate["model_calls"] == 2 * n + 3
        assert candidate["provider_cache"]["cache_read_input_tokens"] == 3 * (2 * n + 3)
        assert candidate["provider_cache"]["cache_creation_input_tokens"] == 0
        assert pair["cost"]["candidate"]["summary"]["model_calls"] == 2
        assert pair["cost"]["deltas"]["input_tokens"] == 51
        assert pair["cost"]["deltas"]["output_tokens"] == 0
        assert candidate["observability"]["provider_request_usage_rate"] == 1
        assert len(pair["cases"]["report-reread"]["candidate"]["details"]["turns"]) == n


@pytest.mark.asyncio
async def test_failed_arm_keeps_partial_usage_and_does_not_claim_a_complete_delta(store):
    class PartialModel(SyntheticContextModel):
        async def complete(self, *, messages, tools, purpose, options):
            if purpose == "answer" and "<compact_memory_context>" in str(messages):
                raise ProviderRequestError("ResponseInterrupted", 1)
            reply = await super().complete(messages=messages, tools=tools, purpose=purpose, options=options)
            return replace(reply, usage=ProviderUsage(12, 0, 0), provider_requests=1)

    report = await run_context_suite(store, groups=("compression",), horizons=(3,), max_cases=1, model=PartialModel())
    assert not report["passed"]
    pair = report["groups"]["compression"]["horizons"]["3"]
    assert pair["comparison"]["paired_count"] == 0
    case = pair["cases"]["report-retain"]
    assert case["baseline"]["status"] == "scored"
    failed = case["candidate"]
    assert failed["status"] == "failed"
    assert len(failed["details"]["turns"]) == 3
    assert failed["details"]["model_call_errors"] == ["ResponseInterrupted"] * 3
    usage = failed["details"]["usage"]["total"]
    assert usage["provider_requests"] == 4
    assert usage["provider_usage"] == {"reported_calls": 1, "input_tokens": 12, "output_tokens": 0}
    assert usage["observability"]["provider_request_usage_rate"] == 0.25
    assert pair["cost"]["deltas"]["provider_requests"] == 1
    assert pair["cost"]["deltas"]["input_tokens"] is None
    assert pair["cost"]["deltas"]["cache_read_input_tokens"] is None


@pytest.fixture
def model_service(monkeypatch):
    from app.services import llm_failover, llm_service

    # Provider errors normally publish failure counts via Redis. Keep the stub
    # transport test isolated from that unrelated network service.
    monkeypatch.setattr(llm_failover, "_record_failure_counter", lambda *args: None)
    monkeypatch.setattr(llm_failover, "_cooldowns", {})
    monkeypatch.setattr(llm_failover, "_failure_streaks", {})
    for key, value in {
        "llm_provider": "openai", "llm_fallbacks": "deepseek/do-not-use", "llm_extra_headers": "",
        "openai_api_mode": "chat_completions", "openai_base_url": "https://fixture.invalid/v1",
        "openai_api_key": "fixture-key", "llm_chat_completions_stream_collect": True,
        "mimo_api_mode": "anthropic_messages", "mimo_base_url": "https://fixture.invalid",
        "mimo_api_key": "fixture-key",
    }.items():
        monkeypatch.setattr(llm_service.settings, key, value)
    return llm_service


@pytest.mark.asyncio
async def test_llm_adapter_sends_fixed_chat_payload_and_counts_retry_at_http_boundary(monkeypatch, model_service):
    payloads = []
    actual_client = httpx.AsyncClient

    def send(request):
        assert request.url.path == "/v1/chat/completions"
        payloads.append(json.loads(request.content))
        if len(payloads) == 3:
            chunks = []  # an empty stream causes the production collector to retry
        else:
            chunks = [{"choices": [{"delta": {"content": '{"ok":true}'}, "finish_reason": "stop"}]}]
        if len(payloads) == 1:
            chunks.append({"choices": [], "usage": {"prompt_tokens": 23, "completion_tokens": 0,
                                                     "prompt_tokens_details": {"cached_tokens": 8}}})
        text = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(model_service.httpx, "AsyncClient",
                        lambda **kw: actual_client(transport=httpx.MockTransport(send), **kw))
    messages = [
        {"role": "system", "content": "Rules"}, {"role": "user", "content": "Read"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "call1", "name": "read", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call1", "content": "evidence"}]},
    ]
    schema = {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]}
    tools = [{"name": "read", "description": "Read fixture", "parameters": schema}]
    async with LLMContextModel.open(provider="openai", model="fixed-model", temperature=0.2, max_requests=3) as model:
        reply = await model.complete(messages=messages, tools=tools, purpose="answer", options={})
        assert reply.usage == ProviderUsage(23, 0, 8)
        assert reply.provider_requests == 1
        missing = await model.complete(messages=messages, tools=[], purpose="summary", options={"max_tokens": 96})
        assert missing.usage is None
        assert missing.provider_requests == 1
        for sends in (1, 0):
            with pytest.raises(ProviderRequestError) as exc:
                await model.complete(messages=messages, tools=tools, purpose="answer", options={})
            assert exc.value.error_type == "RequestBudgetExceeded"
            assert exc.value.provider_requests == sends
    assert len(payloads) == 3
    assert all(payload["model"] == "fixed-model" and payload["temperature"] == 0.2 for payload in payloads)
    assert payloads[0]["messages"][0] == {"role": "system", "content": "Rules"}
    assert payloads[0]["messages"][-1] == {"role": "tool", "tool_call_id": "call1", "content": "evidence"}
    assert payloads[0]["tools"][0]["function"]["parameters"] == schema
    assert payloads[1]["max_tokens"] == 96
    assert "tools" not in payloads[1]


@pytest.mark.asyncio
async def test_llm_adapter_native_usage_counts_uncached_reads_and_writes(monkeypatch, model_service):
    import anthropic

    sent = []

    def send(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "fixture-message", "type": "message", "role": "assistant", "model": "fixed-mimo",
            "content": [{"type": "text", "text": "<memory>Fixture evidence</memory>"}],
            "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 11, "output_tokens": 0, "cache_read_input_tokens": 7,
                      "cache_creation_input_tokens": 3},
        })

    base_client = anthropic.AsyncAnthropic
    monkeypatch.setattr(anthropic, "AsyncAnthropic", lambda **kw: base_client(
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(send)), **kw))
    async with LLMContextModel.open(provider="mimo", model="fixed-mimo", temperature=0.1) as model:
        reply = await model.complete(messages=[{"role": "user", "content": "Summarize"}], tools=[], purpose="summary",
                                     options={"max_tokens": 128, "temperature": 0.3, "thinking": False})
        assert reply.usage == ProviderUsage(21, 0, 7, 3)
        assert reply.provider_requests == 1
        assert reply.content[0]["text"] == "<memory>Fixture evidence</memory>"
    assert len(sent) == 1
    assert sent[0]["temperature"] == 0.1
    assert sent[0]["thinking"] == {"type": "disabled"}


def test_real_cli_requires_explicit_selection_and_forwards_safe_limits(tmp_path, monkeypatch, capsys):
    opened = []

    @asynccontextmanager
    async def open_stub(**kwargs):
        opened.append(kwargs)
        yield SyntheticContextModel()

    monkeypatch.setattr(LLMContextModel, "open", open_stub)
    base = ["--output-dir", str(tmp_path), "--suite", "compression", "--horizons", "3", "--max-cases", "1"]
    with pytest.raises(SystemExit) as exc:
        main([*base, "--provider", "openai", "--model", "fixture"])
    assert exc.value.code == 2
    assert not opened
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        main([*base, "--env-file", str(tmp_path / "missing.env")])
    assert exc.value.code == 2
    assert "--env-file must point to an existing file" in capsys.readouterr().err
    assert main([*base, "--real-model", "--provider", "openai", "--model", "fixture", "--max-requests", "9"]) == 0
    assert opened == [{"provider": "openai", "model": "fixture", "temperature": 0.0, "max_requests": 9}]
    report = json.loads(capsys.readouterr().out)
    assert list(report["groups"]["compression"]["horizons"]) == ["3"]
    assert report["groups"]["compression"]["comparison"]["paired_count"] == 1


@pytest.mark.parametrize("use_env_file", (False, True))
def test_module_cli_synthetic(tmp_path, use_env_file):
    backend = Path(__file__).resolve().parents[3]
    # On Windows, production imports use the same fcntl shim as the repository's tests.
    script = """
import runpy
import sys

attempts = []
def guard(event, args):
    # Windows asyncio uses socket.socketpair() for its event-loop wakeup pipe, which
    # connects over loopback. CPython 3.12+ renamed that fallback to `_fallback_socketpair`,
    # so match the enclosing function by name and file rather than one exact spelling.
    if event == 'socket.connect':
        frame = sys._getframe(1)
        if (frame.f_code.co_name in ('socketpair', '_fallback_socketpair')
                and frame.f_code.co_filename.endswith('socket.py')):
            return
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname'):
        attempts.append(event)
        raise AssertionError(event)

sys.addaudithook(guard)
if sys.platform == 'win32':
    runpy.run_path('tests/conftest.py')
try:
    runpy.run_module('app.agent.evaluation.context_suite', run_name='__main__')
finally:
    assert not attempts, attempts
    if '--env-file' in sys.argv:
        from config.settings import settings
        assert settings.llm_temperature == 0.17
"""
    args = ["--model", "synthetic", "--output-dir", str(tmp_path)]
    if use_env_file:
        env_file = tmp_path / "fixture.env"
        env_file.write_text("LLM_TEMPERATURE=0.17\n", encoding="utf-8")
        args += ["--env-file", str(env_file)]
    inherited = ("SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATH", "PATHEXT",
                 "TEMP", "TMP", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "CONDA_PREFIX")
    completed = subprocess.run(
        [sys.executable, "-B", "-c", script, *args],
        cwd=backend, check=False, text=True, encoding="utf-8", capture_output=True, timeout=60,
        env={**{key: os.environ[key] for key in inherited if key in os.environ},
             "PYTHONIOENCODING": "utf-8", "PROJECT": "default", "LLM_TEMPERATURE": "0.9",
             "DATA_REGISTRY_DIR": str(tmp_path / "registry"), "TIKTOKEN_CACHE_DIR": str(tmp_path / "tokens")},
    )
    assert completed.returncode == 0, completed.stderr
    report = json.loads(completed.stdout)
    assert report["passed"]
    assert {name: group["comparison"]["paired_count"] for name, group in report["groups"].items()} == {
        "tools": 4, "compression": 2,
    }
