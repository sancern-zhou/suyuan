import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.tool_registry import get_tools_by_mode
from app.tools.agent_tools.call_sub_agent import CallSubAgentTool
from app.tools.social.spawn.tool import SpawnTool


def test_ops_mode_is_reachable_from_the_delegation_tool():
    """运维能力经委派工具到达；提示词只写执行方式判断，不写逐场景路由。"""
    prompt = build_react_system_prompt("assistant")

    assert "target_mode" not in prompt
    schema = CallSubAgentTool().get_function_schema()
    target = schema["parameters"]["properties"]["target_mode"]
    assert "ops" in target["enum"]
    assert "运维" in target["description"]


def test_ops_mode_is_reachable_from_assistant_and_social_tools():
    assistant_tools = get_tools_by_mode("assistant")
    social_tools = get_tools_by_mode("assistant")
    ops_tools = get_tools_by_mode("ops")

    assert "call_sub_agent" in assistant_tools
    assert "call_sub_agent" in social_tools
    assert "spawn" in social_tools  # Web 顶层助手在运行时单独隐藏，社交端保留。
    # 运维模式不再暴露 SQL 取数，改走 ops_audit_fetch_dataset/ops_audit_inspect
    sql_tools = {"execute_postgres_sql_query"}
    assert sql_tools.isdisjoint(ops_tools)
    assert sql_tools.isdisjoint(assistant_tools)
    assert sql_tools.isdisjoint(social_tools)
    assert "ops_audit_fetch_dataset" in ops_tools
    assert "ops_audit_inspect" in ops_tools

    call_schema = CallSubAgentTool().get_function_schema()
    target_modes = call_schema["parameters"]["properties"]["target_mode"]["enum"]
    assert "ops" in target_modes

    spawn_schema = SpawnTool().get_function_schema()
    spawn_modes = spawn_schema["parameters"]["properties"]["manual_mode"]["enum"]
    assert "ops" in spawn_modes
