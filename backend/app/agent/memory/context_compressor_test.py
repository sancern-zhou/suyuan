import json
import re

import pytest

import app.agent.memory.session_memory as session_memory
from app.agent.memory.context_compressor import ContextCompressor
from app.agent.memory.session_memory import SessionMemory
from app.agent.tool_adapter import _standardize_tool_result


class FakeLLMClient:
    def __init__(self, response: str = "<memory>Goal\n- Continue the original task.</memory>"):
        self.response = response
        self.calls = []

    async def chat(self, **kwargs):
        self.calls.append(kwargs)
        return self.response

    async def chat_anthropic(self, **kwargs):
        response = await self.chat(**kwargs)
        return {
            "content": [{"type": "text", "text": response}],
            "model": "test-model",
            "usage": {"input_tokens": 10, "output_tokens": 20},
            "stop_reason": "end_turn",
        }


@pytest.mark.asyncio
async def test_summary_failure_preserves_previous_memory_and_recent_history():
    class Unavailable:
        async def chat(self, **kwargs):
            raise RuntimeError("summary unavailable")

        async def chat_anthropic(self, **kwargs):
            raise RuntimeError("summary unavailable")

    compressor = ContextCompressor(Unavailable())
    prior = {
        "role": "user", "type": "compact_memory",
        "content": compressor.COMPACT_MEMORY_PREFIX + "Verified fact: station A is upstream.",
    }
    original = [prior] + _long_history()
    compacted = await compressor.compress(original, force=True)
    assert prior in compacted
    assert sum(m.get("type") == "compact_memory" for m in compacted) == 1
    assert any("继续第 7 批" in str(m["content"]) for m in compacted)
    assert any(m.get("metadata", {}).get("compression_type") == "fallback" for m in compacted)


@pytest.mark.parametrize("result", [
    {"success": True, "refs": {"files": [{"path": "/tmp/report.qmd", "usage": "artifact"}],
        "artifacts": [{"file_path": "/tmp/report.qmd"}], "visuals": [{"id": "image1"}]}},
    {"success": True, "llm_resume": {"content_preview": "测量值为42", "tool_hint": "read_file"},
        "data": {"content": "A" * 5000, "path": "/tmp/source.md"}},
    {"success": True, "data_id": "aggregate:result", "report_data_id": "report:summary",
        "source_data_ids": ["raw:source"]},
])
def test_restore_preserves_current_result_reference_contract(tmp_path, result):
    session = SessionMemory("restore-current-contract", base_dir=tmp_path)
    history = [
        {"type": "tool_use", "data": {"tool_use_id": "t1", "tool_name": "custom_reader", "input": {}}},
        {"type": "tool_result", "data": {"tool_use_id": "t1", "tool_name": "custom_reader", "result": result}},
    ]
    session.load_history_messages(history)
    messages = session.get_messages_for_llm()
    assert messages[0]["content"][0]["id"] == "t1"
    restored = json.loads(messages[1]["content"][0]["content"])
    # Recovery preserves tool-owned fields; it does not fabricate duplicated
    # context_refs, top-level content_preview, or a summary from data_id.
    # refs.visuals 是展示产物（chart_id/预览图），LLM 视图按设计剔除，
    # 交付入口只有 chart_references——因此比较时排除该项。
    expected = json.loads(json.dumps(result))
    if isinstance(expected.get("refs"), dict):
        expected["refs"].pop("visuals", None)
        if not expected["refs"]:
            expected.pop("refs")
    assert restored == expected
    assert "context_refs" not in restored


def _tool_pair(index: int, result_chars: int | None = None):
    tool_id = f"toolu_{index}"
    result = f'{{"success": true, "summary": "result {index}", "data_id": "data:{index}"}}'
    if result_chars is not None:
        result = result + " " + "r" * result_chars
    return [
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": tool_id,
                    "name": "search_history",
                    "input": {"query": f"item {index}"},
                }
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": tool_id,
                    "content": result,
                    "is_error": False,
                }
            ],
        },
    ]


def _long_history(result_chars: int | None = None, turns: int = 7):
    messages = [
        {"role": "user", "content": "请检索半年内东莞市生态环境局相关招标信息"}
    ]
    for index in range(1, turns + 1):
        messages.extend(_tool_pair(index, result_chars=result_chars))
        messages.append({"role": "assistant", "content": f"阶段 {index} 小结"})
        messages.append({"role": "user", "content": f"继续第 {index} 批筛选"})
    return messages


def _marked_history(turns: int):
    """每轮的工具入参、工具结果与后续指令都带该轮的标记（marker-轮次）。"""
    messages = [{"role": "user", "content": "请检索相关招标信息"}]
    for index in range(1, turns + 1):
        messages.extend(_tool_pair(index))
        messages[-2]["content"][0]["input"] = {"query": f"marker-{index}"}
        messages[-1]["content"][0]["content"] = f'{{"success": true, "summary": "marker-{index}"}}'
        messages.append({"role": "assistant", "content": f"阶段 {index} 小结"})
        messages.append({"role": "user", "content": f"继续第 {index} 批筛选 marker-{index}"})
    return messages


@pytest.mark.asyncio
async def test_force_compaction_creates_plain_text_memory_and_keeps_recent_tool_pair():
    client = FakeLLMClient("<memory>Goal\n- Find matching tenders.\n\nEvidence and results\n- data:1 was used.</memory>")
    compressor = ContextCompressor(client)

    compacted = await compressor.compress(
        _long_history(),
        force=True,
        force_reason="test_context_tokens_exceeded",
    )

    compact_memory = [
        msg for msg in compacted
        if msg.get("type") == "compact_memory"
    ]
    assert len(compact_memory) == 1
    assert compact_memory[0]["role"] == "user"
    assert "Runtime memory summary from earlier turns." in compact_memory[0]["content"]
    assert "Find matching tenders" in compact_memory[0]["content"]

    assert compacted[0]["type"] == "compact_memory"
    anchor_messages = [
        msg for msg in compacted
        if isinstance(msg.get("content"), str)
        and msg["content"].startswith(ContextCompressor.ANCHOR_LABEL)
    ]
    assert len(anchor_messages) == 1
    assert "东莞市生态环境局" in anchor_messages[0]["content"]
    assert any(
        isinstance(msg.get("content"), list)
        and any(block.get("type") == "tool_use" for block in msg["content"])
        for msg in compacted
    )
    assert any(
        isinstance(msg.get("content"), list)
        and any(block.get("type") == "tool_result" for block in msg["content"])
        for msg in compacted
    )
    assert client.calls
    assert "Return exactly one <memory>" in client.calls[0]["messages"][0]["content"]


def _tool_result_text(messages, tool_id):
    for msg in messages:
        for block in msg["content"] if isinstance(msg.get("content"), list) else []:
            if block.get("type") == "tool_result" and block.get("tool_use_id") == tool_id:
                return block["content"]
    raise AssertionError(f"tool result {tool_id} missing")


def _without_tool_results(messages):
    return [
        msg for msg in messages
        if not any(
            block.get("type") == "tool_result"
            for block in (msg["content"] if isinstance(msg.get("content"), list) else [])
        )
    ]


@pytest.mark.asyncio
async def test_summary_failure_preserves_history_and_shrinks_only_older_tool_results():
    class FailingLLMClient(FakeLLMClient):
        async def chat(self, **kwargs):
            self.calls.append(kwargs)
            raise RuntimeError("summary unavailable")

    compressor = ContextCompressor(FailingLLMClient())
    original = _long_history(result_chars=3000, turns=8)

    compacted = await compressor.compress(
        original,
        force=True,
        force_reason="test_failure",
    )

    # 丢弃式回退只剩锚点和最近两轮；现在一条消息都不丢，用户此前的要求原位保留
    boundary = compacted[0]
    assert boundary["type"] == "system"
    assert boundary["metadata"]["compression_type"] == "fallback"
    assert boundary["metadata"]["history_preserved"] is True
    assert len(compacted) == len(original) + 1
    assert not any(msg.get("type") == "compact_memory" for msg in compacted)
    # 原始任务消息就地改成锚点形态（全文不变，只加标签），硬下限才会钉住它
    assert compacted[1]["content"] == (
        ContextCompressor.ANCHOR_PREFIX + "请检索半年内东莞市生态环境局相关招标信息"
    )
    assert compacted[2]["content"] == original[1]["content"]  # 工具入参不动
    assert sum("东莞市生态环境局" in str(msg["content"]) for msg in compacted) == 1
    assert any("继续第 7 批" in str(msg["content"]) for msg in compacted)

    # 最近几轮之外的工具输出被缩短并留标记；最近几轮的工具输出原样保留
    for index in range(1, 7):
        shrunk = _tool_result_text(compacted[1:], f"toolu_{index}")
        assert "已截断" in shrunk
        assert len(shrunk) < len(_tool_result_text(original, f"toolu_{index}"))
    for index in (7, 8):
        assert _tool_result_text(compacted[1:], f"toolu_{index}") == _tool_result_text(
            original, f"toolu_{index}"
        )


@pytest.mark.asyncio
async def test_repeated_summary_failure_does_not_stack_boundary_messages():
    class FailingLLMClient(FakeLLMClient):
        async def chat(self, **kwargs):
            raise RuntimeError("summary unavailable")

    compressor = ContextCompressor(FailingLLMClient())
    once = await compressor.compress(_long_history(), force=True, force_reason="test_failure")
    twice = await compressor.compress(once, force=True, force_reason="test_failure")

    boundaries = [msg for msg in twice if msg.get("type") == "system"]
    assert len(boundaries) == 1
    assert len(twice) == len(once)


@pytest.mark.asyncio
async def test_recompaction_merges_large_prior_memory_instead_of_falling_back():
    """续跑时的系统性回退：旧守卫只拿新增的一小段作分母，合并后的摘要必然不小于它。"""
    client = FakeLLMClient("<memory>" + "合并后的记忆。" * 40 + "</memory>")
    compressor = ContextCompressor(client)
    prior = {
        "type": "compact_memory",
        "role": "user",
        "content": compressor.COMPACT_MEMORY_PREFIX + "既有记忆。" * 300,
    }
    # 刚压缩完不久再次触发：旧记忆很长，其后只新增了很少的几条消息
    original = [prior, {"role": "user", "content": "补充约束：只看东莞市"}]
    for index in range(1, 5):
        original.append({"role": "assistant", "content": f"第 {index} 步完成"})
        original.append({"role": "user", "content": f"继续第 {index} 步"})

    compacted = await compressor.compress(original, force=True, force_reason="test_recompaction")

    memories = [msg for msg in compacted if msg.get("type") == "compact_memory"]
    assert len(memories) == 1
    assert memories[0]["metadata"]["compression_type"] == "harness_summary"
    assert memories[0]["metadata"]["had_existing_memory"] is True
    assert "合并后的记忆" in memories[0]["content"]
    assert not any(
        msg.get("metadata", {}).get("compression_type") == "fallback" for msg in compacted
    )
    assert compressor._count_message_tokens(compacted) < compressor._count_message_tokens(original)

    # 复现旧守卫被拒的形态：摘要比"新增的被摘要轮次"长，但比"旧记忆 + 新增轮次"短
    assert memories[0]["metadata"]["compacted_group_count"] >= 1
    _, eligible = compressor._split_existing_compact_memory(original)
    compacted_groups, _ = compressor._split_recent_groups(
        compressor._drop_existing_anchor_messages(eligible)
    )
    new_part_tokens = compressor._count_message_tokens(compressor._flatten_groups(compacted_groups))
    assert compressor._count_message_tokens(memories) > new_part_tokens
    assert compressor._count_message_tokens(memories) < (
        compressor._count_message_tokens([prior]) + new_part_tokens
    )

    # 提示词同时带上了旧记忆与新增历史
    prompt = client.calls[0]["messages"][0]["content"]
    assert "既有记忆。" in prompt
    assert "补充约束：只看东莞市" in prompt


@pytest.mark.asyncio
async def test_summary_not_smaller_than_replaced_history_keeps_history():
    client = FakeLLMClient("<memory>" + "逐字照抄。" * 2000 + "</memory>")
    compressor = ContextCompressor(client)
    original = _long_history()

    compacted = await compressor.compress(original, force=True, force_reason="test_not_smaller")

    assert compacted[0]["metadata"]["compression_type"] == "fallback"
    assert compacted[0]["metadata"]["history_preserved"] is True
    assert len(compacted) == len(original) + 1
    assert not any(msg.get("type") == "compact_memory" for msg in compacted)
    assert compacted[1]["content"].startswith(ContextCompressor.ANCHOR_LABEL)
    assert compacted[2]["content"] == original[1]["content"]
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_history_smaller_than_summary_envelope_skips_the_summary_call():
    client = FakeLLMClient("<memory>summary-marker</memory>")
    compressor = ContextCompressor(client)
    messages = [
        {"type": "user", "role": "user", "content": f"user-{index}"}
        for index in range(8)
    ]

    result = await compressor._harness_compact(
        messages_to_compress=messages,
        protected_messages=[],
        anchor_messages=[],
        original_count=len(messages),
    )

    # 被替换的内容不比一份空摘要长：调模型也不可能让历史变短
    assert result == messages
    assert client.calls == []


@pytest.mark.asyncio
async def test_summary_tolerates_null_text_block_from_gateway():
    class NullTextClient(FakeLLMClient):
        async def chat_anthropic(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "content": [
                    {"type": "text", "text": None},
                    {"type": "text", "text": "<memory>Goal\n- Continue.</memory>"},
                ],
                "model": "m",
                "usage": {"input_tokens": 1, "output_tokens": 1},
                "stop_reason": "end_turn",
            }

    compressor = ContextCompressor(NullTextClient())

    compacted = await compressor.compress(_long_history(), force=True, force_reason="test_null_text")

    assert compacted[0]["type"] == "compact_memory"
    assert compacted[0]["content"].endswith("Goal\n- Continue.")


@pytest.mark.asyncio
async def test_compaction_materializes_original_task_as_pinnable_anchor():
    """硬下限从最早的消息开始丢：原始任务必须带锚点标签才钉得住。"""
    from types import SimpleNamespace

    from app.agent.context.context_builder import SimplifiedContextBuilder

    class FailingLLMClient(FakeLLMClient):
        async def chat(self, **kwargs):
            raise RuntimeError("summary unavailable")

    compressor = ContextCompressor(FailingLLMClient())
    compacted = await compressor.compress(_long_history(), force=True, force_reason="test")

    builder = object.__new__(SimplifiedContextBuilder)
    builder.max_context_tokens = 100_000
    builder.compression_threshold = 0.8
    builder.memory = SimpleNamespace(session_id="s")
    # 回退后仍超限：硬下限会从最早的非钉住消息开始收缩
    builder._estimate_messages_tokens = lambda msgs: 100_000

    trimmed = builder._enforce_compact_floor(compacted)

    assert any(
        isinstance(msg.get("content"), str)
        and msg["content"].startswith(ContextCompressor.ANCHOR_LABEL)
        and "东莞市生态环境局" in msg["content"]
        for msg in trimmed
    )


@pytest.mark.asyncio
async def test_large_history_is_summarized_in_rolling_passes_without_dropping_groups(monkeypatch):
    monkeypatch.setattr(ContextCompressor, "MAX_RENDERED_HISTORY_CHARS", 1500)
    seen_per_call = []

    class MergingClient(FakeLLMClient):
        """把摘要输入里出现的轮次标记并入既有记忆，模拟"旧记忆 + 新历史"的滚动合并。"""

        async def chat_anthropic(self, **kwargs):
            self.calls.append(kwargs)
            prompt = kwargs["messages"][0]["content"]
            history_part = prompt.split("Older history to compress:\n", 1)[1]
            seen = set(re.findall(r"marker-(\d+)", history_part))
            seen_per_call.append(seen)
            carried_block = re.search(
                r"Previously compressed memory to preserve and refine:\n(.*?)\n\n", prompt, re.DOTALL
            )
            merged = set(re.findall(r"\d+", carried_block.group(1))) if carried_block else set()
            merged |= seen
            return {
                "content": [{
                    "type": "text",
                    "text": "<memory>carried " + " ".join(sorted(merged, key=int)) + "</memory>",
                }],
                "model": "m",
                "usage": {"input_tokens": 1, "output_tokens": 1},
                "stop_reason": "end_turn",
            }

    client = MergingClient()
    compressor = ContextCompressor(client)
    original = _marked_history(turns=12)

    compacted = await compressor.compress(original, force=True, force_reason="test_rolling")

    memory = compacted[0]
    assert memory["type"] == "compact_memory"
    # 轮组：首条用户消息 1 组，之后每轮 2 组；保护段占第 12 轮与第 11 轮末尾，
    # 最近 4 组（含第 10、11 轮）原样保留，被摘要的是第 1–9 轮共 19 组
    assert memory["metadata"]["compacted_group_count"] == 19
    # 分多段滚动摘要：每一段都送进了模型，且没有哪一组被送两次
    assert len(seen_per_call) >= 2
    counted = [marker for seen in seen_per_call for marker in seen]
    assert len(counted) == len(set(counted))
    # 被摘要的第 1–9 轮全部并入了最终记忆，不因渲染预算被丢掉
    merged_markers = set(re.findall(
        r"\d+", memory["content"].replace(compressor.COMPACT_MEMORY_PREFIX, "", 1)
    ))
    assert merged_markers == {str(index) for index in range(1, 10)}
    assert any("marker-12" in str(msg["content"]) for msg in compacted[1:])


@pytest.mark.asyncio
async def test_summary_exceeding_bounded_passes_preserves_history(monkeypatch):
    monkeypatch.setattr(ContextCompressor, "MAX_RENDERED_HISTORY_CHARS", 600)
    monkeypatch.setattr(ContextCompressor, "COMPACT_MAX_SUMMARY_PASSES", 3)
    client = FakeLLMClient("<memory>Goal\n- Continue.</memory>")
    compressor = ContextCompressor(client)
    original = _long_history(result_chars=2000, turns=12)

    compacted = await compressor.compress(original, force=True, force_reason="test_bounded")

    assert compacted[0]["metadata"]["compression_type"] == "fallback"
    assert compacted[0]["metadata"]["history_preserved"] is True
    assert len(compacted) == len(original) + 1
    assert not any(msg.get("type") == "compact_memory" for msg in compacted)
    assert len(client.calls) == 3


def test_split_recent_groups_respects_optional_history_token_target():
    compressor = ContextCompressor(FakeLLMClient())
    messages = []
    for index in range(1, 8):
        messages.extend([
            {"role": "user", "content": f"question {index}"},
            {"role": "assistant", "content": f"answer {index}"},
        ])

    compacted, recent = compressor._split_recent_groups(messages, history_target_tokens=5)
    generous_compacted, generous_recent = compressor._split_recent_groups(
        messages, history_target_tokens=10_000
    )

    assert compacted
    assert recent == []
    # 目标不足时不能强行保留一组突破预算；预算足够时才保留近期轮组。
    assert len(compacted) == len(compressor._turn_groups(messages))
    assert len(recent) < len(generous_recent)
    assert generous_compacted
    assert len(generous_recent) < len(compressor._turn_groups(messages))


def test_extract_user_anchor_normalizes_existing_anchor_prefix():
    compressor = ContextCompressor(FakeLLMClient())

    anchor = compressor._extract_user_anchor([
        {
            "type": "compact_memory",
            "role": "user",
            "content": ContextCompressor.COMPACT_MEMORY_PREFIX + "Goal\n- Continue.",
        },
        {
            "role": "user",
            "content": (
                f"{ContextCompressor.ANCHOR_PREFIX}"
                f"{ContextCompressor.ANCHOR_PREFIX}"
                "原始任务"
            ),
        },
    ])

    assert anchor == [{
        "type": "user",
        "role": "user",
        "content": f"{ContextCompressor.ANCHOR_PREFIX}原始任务",
    }]
    assert anchor[0]["content"].count(ContextCompressor.ANCHOR_LABEL) == 1


@pytest.mark.asyncio
async def test_recompaction_outputs_single_canonical_anchor():
    client = FakeLLMClient("<memory>Goal\n- Continue the original task.</memory>")
    compressor = ContextCompressor(client)
    messages = [
        {
            "type": "compact_memory",
            "role": "user",
            "content": ContextCompressor.COMPACT_MEMORY_PREFIX + "Goal\n- Previous summary.",
        },
        {
            "type": "user",
            "role": "user",
            "content": (
                f"{ContextCompressor.ANCHOR_PREFIX}"
                f"{ContextCompressor.ANCHOR_PREFIX}"
                "原始任务"
            ),
        },
    ]
    for index in range(8):
        messages.append({"role": "user", "content": f"继续第 {index} 步"})
        messages.append({"role": "assistant", "content": f"第 {index} 步完成"})

    compacted = await compressor.compress(
        messages,
        force=True,
        force_reason="test_recompaction",
    )

    anchor_messages = [
        msg for msg in compacted
        if isinstance(msg.get("content"), str)
        and msg["content"].startswith(ContextCompressor.ANCHOR_LABEL)
    ]
    assert len(anchor_messages) == 1
    assert anchor_messages[0]["content"] == f"{ContextCompressor.ANCHOR_PREFIX}原始任务"
    assert anchor_messages[0]["content"].count(ContextCompressor.ANCHOR_LABEL) == 1


def test_session_memory_preserves_compact_memory_and_content_blocks_after_update(tmp_path):
    session = SessionMemory(session_id="compact-test", base_dir=tmp_path)
    compacted = [
        {"type": "user", "role": "user", "content": "[压缩保留的原始任务锚点]\n原始任务"},
        {
            "type": "compact_memory",
            "role": "user",
            "content": ContextCompressor.COMPACT_MEMORY_PREFIX + "Goal\n- Continue.",
        },
        *_tool_pair(99),
    ]

    session.update_messages(compacted)
    messages = session.get_messages_for_llm()

    assert messages[1]["role"] == "user"
    assert messages[1]["content"].startswith(ContextCompressor.COMPACT_MEMORY_PREFIX)
    assert isinstance(messages[2]["content"], list)
    assert messages[2]["content"][0]["type"] == "tool_use"
    assert isinstance(messages[3]["content"], list)
    assert messages[3]["content"][0]["type"] == "tool_result"


def test_session_memory_load_history_messages_restores_compact_memory(tmp_path):
    session = SessionMemory(session_id="restore-compact-test", base_dir=tmp_path)
    saved_messages = [
        {
            "type": "compact_memory",
            "role": "user",
            "content": ContextCompressor.COMPACT_MEMORY_PREFIX + "Goal\n- Continue.",
            "timestamp": "2026-06-02T00:00:00",
        }
    ]

    session.load_history_messages(saved_messages)
    messages = session.get_messages_for_llm()

    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    assert messages[0]["content"].startswith(ContextCompressor.COMPACT_MEMORY_PREFIX)


def test_session_memory_load_history_messages_prefers_db_role_content(tmp_path):
    session = SessionMemory(session_id="restore-db-role-content-test", base_dir=tmp_path)
    saved_messages = [
        {
            "type": "final",
            "role": "assistant",
            "content": "这是新的截图回复",
            "data": {},
            "timestamp": "2026-06-04T00:00:00",
        }
    ]

    session.load_history_messages(saved_messages)
    messages = session.get_messages_for_llm()

    assert len(messages) == 1
    assert messages[0] == {
        "role": "assistant",
        "content": "这是新的截图回复",
    }


def test_session_memory_load_history_messages_skips_display_only_react_events(tmp_path):
    session = SessionMemory(session_id="restore-display-only-events-test", base_dir=tmp_path)
    saved_messages = [
        {
            "type": "user",
            "content": "帮我查看目录",
            "timestamp": "2026-06-04T00:00:00",
        },
        {
            "type": "thought",
            "content": "准备调用工具: list_directory",
            "data": {"thought": "准备调用工具: list_directory"},
            "timestamp": "2026-06-04T00:00:01",
        },
        {
            "type": "tool_use",
            "content": "调用工具: list_directory",
            "data": {"tool_name": "list_directory", "input": {"path": "."}},
            "timestamp": "2026-06-04T00:00:02",
        },
        {
            "type": "tool_result",
            "content": "Tool Result: 列出文件",
            "data": {"tool_name": "list_directory", "result": {"summary": "列出文件"}},
            "timestamp": "2026-06-04T00:00:03",
        },
        {
            "type": "final",
            "content": "目录里有 backend 和 frontend。",
            "timestamp": "2026-06-04T00:00:04",
        },
    ]

    session.load_history_messages(saved_messages)
    messages = session.get_messages_for_llm()

    assert messages == [
        {"role": "user", "content": "帮我查看目录"},
        {"role": "assistant", "content": "目录里有 backend 和 frontend。"},
    ]


def test_session_memory_load_history_messages_rebuilds_tool_blocks_from_display_data(tmp_path):
    session = SessionMemory(session_id="restore-display-tool-data-test", base_dir=tmp_path)
    saved_messages = [
        {
            "type": "user",
            "role": "user",
            "content": "继续分析",
            "timestamp": "2026-06-04T00:00:00",
        },
        {
            "type": "tool_use",
            "role": "assistant",
            "content": "调用工具: execute_postgres_sql_query",
            "data": {
                "tool_use_id": "toolu_query_1",
                "tool_name": "execute_postgres_sql_query",
                "input": {"sql": "SELECT 1"},
            },
            "timestamp": "2026-06-04T00:00:01",
        },
        {
            "type": "thought",
            "role": "assistant",
            "content": "准备调用工具: execute_postgres_sql_query",
            "data": {"thought": "准备调用工具"},
            "timestamp": "2026-06-04T00:00:02",
        },
        {
            "type": "tool_result",
            "role": "user",
            "content": "查询到1条记录",
            "data": {
                "tool_use_id": "toolu_query_1",
                "tool_name": "execute_postgres_sql_query",
                "result": {"summary": "查询到1条记录", "rows": [{"value": 1}]},
                "is_error": False,
            },
            "timestamp": "2026-06-04T00:00:03",
        },
    ]

    session.load_history_messages(saved_messages)
    messages = session.get_messages_for_llm()

    assert messages[0] == {"role": "user", "content": "继续分析"}
    assert messages[1] == {
        "role": "assistant",
        "content": [
            {
                "type": "tool_use",
                "id": "toolu_query_1",
                "name": "execute_postgres_sql_query",
                "input": {"sql": "SELECT 1"},
            }
        ],
    }
    assert messages[2]["role"] == "user"
    assert messages[2]["content"][0]["type"] == "tool_result"
    assert messages[2]["content"][0]["tool_use_id"] == "toolu_query_1"
    assert messages[2]["content"][0]["is_error"] is False
    assert "\"summary\": \"查询到1条记录\"" in messages[2]["content"][0]["content"]


def test_session_memory_load_history_messages_restores_field_compacted_tool_result(tmp_path):
    session = SessionMemory(session_id="restore-light-tool-result-test", base_dir=tmp_path)
    saved_messages = [
        {
            "type": "tool_use",
            "role": "assistant",
            "content": "调用工具: render_chart",
            "data": {
                "tool_use_id": "toolu_chart_1",
                "tool_name": "render_chart",
                "input": {"chart_type": "line"},
            },
            "timestamp": "2026-06-04T00:00:01",
        },
        {
            "type": "tool_result",
            "role": "user",
            "content": "已生成图表",
            "data": {
                "tool_use_id": "toolu_chart_1",
                "tool_name": "render_chart",
                "result": {
                    "status": "success",
                    "summary_text": "已生成趋势图",
                    "data_id": "chart_data:v1:abc",
                    "data_ids": ["chart_data:v1:abc"],
                    "visuals": [
                        {"id": "visual_1", "title": "趋势图", "spec": {"large": "payload"}},
                        {"id": "visual_2"},
                    ],
                    "data": [{"large": "row"}],
                    "rows": [{"large": "row"}],
                    "html": "<div>large</div>",
                },
                "is_error": False,
            },
            "timestamp": "2026-06-04T00:00:02",
        },
    ]

    session.load_history_messages(saved_messages)
    messages = session.get_messages_for_llm()
    restored = json.loads(messages[1]["content"][0]["content"])

    assert restored["status"] == "success"
    assert restored["summary_text"] == "已生成趋势图"
    assert restored["data_id"] == "chart_data:v1:abc"
    # LLM 视图中的 visuals 只保留 type/title 描述性字段：内部 id 与图表
    # spec/payload 属于展示产物，交付走 chart_references，不进入模型上下文。
    assert restored["visuals"][0]["title"] == "趋势图"
    assert "spec" not in restored["visuals"][0]
    assert "id" not in restored["visuals"][0]
    assert restored["data"] == [{"large": "row"}]







def test_tool_result_history_minimalization_preserves_refs_and_resume(monkeypatch):
    monkeypatch.setattr(session_memory, "MAX_TOOL_RESULT_JSON_CHARS", 500)

    result = session_memory._prepare_tool_result_for_history({
        "success": True,
        "status": "success",
        "summary": "生成了大结果",
        "data": {"rows": [{"value": "x" * 1000}]},
        "refs": {
            "files": [
                {
                    "path": "/tmp/report.md",
                    "type": "text",
                    "usage": "artifact",
                }
            ]
        },
        "llm_resume": {
            "content_preview": "关键摘要",
            "tool_hint": "Use read_file(path='/tmp/report.md') to reread this file.",
        },
        "data_id": "large:v1:result",
        "report_data_ids": ["report:v1:summary"],
        "source_data_ids": ["raw:v1:source"],
    })

    assert result["tool_result_truncated"] is True
    assert result["refs"]["files"][0]["path"] == "/tmp/report.md"
    assert result["llm_resume"]["tool_hint"] == "Use read_file(path='/tmp/report.md') to reread this file."
    assert "data_id" not in result
    assert "report_data_ids" not in result
    assert "source_data_ids" not in result
    assert "rows" not in json.dumps(result, ensure_ascii=False)


def test_tool_result_history_minimalization_keeps_bounded_data_sample(monkeypatch):
    monkeypatch.setattr(session_memory, "MAX_TOOL_RESULT_JSON_CHARS", 500)

    records = [{"name": f"区县{index}", "aqi": str(20 + index)} for index in range(50)]
    result = session_memory._prepare_tool_result_for_history({
        "success": True,
        "status": "success",
        "summary": "生成了大结果",
        "data": records,
    })

    assert result["tool_result_truncated"] is True
    assert result["data_sampled"] is True
    assert result["data_original_record_count"] == 50
    sampled = result["data"]
    assert 1 <= len(sampled) <= 3
    assert sampled[0]["name"] == "区县0"
    assert sampled[-1]["name"] == "区县49"


def test_tool_result_history_minimalization_skips_oversized_data_sample(monkeypatch):
    monkeypatch.setattr(session_memory, "MAX_TOOL_RESULT_JSON_CHARS", 500)

    result = session_memory._prepare_tool_result_for_history({
        "success": True,
        "status": "success",
        "summary": "生成了大结果",
        "data": [{"blob": "x" * 10_000} for _ in range(50)],
    })

    assert result["tool_result_truncated"] is True
    assert "data" not in result
    assert "data_sampled" not in result


def test_standardized_legacy_tool_result_survives_history_restore_projection(tmp_path):
    standardized = _standardize_tool_result(
        "read_file",
        {
            "success": True,
            "summary": "读取成功",
            "data": {
                "content": "关键正文",
                "path": "/tmp/report.md",
                "rows": [{"large": "payload"}],
            },
            "refs": {
                "files": [
                    {
                        "path": "/tmp/report.md",
                        "type": "text",
                        "usage": "read_file",
                    }
                ]
            },
            "llm_resume": {
                "content_preview": "关键正文",
                "tool_hint": "Use read_file(path='/tmp/report.md') to reread this file.",
            },
            "source_data_ids": ["raw:v1:source"],
        },
        execution_time=0.1,
    )

    runtime_session = SessionMemory(session_id="runtime-projection-source", base_dir=tmp_path)
    runtime_session.add_streaming_tool_results([
        {
            "tool_name": "read_file",
            "tool_use_id": "toolu_read_1",
            "tool_input": {"path": "/tmp/report.md"},
            "result": standardized,
            "is_error": False,
        }
    ])
    display_history = [
        {
            "type": turn.type,
            "role": turn.role,
            "content": "display event",
            "data": turn.data,
            "timestamp": turn.timestamp,
        }
        for turn in runtime_session.conversation_history
    ]

    projected = SessionMemory.project_history_messages_for_llm(
        display_history,
        session_id="runtime-projection-restore",
    )
    restored = json.loads(projected[1]["content"][0]["content"])

    assert restored["refs"]["files"][0]["path"] == "/tmp/report.md"
    assert restored["llm_resume"]["tool_hint"] == "Use read_file(path='/tmp/report.md') to reread this file."
    assert restored["data"]["content"] == "关键正文"


def test_document_artifact_tool_result_survives_history_restore_projection(tmp_path):
    artifact_path = tmp_path / "deck.pptx"
    artifact_path.write_bytes(b"fake pptx bytes")
    result = {
        "success": True,
        "status": "success",
        "summary": "已生成PPT",
        "metadata": {"generator": "execute_python"},
        "data": {
            "file_path": str(artifact_path),
            "project_dir": str(tmp_path / "project"),
        },
        "refs": {
            "files": [
                {
                    "path": str(artifact_path),
                    "type": "document",
                    "format": "pptx",
                    "usage": "artifact",
                }
            ],
            "artifacts": [
                {
                    "type": "document",
                    "kind": "office",
                    "format": "pptx",
                    "file_path": str(artifact_path),
                    "file_name": "deck.pptx",
                }
            ],
        },
        "llm_resume": {
            "artifact_path": str(artifact_path),
            "project_dir": str(tmp_path / "project"),
            "tool_hint": f"Use present_artifact(file_path='{artifact_path}') to preview this artifact.",
        },
    }

    runtime_session = SessionMemory(session_id="artifact-projection-source", base_dir=tmp_path)
    runtime_session.add_streaming_tool_results([
        {
            "tool_name": "execute_python",
            "tool_use_id": "toolu_ppt_1",
            "tool_input": {"title": "deck"},
            "result": result,
            "is_error": False,
        }
    ])
    display_history = [
        {
            "type": turn.type,
            "role": turn.role,
            "content": "display event",
            "data": turn.data,
            "timestamp": turn.timestamp,
        }
        for turn in runtime_session.conversation_history
    ]

    projected = SessionMemory.project_history_messages_for_llm(
        display_history,
        session_id="artifact-projection-restore",
    )
    restored = json.loads(projected[1]["content"][0]["content"])

    assert restored["refs"]["files"][0]["path"] == str(artifact_path)
    assert restored["refs"]["artifacts"][0]["file_path"] == str(artifact_path)
    assert restored["llm_resume"]["artifact_path"] == str(artifact_path)
    assert restored["llm_resume"]["project_dir"] == str(tmp_path / "project")
    assert "present_artifact" in restored["llm_resume"]["tool_hint"]



def test_session_memory_load_history_messages_drops_orphan_tool_protocol_blocks(tmp_path):
    session = SessionMemory(session_id="restore-drop-orphan-tool-test", base_dir=tmp_path)
    saved_messages = [
        {
            "type": "tool_use",
            "role": "assistant",
            "content": "调用工具: missing_result",
            "data": {
                "tool_use_id": "toolu_orphan_use",
                "tool_name": "missing_result",
                "input": {},
            },
            "timestamp": "2026-06-04T00:00:01",
        },
        {
            "type": "tool_result",
            "role": "user",
            "content": "孤儿结果",
            "data": {
                "tool_use_id": "toolu_orphan_result",
                "tool_name": "missing_use",
                "result": {"summary": "orphan"},
                "is_error": False,
            },
            "timestamp": "2026-06-04T00:00:02",
        },
        {
            "type": "tool_use",
            "role": "assistant",
            "content": "调用工具: valid_tool",
            "data": {
                "tool_use_id": "toolu_valid",
                "tool_name": "valid_tool",
                "input": {"x": 1},
            },
            "timestamp": "2026-06-04T00:00:03",
        },
        {
            "type": "tool_result",
            "role": "user",
            "content": "有效结果",
            "data": {
                "tool_use_id": "toolu_valid",
                "tool_name": "valid_tool",
                "result": {"summary": "valid"},
                "is_error": False,
            },
            "timestamp": "2026-06-04T00:00:04",
        },
    ]

    session.load_history_messages(saved_messages)
    messages = session.get_messages_for_llm()

    assert len(messages) == 2
    assert messages[0]["content"][0]["id"] == "toolu_valid"
    assert messages[1]["content"][0]["tool_use_id"] == "toolu_valid"


def test_session_memory_load_history_messages_preserves_native_tool_blocks(tmp_path):
    session = SessionMemory(session_id="restore-native-tool-blocks-test", base_dir=tmp_path)
    saved_messages = [
        {
            "role": "assistant",
            "type": "tool_use",
            "content": [
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "list_directory",
                    "input": {"path": "."},
                }
            ],
            "timestamp": "2026-06-04T00:00:00",
        },
        {
            "role": "user",
            "type": "tool_result",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_1",
                    "content": "{\"summary\":\"ok\"}",
                    "is_error": False,
                }
            ],
            "timestamp": "2026-06-04T00:00:01",
        },
    ]

    session.load_history_messages(saved_messages)
    messages = session.get_messages_for_llm()

    assert messages == [
        {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "list_directory",
                    "input": {"path": "."},
                }
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_1",
                    "content": "{\"summary\":\"ok\"}",
                    "is_error": False,
                }
            ],
        },
    ]


def test_content_to_text_preserves_workflow_findings_and_full_results_pointer():
    workflow_result = json.dumps({
        "tool_use_id": "call_1",
        "tool_name": "run_agent_workflow",
        "result": {
            "status": "success",
            "result": "工作流已完成",
            "data": {
                "workflow_id": "xc-week-1",
                "status": "succeeded",
                "node_results": {
                    "corr": {
                        "task_id": "corr",
                        "target_mode": "expert_analysis",
                        "status": "success",
                        "result_envelope": {
                            "status": "completed",
                            "summary": "相关性分析完成",
                            "findings": [
                                {"statement": "PM2.5 与 CO 相关系数 r=0.62"}
                            ],
                            "data_gaps": ["组分缺测"],
                        },
                        "file_paths": ["backend/backend_data_registry/sessions/child/data/memo.md"],
                    }
                },
                "full_results": {"path": "backend/backend_data_registry/sessions/p/data/workflow_xc-week-1_node_results.json"},
            },
        },
    }, ensure_ascii=False)
    compressor = ContextCompressor(FakeLLMClient())

    rendered = compressor._content_to_text(workflow_result, max_chars=3000)

    assert "full_results_path=backend/backend_data_registry/sessions/p/data/workflow_xc-week-1_node_results.json" in rendered
    assert "r=0.62" in rendered
    assert "memo.md" in rendered
    assert "组分缺测" in rendered
    assert "...[truncated]" not in rendered

    plain_large = json.dumps({"rows": [{"value": "x" * 4000}]}, ensure_ascii=False)
    rendered_plain = compressor._content_to_text(plain_large, max_chars=3000)
    assert rendered_plain.endswith("...[truncated]")


def test_extract_user_anchor_prefers_existing_anchor_over_llm_format_compact_memory():
    compressor = ContextCompressor(FakeLLMClient())
    compact_memory = ContextCompressor.COMPACT_MEMORY_PREFIX + "Goal\n- Previous summary."
    anchor = f"{ContextCompressor.ANCHOR_PREFIX}结合许昌学院站点数据谋划项目"

    extracted = compressor._extract_user_anchor([
        {"role": "user", "content": compact_memory},
        {"role": "user", "content": anchor},
        {"role": "user", "content": "后续补充要求"},
    ])

    assert extracted == [{"type": "user", "role": "user", "content": anchor}]


def test_extract_user_anchor_skips_llm_format_compact_memory_without_type():
    compressor = ContextCompressor(FakeLLMClient())
    compact_memory = ContextCompressor.COMPACT_MEMORY_PREFIX + "Goal\n- Previous summary."

    extracted = compressor._extract_user_anchor([
        {"role": "user", "content": compact_memory},
        {"role": "user", "content": "结合许昌学院站点数据谋划项目"},
    ])

    assert extracted == [{
        "type": "user",
        "role": "user",
        "content": f"{ContextCompressor.ANCHOR_PREFIX}结合许昌学院站点数据谋划项目",
    }]


@pytest.mark.asyncio
async def test_summary_retries_with_larger_token_budget_and_disables_thinking(monkeypatch):
    class RetryingClient(FakeLLMClient):
        def __init__(self):
            super().__init__("<memory>complete</memory>")
            self.responses = [
                {"content": [{"type": "text", "text": "partial response"}], "model": "m", "usage": {"output_tokens": 8192}, "stop_reason": "max_tokens"},
                {"content": [{"type": "text", "text": "<memory>complete</memory>"}], "model": "m", "usage": {"output_tokens": 9000}, "stop_reason": "end_turn"},
            ]

        async def chat_anthropic(self, **kwargs):
            self.calls.append(kwargs)
            return self.responses.pop(0)

    monkeypatch.setattr("app.agent.memory.context_compressor.settings.llm_compact_summary_max_tokens", 8192, raising=False)
    monkeypatch.setattr("app.agent.memory.context_compressor.settings.llm_compact_summary_retry_max_tokens", 16384, raising=False)
    client = RetryingClient()
    compressor = ContextCompressor(client)

    result = await compressor._harness_compact(
        messages_to_compress=_long_history(),
        protected_messages=[],
        anchor_messages=[{"type": "user", "role": "user", "content": "original-task"}],
        original_count=1,
    )

    assert len(client.calls) == 2
    assert [call["max_tokens"] for call in client.calls] == [8192, 16384]
    assert all(call["thinking"] is False for call in client.calls)
    assert result[0]["content"].endswith("complete")


@pytest.mark.asyncio
async def test_compaction_accepts_only_memory_envelope():
    client = FakeLLMClient("We need answer. **目标**\n- leaked preamble")
    compressor = ContextCompressor(client)

    with pytest.raises(ValueError, match="missing <memory> block"):
        await compressor._harness_compact(
            messages_to_compress=_long_history(),
            protected_messages=[],
            anchor_messages=[{"type": "user", "role": "user", "content": "original-task"}],
            original_count=1,
        )


@pytest.mark.asyncio
async def test_compaction_extracts_memory_envelope_and_discards_outside_text():
    client = FakeLLMClient(
        "We need answer.\n<memory>**Goal**\n- Keep the original task.</memory>\ntrailing reasoning"
    )
    compressor = ContextCompressor(client)

    result = await compressor._harness_compact(
        messages_to_compress=_long_history(),
        protected_messages=[],
        anchor_messages=[{"type": "user", "role": "user", "content": "original-task"}],
        original_count=1,
    )

    compact_memory = result[0]
    assert compact_memory["type"] == "compact_memory"
    assert "**Goal**" in compact_memory["content"]
    assert "We need answer" not in compact_memory["content"]
    assert "trailing reasoning" not in compact_memory["content"]


@pytest.mark.asyncio
async def test_compaction_target_counts_summary_anchor_and_retained_history():
    class SmallSummaryClient(FakeLLMClient):
        async def chat_anthropic(self, **kwargs):
            self.calls.append(kwargs)
            return {
                "content": [{"type": "text", "text": "<memory>verified summary</memory>"}],
                "model": "m",
                "usage": {"input_tokens": 1, "output_tokens": 1},
                "stop_reason": "end_turn",
            }

    compressor = ContextCompressor(SmallSummaryClient())
    history = _long_history(result_chars=1200, turns=8)
    anchor = compressor._extract_user_anchor(history)
    result = await compressor.compress(
        history,
        force=True,
        force_reason="budget_regression",
        history_target_tokens=2000,
    )

    assert result[0]["type"] == "compact_memory"
    assert compressor._count_message_tokens(result) <= 2000
    assert compressor._count_message_tokens(anchor) > 0


def test_history_target_tokens_uses_seventy_five_percent():
    from types import SimpleNamespace
    from app.agent.context.context_builder import SimplifiedContextBuilder

    builder = object.__new__(SimplifiedContextBuilder)
    builder.max_context_tokens = 200_000
    builder.compression_threshold = 0.8

    assert builder._history_target_tokens(fixed_tokens=20_000) == 105_000


@pytest.mark.asyncio
async def test_compaction_rebudgets_oldest_retained_round_when_summary_exceeds_reserve(monkeypatch):
    import app.agent.memory.context_compressor as compressor_module

    monkeypatch.setattr(
        compressor_module.token_budget_manager,
        "count_tokens",
        lambda text: max(1, len(text)),
    )

    class LargeSummaryClient(FakeLLMClient):
        async def chat_anthropic(self, **kwargs):
            self.calls.append(kwargs)
            size = 5000 if len(self.calls) == 1 else 5100
            return {
                "content": [{"type": "text", "text": "<memory>" + "S" * size + "</memory>"}],
                "model": "m",
                "usage": {"input_tokens": 1, "output_tokens": 1},
                "stop_reason": "end_turn",
            }

    client = LargeSummaryClient()
    compressor = ContextCompressor(client)
    messages = [{"role": "user", "content": "原始任务"}]
    for index in range(1, 7):
        messages.extend([
            {"role": "assistant", "content": f"answer-{index} " + "A" * 1000},
            {"role": "user", "content": f"question-{index} " + "B" * 1000},
        ])

    target = 11000
    result = await compressor.compress(
        messages,
        force=True,
        force_reason="budget_rebudget",
        history_target_tokens=target,
    )

    assert result[0]["type"] == "compact_memory"
    assert len(client.calls) == 2
    first_markers = set(re.findall(r"(?:answer|question)-\d+", client.calls[0]["messages"][0]["content"]))
    second_markers = set(re.findall(r"(?:answer|question)-\d+", client.calls[1]["messages"][0]["content"]))
    assert second_markers - first_markers
    assert "Previously compressed memory to preserve and refine" in client.calls[1]["messages"][0]["content"]
    assert compressor._count_message_tokens(result) <= target
    assert result[0]["metadata"]["compacted_group_count"] >= 5
