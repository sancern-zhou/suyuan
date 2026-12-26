import json

import pytest

from app.services.chat_completions_adapter import (
    ChatCompletionsStreamAdapter,
    EmptyCompletionError,
    ToolCallArgumentsError,
    convert_anthropic_messages_to_chat,
    convert_anthropic_tools_to_chat,
    convert_chat_response_to_anthropic,
    map_finish_reason,
)
from app.services.llm_service import LLMService


def test_convert_anthropic_tools_to_chat_tools():
    tools = [
        {
            "name": "query_weather",
            "description": "Query weather data",
            "input_schema": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
            },
        }
    ]

    assert convert_anthropic_tools_to_chat(tools) == [
        {
            "type": "function",
            "function": {
                "name": "query_weather",
                "description": "Query weather data",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                },
            },
        }
    ]


def test_convert_anthropic_messages_to_chat_flattens_system_blocks():
    system = [
        {
            "type": "text",
            "text": "<context_layer name=\"platform_policy\">规则</context_layer>",
            "_suyuan_cache_checkpoint": True,
        },
        {"type": "text", "text": "<context_layer name=\"mode_policy\">模式</context_layer>"},
    ]

    converted = convert_anthropic_messages_to_chat([], system=system)

    assert converted == [
        {
            "role": "system",
            "content": (
                "<context_layer name=\"platform_policy\">规则</context_layer>\n\n"
                "<context_layer name=\"mode_policy\">模式</context_layer>"
            ),
        }
    ]
    serialized = str(converted)
    assert "_suyuan_cache_checkpoint" not in serialized
    assert "cache_control" not in serialized


def test_convert_anthropic_messages_to_chat_messages_with_tool_chain():
    messages = [
        {"role": "user", "content": [{"type": "text", "text": "查广州天气"}]},
        {
            "role": "assistant",
            "content": [
                {"type": "thinking", "thinking": "Need weather lookup"},
                {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "query_weather",
                    "input": {"city": "广州"},
                },
            ],
        },
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_1",
                    "content": "晴，28度",
                }
            ],
        },
    ]

    converted = convert_anthropic_messages_to_chat(messages, system="你是助手")

    assert converted == [
        {"role": "system", "content": "你是助手"},
        {"role": "user", "content": "查广州天气"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "toolu_1",
                    "type": "function",
                    "function": {
                        "name": "query_weather",
                        "arguments": '{"city":"广州"}',
                    },
                }
            ],
            "reasoning_content": "Need weather lookup",
        },
        {"role": "tool", "tool_call_id": "toolu_1", "content": "晴，28度"},
    ]


def test_convert_anthropic_messages_replays_reasoning_content_on_assistant_turns():
    messages = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "plain answer"},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "with thinking"},
                {"type": "thinking", "thinking": "step one"},
                {"type": "thinking", "thinking": "step two"},
                {
                    "type": "tool_use",
                    "id": "toolu_2",
                    "name": "foo",
                    "input": {},
                },
            ],
        },
    ]

    converted = convert_anthropic_messages_to_chat(messages)

    assert converted[1] == {
        "role": "assistant",
        "content": "plain answer",
        "reasoning_content": "",
    }
    assert converted[2]["reasoning_content"] == "step one\nstep two"
    assert converted[2]["tool_calls"][0]["id"] == "toolu_2"


def test_convert_anthropic_messages_to_chat_preserves_image_url_blocks():
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "描述这张图片"},
                {
                    "type": "image",
                    "source": {
                        "type": "url",
                        "url": "https://example.com/image.jpg",
                    },
                },
            ],
        }
    ]

    converted = convert_anthropic_messages_to_chat(messages)

    assert converted == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "描述这张图片"},
                {
                    "type": "image_url",
                    "image_url": {"url": "https://example.com/image.jpg"},
                },
            ],
        }
    ]


def test_convert_anthropic_messages_to_chat_drops_empty_base64_image_block():
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "描述这张图片"},
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": "",
                    },
                },
            ],
        }
    ]

    converted = convert_anthropic_messages_to_chat(messages)

    assert converted == [{"role": "user", "content": "描述这张图片"}]


def test_chat_completions_payload_includes_explicit_false_stream():
    service = object.__new__(LLMService)
    service.provider = "openai"
    service.model = "gpt-4.1-mini"

    payload = service._build_chat_completions_payload(
        messages=[{"role": "user", "content": "你好"}],
        tools=None,
        max_tokens=None,
        temperature=0.3,
        system=None,
        stream=False,
    )

    assert payload["stream"] is False
    assert "enable_thinking" not in payload


def test_get_request_config_normalizes_trailing_slash_base_url():
    service = object.__new__(LLMService)
    service.provider = "agnes"
    service.model = "agnes-2.0-flash"
    service.base_url = "https://example.test/v1/"
    service.api_key = "test-key"

    url, headers = service._get_request_config()

    assert url == "https://example.test/v1/chat/completions"
    assert headers["Authorization"] == "Bearer test-key"


def test_convert_chat_response_to_anthropic_content_blocks():
    response = {
        "model": "DeepSeek-V4-Flash",
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "reasoning_content": "Need data",
                    "content": "我来查询。",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "query_weather",
                                "arguments": '{"city":"广州"}',
                            },
                        }
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 8},
    }

    result = convert_chat_response_to_anthropic(response)

    assert result == {
        "content": [
            {"type": "thinking", "thinking": "Need data"},
            {"type": "text", "text": "我来查询。"},
            {
                "type": "tool_use",
                "id": "call_1",
                "name": "query_weather",
                "input": {"city": "广州"},
            },
        ],
        "model": "DeepSeek-V4-Flash",
        "usage": {"input_tokens": 12, "output_tokens": 8},
        "stop_reason": "tool_use",
    }
    assert result["content"][0].type == "thinking"
    assert result["content"][0].thinking == "Need data"
    assert result["content"][2].type == "tool_use"
    assert result["content"][2].input == {"city": "广州"}


@pytest.mark.parametrize(
    ("finish_reason", "expected"),
    [
        ("tool_calls", "tool_use"),
        ("stop", "end_turn"),
        ("length", "max_tokens"),
        ("content_filter", "stop_sequence"),
        (None, None),
    ],
)
def test_map_finish_reason(finish_reason, expected):
    assert map_finish_reason(finish_reason) == expected


def test_stream_adapter_converts_reasoning_text_and_tool_call_events():
    adapter = ChatCompletionsStreamAdapter(model="DeepSeek-V4-Flash")
    chunks = [
        {"choices": [{"delta": {"reasoning_content": "Need"}}]},
        {"choices": [{"delta": {"reasoning_content": " data"}}]},
        {"choices": [{"delta": {"content": "查询中"}}]},
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "query_weather",
                                    "arguments": '{"city"',
                                },
                            }
                        ]
                    }
                }
            ]
        },
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "function": {
                                    "arguments": ':"广州"}',
                                },
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ],
            "usage": {"prompt_tokens": 20, "completion_tokens": 10},
        },
    ]

    events = []
    for chunk in chunks:
        events.extend(adapter.feed_chunk(chunk))
    events.extend(adapter.finish())

    assert events[0]["type"] == "message_start"
    assert events[1] == {
        "type": "content_block_start",
        "data": {"index": 0, "block": {"type": "thinking", "thinking": ""}},
    }
    assert events[1]["data"]["block"].type == "thinking"
    assert events[2] == {
        "type": "content_block_delta",
        "data": {"index": 0, "delta": {"type": "thinking_delta", "thinking": "Need"}},
    }
    assert events[2]["data"]["delta"].type == "thinking_delta"
    assert events[2]["data"]["delta"].thinking == "Need"
    assert any(
        event == {
            "type": "content_block_start",
            "data": {
                "index": 2,
                "block": {
                    "type": "tool_use",
                    "id": "call_1",
                    "name": "query_weather",
                    "input": {"city": "广州"},
                },
            },
        }
        for event in events
    )
    assert events[-2] == {
        "type": "message_delta",
        "data": {
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 20, "output_tokens": 10},
        },
    }
    assert events[-1] == {"type": "message_stop", "data": {}}


def test_chat_usage_preserves_missing_fields_and_explicit_cache_zero():
    reply = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
    assert convert_chat_response_to_anthropic(reply)["usage"] == {}
    reply["usage"] = {"prompt_tokens": 3, "prompt_tokens_details": {"cached_tokens": 0}}
    assert convert_chat_response_to_anthropic(reply)["usage"] == {"input_tokens": 3, "cache_read_input_tokens": 0}

    adapter = ChatCompletionsStreamAdapter(model="fixture")
    adapter.feed_chunk({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}],
                        "usage": reply["usage"]})
    assert adapter.finish()[-2]["data"]["usage"] == {"input_tokens": 3, "cache_read_input_tokens": 0}


def test_stream_adapter_waits_for_tool_call_finish_before_emitting_tool_use():
    adapter = ChatCompletionsStreamAdapter(model="agnes-2.0-flash")

    first_events = adapter.feed_chunk(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
                                    "arguments": '{"path"',
                                },
                            }
                        ]
                    }
                }
            ]
        }
    )

    assert all(event["type"] != "content_block_start" for event in first_events)

    adapter.feed_chunk(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "function": {
                                    "arguments": ':"backend/AGENTS.md"}',
                                },
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        }
    )

    events = adapter.finish()

    assert any(
        event == {
            "type": "content_block_start",
            "data": {
                "index": 0,
                "block": {
                    "type": "tool_use",
                    "id": "call_1",
                    "name": "read_file",
                    "input": {"path": "backend/AGENTS.md"},
                },
            },
        }
        for event in events
    )


def test_stream_adapter_does_not_treat_pseudo_tool_markup_as_tool_call():
    adapter = ChatCompletionsStreamAdapter(model="glm-4.7")

    events = []
    events.extend(
        adapter.feed_chunk(
            {
                "choices": [
                    {
                        "delta": {
                            "reasoning_content": (
                                "create_business_chart</arg_value>"
                                "<arg_key>chart_type</arg_key>"
                            )
                        },
                    }
                ]
            }
        )
    )
    events.extend(
        adapter.feed_chunk(
            {
                "choices": [
                    {
                        "delta": {"content": "<tool_call>{bad}</tool_call>"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 4},
            }
        )
    )
    events.extend(adapter.finish())

    block_starts = [
        event["data"]["block"].type
        for event in events
        if event["type"] == "content_block_start"
    ]
    assert block_starts == ["thinking", "text"]
    assert all(block_type != "tool_use" for block_type in block_starts)
    assert events[-2]["data"]["stop_reason"] == "end_turn"


def test_stream_adapter_raises_when_tool_call_arguments_remain_malformed_at_finish():
    adapter = ChatCompletionsStreamAdapter(model="glm-4.7")

    adapter.feed_chunk(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_bad",
                                "type": "function",
                                "function": {
                                    "name": "create_business_chart",
                                    "arguments": "{",
                                },
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        }
    )

    with pytest.raises(ToolCallArgumentsError) as exc_info:
        adapter.finish()

    assert exc_info.value.tool_name == "create_business_chart"
    assert exc_info.value.tool_call_id == "call_bad"


def _feed_single_tool_call(adapter, *, name: str, arguments: str) -> None:
    adapter.feed_chunk(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_salvage",
                                "type": "function",
                                "function": {"name": name, "arguments": arguments},
                            }
                        ]
                    },
                    "finish_reason": "tool_calls",
                }
            ]
        }
    )


def test_stream_adapter_salvages_raw_control_chars_in_tool_arguments():
    """字符串字面量内的裸换行不再报废整轮流式响应（r3 版 DAG 编排事故类）。

    模型流式输出超长工具参数时偶尔漏转义换行；JSON 源文本中裸控制字符
    任何位置都非法，替换为空格后 token 间空白语义不变、字符串内容轻微
    改写——两者都优于整次调用报废。
    """
    adapter = ChatCompletionsStreamAdapter(model="glm-4.7")
    raw = '{"workflow": {"workflow_id": "r4", "nodes": [' \
          '{"task_id": "a", "goal": "第一行\n第二行"}]}, "max_concurrency": 4}'
    assert "\n" in raw  # 裸换行确实在参数串里

    _feed_single_tool_call(adapter, name="run_agent_workflow", arguments=raw)
    events = adapter.finish()

    tool_use = [
        event for event in events
        if event.get("type") == "content_block_start"
        and event["data"]["block"].get("type") == "tool_use"
    ]
    assert tool_use, "抢救成功必须产出 tool_use 块"
    parsed = tool_use[0]["data"]["block"]["input"]
    assert parsed["workflow"]["workflow_id"] == "r4"
    assert parsed["workflow"]["nodes"][0]["goal"] == "第一行 第二行"


def test_stream_adapter_salvages_unescaped_inner_quotes_in_tool_arguments():
    """串内未转义的英文引号不再报废整轮调用（2026-12-26 江苏智能事件研判丢结论事故类）。

    模型在中文自由文本里直接写 ``记"—"一致``；串内引号后面不是结构字符，按内容转义。
    收尾引号与键的引号不受影响，内容里的引号原样保留。
    """
    adapter = ChatCompletionsStreamAdapter(model="glm-4.7")
    raw = ('{"alarm": "告警与数据：AQI记"—"一致，无缺报。", "checks": '
           '[{"basis": "均为"—"，与报警文本一致。"}, {"basis": "转义\\"与未转义"引号"}], "actions": ["补做零点校准"]}')
    with pytest.raises(json.JSONDecodeError):
        json.loads(raw)

    _feed_single_tool_call(adapter, name="jiangsu_submit_smart_event_judgment", arguments=raw)
    events = adapter.finish()

    tool_use = [
        event for event in events
        if event.get("type") == "content_block_start"
        and event["data"]["block"].get("type") == "tool_use"
    ]
    assert tool_use, "抢救成功必须产出 tool_use 块"
    parsed = tool_use[0]["data"]["block"]["input"]
    assert parsed["alarm"] == '告警与数据：AQI记"—"一致，无缺报。'
    assert parsed["checks"][0]["basis"] == '均为"—"，与报警文本一致。'
    assert parsed["checks"][1]["basis"] == '转义"与未转义"引号'
    assert parsed["actions"] == ["补做零点校准"]


def test_inner_quote_salvage_gives_up_when_structure_is_truly_broken():
    """引号后面紧跟英文逗号的串内引号分不清收尾，抢救不出合法 JSON 就照常报错。"""
    from app.services.chat_completions_adapter import _parse_arguments

    with pytest.raises(ToolCallArgumentsError):
        _parse_arguments('{"basis": "他说"好",然后离开", "name": "核验"}', tool_name="x")


def test_stream_adapter_keeps_escaped_newlines_untouched():
    """合法的 \\n 转义序列不参与抢救，内容保持原样。"""
    adapter = ChatCompletionsStreamAdapter(model="glm-4.7")
    raw = '{"goal": "第一行\\n第二行"}'

    _feed_single_tool_call(adapter, name="run_agent_workflow", arguments=raw)
    events = adapter.finish()

    tool_use = [
        event for event in events
        if event.get("type") == "content_block_start"
        and event["data"]["block"].get("type") == "tool_use"
    ]
    assert tool_use[0]["data"]["block"]["input"]["goal"] == "第一行\n第二行"


def test_tool_call_arguments_error_message_is_truncated():
    """畸形参数全文不再整体进报错信息（曾把上万字 DAG 全文打进日志与反馈）。"""
    raw = '{"goal": "' + "超长" * 5000 + '"'

    with pytest.raises(ToolCallArgumentsError) as exc_info:
        from app.services.chat_completions_adapter import _parse_arguments

        _parse_arguments(raw, tool_name="run_agent_workflow")

    assert len(str(exc_info.value)) < 2500
    assert len(exc_info.value.raw) > 2000  # raw 属性保留全文供调试


def test_stream_adapter_raises_on_empty_stream_instead_of_completing_blank():
    """上游只回 role/空 delta 就收流时必须抛错，而不是产出空回答。

    2026-11-13 事故：23 个工具 + 46k prompt tokens 时网关在 tool_call 参数
    中途截断流，adapter 静默丢弃残缺参数，planner 看到零内容块，最终以空
    回答 complete。
    """
    adapter = ChatCompletionsStreamAdapter(model="MDDEEPSEEK")

    adapter.feed_chunk({"choices": [{"delta": {"role": "assistant", "content": ""}}]})
    adapter.feed_chunk({"choices": [{"delta": {}}]})
    adapter.feed_chunk({"choices": [{"delta": {}}]})

    with pytest.raises(EmptyCompletionError):
        adapter.finish()


def test_stream_adapter_raises_on_thinking_only_truncated_stream():
    """只有 thinking、没有正文、且无 finish_reason 时必须抛错。

    2026-12-10 广东运维月报事故：DeepSeek 思考写完、正文还没开始生成时网关
    掐流，流里只剩一个 thinking block。planner 把它当正文回复，用户看到的是
    英文内心独白（"Now, before building, I need clarity..."）。
    """
    adapter = ChatCompletionsStreamAdapter(model="deepseek-v4.1-flash")

    adapter.feed_chunk({"choices": [{"delta": {"reasoning_content": "Let me think"}}]})
    adapter.feed_chunk({"choices": [{"delta": {}}]})

    with pytest.raises(EmptyCompletionError):
        adapter.finish()


def test_stream_adapter_keeps_thinking_only_output_with_finish_reason():
    """只有 thinking 但上游给了 finish_reason 时不算截断，保持原行为。"""
    adapter = ChatCompletionsStreamAdapter(model="deepseek-v4.1-flash")

    opened = adapter.feed_chunk({"choices": [{"delta": {"reasoning_content": "answer"}}]})
    adapter.feed_chunk({"choices": [{"delta": {}, "finish_reason": "stop"}]})
    events = adapter.finish()

    assert opened[1]["data"]["block"].type == "thinking"
    assert events[-1] == {"type": "message_stop", "data": {}}


def test_convert_chat_response_rejects_thinking_only_without_finish_reason():
    """非流式同一形态同样不能当成功返回。"""
    reply = {"choices": [{"message": {"reasoning_content": "thinking"}, "finish_reason": None}]}

    with pytest.raises(EmptyCompletionError):
        convert_chat_response_to_anthropic(reply)


def test_stream_adapter_raises_on_truncated_tool_arguments_at_finish():
    """参数被截断且无 finish_reason 时也必须抛错，不能静默丢弃该 tool_call。"""
    adapter = ChatCompletionsStreamAdapter(model="MDDEEPSEEK")

    adapter.feed_chunk(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_cut",
                                "function": {
                                    "name": "execute_echarts_python",
                                    "arguments": '{"code": "',
                                },
                            }
                        ]
                    }
                }
            ]
        }
    )

    with pytest.raises(ToolCallArgumentsError) as exc_info:
        adapter.finish()

    # 无 finish_reason 收流即上游掐流，必须是可自愈的 truncated，而非畸形 JSON。
    assert exc_info.value.truncated is True


def test_stream_adapter_marks_malformed_arguments_without_truncation():
    """有 finish_reason 的畸形参数是模型自身问题，不应被标为可自愈截断。"""
    adapter = ChatCompletionsStreamAdapter(model="MDDEEPSEEK")

    adapter.feed_chunk(
        {
            "choices": [
                {
                    "delta": {
                        "tool_calls": [
                            {
                                "index": 0,
                                "id": "call_bad",
                                "function": {
                                    "name": "execute_python",
                                    "arguments": '{"code": ',
                                },
                            }
                        ]
                    }
                }
            ]
        }
    )
    adapter.feed_chunk({"choices": [{"delta": {}, "finish_reason": "tool_calls"}]})

    with pytest.raises(ToolCallArgumentsError) as exc_info:
        adapter.finish()

    assert exc_info.value.truncated is False
