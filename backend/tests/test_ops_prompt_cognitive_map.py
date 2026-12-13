"""ops 模式提示词：流程图/架构图改为委派画板 Agent。

历史背景：create_flowchart_artifact 工具与 cognitive_map_guidance 步骤已于
2026-06-04（27448a54）移除，ops 改为 call_sub_agent(target_mode='board')。
"""

from app.agent.prompts.ops_prompt import build_ops_prompt
from app.agent.prompts.tool_registry import OPS_TOOL_NAMES, OPS_TOOL_ORDER, get_tool_order, get_tools_by_mode


def test_ops_prompt_delegates_diagrams_to_board_agent():
    prompt = build_ops_prompt(
        [
            "ops_audit_fetch_dataset",
            "query_gd_suncere_station_hour_new",
            "query_gd_suncere_station_day_new",
            "execute_postgres_sql_query",
        ]
    )

    assert "target_mode='board'" in prompt
    assert "流程图" in prompt
    assert "create_flowchart_artifact" not in prompt


def test_ops_tool_registry_has_no_removed_flowchart_or_cognitive_map_tools():
    assert "create_flowchart_artifact" not in OPS_TOOL_NAMES
    assert "cognitive_map_guidance" not in OPS_TOOL_NAMES
    assert "call_sub_agent" in OPS_TOOL_NAMES
    assert "cognitive_map_guidance" not in OPS_TOOL_ORDER


def test_ops_mode_exposes_board_delegation_and_python():
    ops_tools = get_tools_by_mode("ops")

    assert "call_sub_agent" in ops_tools
    assert "execute_python" in ops_tools
    assert "create_flowchart_artifact" not in ops_tools


def test_ops_tool_order_places_delegation_before_execute_python():
    ops_order = get_tool_order("ops")

    assert ops_order.index("call_sub_agent") < ops_order.index("execute_python")
