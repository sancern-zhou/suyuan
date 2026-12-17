from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.api.agent import (
    AgentAnalyzeRequest,
    AgentQueryRequest,
    multi_expert_agent_instance,
    board_agent_instance,
    ppt_agent_instance,
    merge_board_execution_context,
    select_agent_instance,
)


def test_ppt_mode_uses_its_own_agent_instance():
    ppt_agent = select_agent_instance(SimpleNamespace(mode="ppt"))

    assert ppt_agent is ppt_agent_instance
    assert ppt_agent is not board_agent_instance
    assert ppt_agent is not multi_expert_agent_instance


def test_failed_board_execution_is_preserved_for_the_next_turn():
    context = {"current_xml": "<mxfile/>", "version": 3}
    result = {
        "success": False,
        "data": {
            "error_code": "operation_cell_id_required",
            "operation_index": 1,
            "field": "cell_id",
            "retryable": True,
        },
        "metadata": {"tool_name": "create_drawio_board"},
    }

    merged = merge_board_execution_context(
        context,
        result,
    )

    assert merged["current_xml"] == "<mxfile/>"
    assert merged["last_execution"]["success"] is False
    assert merged["last_execution"]["error_code"] == "operation_cell_id_required"
    assert merged["last_execution"]["operation_index"] == 1
    assert "last_run_contract" not in merged


def test_simple_query_routes_to_the_multi_expert_instance():
    query = AgentQueryRequest(query="hello")
    assert select_agent_instance(query) is multi_expert_agent_instance


def test_board_and_ppt_modes_use_dedicated_instances():
    for mode, expected in [("board", board_agent_instance), ("ppt", ppt_agent_instance)]:
        request = SimpleNamespace(mode=mode)
        assert select_agent_instance(request) is expected


def test_legacy_assistant_mode_field_is_gone():
    """流式请求禁止额外字段（旧 assistant_mode 422 拒绝）；简单查询忽略并按 mode 路由。"""
    base_payload = {"query": "hello", "skill_ids": [], "context_refs": []}
    for legacy in (
        "meteorology-expert",
        "data-visualization-expert",
        "report-generation-expert",
        "template-report-expert",
    ):
        with pytest.raises(ValidationError) as excinfo:
            AgentAnalyzeRequest.model_validate({**base_payload, "assistant_mode": legacy})
        assert "assistant_mode" in str(excinfo.value)

        query = AgentQueryRequest.model_validate({"query": "hello", "assistant_mode": legacy})
        assert not hasattr(query, "assistant_mode")
        assert select_agent_instance(query) is multi_expert_agent_instance
