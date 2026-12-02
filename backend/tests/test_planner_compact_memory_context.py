"""Compact memory must enter the LLM request as system context, not as a user turn."""

from app.agent.core.planner import _promote_compact_memory_to_system


def _compact_memory(content: str = "summary-marker"):
    return {
        "role": "user",
        "content": (
            "<compact_memory_context>\n"
            "This is an internal runtime summary from earlier turns, not a user message.\n"
            "</compact_memory_context>\n"
            f"Runtime memory summary from earlier turns.\n\n{content}"
        ),
    }


def test_promotes_compact_memory_to_system_layer_and_keeps_original_task():
    anchor = {"role": "user", "content": "[压缩保留的原始任务锚点]\n结合许昌学院站点数据谋划项目"}
    compact = _compact_memory()
    tool_result = {"role": "user", "content": [{"type": "tool_result", "content": "{}"}]}

    system_prompt, history = _promote_compact_memory_to_system(
        "base-system",
        [compact, anchor, tool_result],
    )

    assert system_prompt.startswith("base-system")
    assert '<context_layer name="history_summary" priority="9">' in system_prompt
    assert "summary-marker" in system_prompt
    assert compact not in history
    assert history == [anchor, tool_result]


def test_promotes_compact_memory_into_system_block_list():
    compact = _compact_memory()
    anchor = {"role": "user", "content": "original-task"}

    system_prompt, history = _promote_compact_memory_to_system(
        [{"type": "text", "text": "base-system"}],
        [anchor, compact],
    )

    assert isinstance(system_prompt, list)
    assert system_prompt[0] == {"type": "text", "text": "base-system"}
    assert '<context_layer name="history_summary" priority="9">' in system_prompt[-1]["text"]
    assert history == [anchor]


def test_no_compact_memory_keeps_request_unchanged():
    anchor = {"role": "user", "content": "original-task"}
    history = [anchor]

    system_prompt, promoted_history = _promote_compact_memory_to_system("base-system", history)

    assert system_prompt == "base-system"
    assert promoted_history is history
