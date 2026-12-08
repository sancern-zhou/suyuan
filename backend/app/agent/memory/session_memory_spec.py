import json

from app.agent.memory.session_memory import SessionMemory


def test_history_projection_restores_paired_display_tool_events():
    messages = [
        {"type": "user", "content": "USER_MESSAGE_1", "timestamp": "2026-07-08T18:12:00"},
        {
            "type": "tool_use",
            "content": "调用工具: wait_task",
            "timestamp": "2026-07-08T18:12:01",
            "data": {
                "tool_use_id": "call_wait",
                "tool_name": "wait_task",
                "input": {"task_id": "spawn_task_1"},
            },
        },
        {
            "type": "tool_result",
            "content": "TOOL_RESULT_DISPLAY_1",
            "timestamp": "2026-07-08T18:12:02",
            "data": {
                "tool_use_id": "call_wait",
                "tool_name": "wait_task",
                "result": {"status": "failed", "error": "boom"},
            },
        },
        {"type": "final", "content": "ASSISTANT_MESSAGE_1", "timestamp": "2026-07-08T18:12:03"},
    ]

    projected = SessionMemory.project_history_messages_for_llm(messages)

    assert projected[0] == {"role": "user", "content": "USER_MESSAGE_1"}
    assert projected[1]["role"] == "assistant"
    assert projected[1]["content"] == [{
        "type": "tool_use",
        "id": "call_wait",
        "name": "wait_task",
        "input": {"task_id": "spawn_task_1"},
    }]
    assert projected[2]["role"] == "user"
    assert projected[2]["content"][0]["type"] == "tool_result"
    assert projected[2]["content"][0]["tool_use_id"] == "call_wait"
    assert '"error": "boom"' in projected[2]["content"][0]["content"]
    assert projected[3] == {"role": "assistant", "content": "ASSISTANT_MESSAGE_1"}


def test_history_projection_bounds_long_tool_result_without_dropping_pair():
    messages = [
        {"type": "tool_use", "content": "调用工具", "data": {
            "tool_use_id": "call_long", "tool_name": "read_file", "input": {"path": "large.txt"},
        }},
        {"type": "tool_result", "content": "读取完成", "data": {
            "tool_use_id": "call_long", "tool_name": "read_file",
            "result": {"success": True, "content": "x" * 100_000, "file_path": "large.txt"},
        }},
    ]

    projected = SessionMemory.project_history_messages_for_llm(messages)

    assert len(projected) == 2
    assert projected[0]["content"][0]["id"] == "call_long"
    result_block = projected[1]["content"][0]
    assert result_block["tool_use_id"] == "call_long"
    assert len(result_block["content"]) < 21_000
    assert "tool_result_truncated" in result_block["content"]


def test_history_projection_keeps_real_references_for_stale_result_reread():
    session = SessionMemory(
        session_id="stale-reference-projection",
        use_llm_compression=False,
    )
    original = {
        "success": True,
        "summary": "已导出完整空气质量明细",
        "file_path": "backend_data_registry/sessions/run-1/data/air.csv",
        "file_paths": [
            "backend_data_registry/sessions/run-1/data/air.csv",
            "backend_data_registry/sessions/run-1/data/summary.xlsx",
        ],
        "data": {"data_id": "air_quality:v1:real-data-id"},
        "metadata": {
            "resource_id": "a" * 32,
            "resource_ids": ["a" * 32, "b" * 32],
            "file_path": "backend_data_registry/sessions/run-1/data/metadata.csv",
        },
        # A display-only reference must not become an asserted readable input.
        "refs": {
            "visuals": [{"id": "display-id", "file_path": "/tmp/chart.png"}],
            "files": [{"path": "backend_data_registry/sessions/run-1/data/ref.csv"}],
            "data": [{"data_id": "air_quality:v1:secondary-id"}],
        },
        "content": "原文" * 10_000,
    }
    session.add_user_message("第一轮：导出空气质量明细")
    session.add_streaming_tool_results([{
        "tool_name": "export_data",
        "tool_use_id": "call_export",
        "tool_input": {"query": "air"},
        "result": original,
        "is_error": False,
    }])
    session.add_assistant_message("已导出。")
    session.add_user_message("第二轮：请读取上一轮导出的完整明细并核对")

    result_messages = [
        message
        for message in session.get_messages_for_llm()
        if isinstance(message.get("content"), list)
        and any(block.get("type") == "tool_result" for block in message["content"])
    ]
    result_block = next(
        block for block in result_messages[0]["content"] if block.get("type") == "tool_result"
    )
    stub = json.loads(result_block["content"])

    assert stub["tool_result_truncated"] is True
    assert stub["file_path"] == original["file_path"]
    assert stub["file_paths"] == original["file_paths"] + [
        original["metadata"]["file_path"],
        original["refs"]["files"][0]["path"],
    ]
    assert stub["data_id"] == "air_quality:v1:real-data-id"
    assert stub["data_ids"] == ["air_quality:v1:real-data-id", "air_quality:v1:secondary-id"]
    assert stub["resource_id"] == "a" * 32
    assert stub["resource_ids"] == ["a" * 32, "b" * 32]
    assert "/tmp/chart.png" not in result_block["content"]
    assert "read_file" in stub["note"] and "load_data" in stub["note"]
    assert "read_session_resource" in stub["note"]
    assert "当前模式提供了对应资产读取能力" in stub["note"]
    assert "不要猜路径、资源 ID" in stub["note"]
    assert original["content"] not in result_block["content"]


def test_history_projection_does_not_invent_references_when_missing():
    stub = json.loads(SessionMemory._result_stub(json.dumps({
        "summary": "已完成计算", "data": {"output": "value=42"},
    }, ensure_ascii=False)))

    assert "file_path" not in stub
    assert "file_paths" not in stub
    assert "data_id" not in stub
    assert "resource_id" not in stub
    assert "不要猜路径、资源 ID" in stub["note"]


def test_84_persisted_rows_restore_every_valid_tool_exchange():
    messages = [{"type": "user", "content": "开始任务"}]
    messages.extend(
        {"type": "thought", "content": f"过程 {index}"}
        for index in range(14)
    )
    for index in range(32):
        tool_use_id = f"call_{index}"
        messages.extend([
            {"type": "tool_use", "content": "调用工具", "data": {
                "tool_use_id": tool_use_id,
                "tool_name": "read_file",
                "input": {"path": f"file_{index}.txt"},
            }},
            {"type": "tool_result", "content": "读取完成", "data": {
                "tool_use_id": tool_use_id,
                "tool_name": "read_file",
                "result": {"success": True, "summary": f"result {index}"},
            }},
        ])
    messages.extend([
        {"type": "tool_result", "content": "孤立结果", "data": {
            "tool_use_id": "orphan", "result": {"success": True},
        }},
        {"type": "final", "content": "阶段一完成"},
        {"type": "final", "content": "阶段二完成"},
        {"type": "final", "content": "任务完成"},
        {"type": "user", "content": "继续"},
    ])
    assert len(messages) == 84

    projected = SessionMemory.project_history_messages_for_llm(messages)

    tool_use_ids = {
        block["id"]
        for message in projected
        for block in message.get("content", [])
        if isinstance(message.get("content"), list) and block.get("type") == "tool_use"
    }
    tool_result_ids = {
        block["tool_use_id"]
        for message in projected
        for block in message.get("content", [])
        if isinstance(message.get("content"), list) and block.get("type") == "tool_result"
    }
    assert tool_use_ids == {f"call_{index}" for index in range(32)}
    assert tool_result_ids == tool_use_ids
    assert "orphan" not in tool_result_ids
    assert all("过程 " not in str(message) for message in projected)
