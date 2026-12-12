"""DAG 节点执行与单次委派的边界通道区分（回归守护）。

call_sub_agent 既承载助手单次委派直调，也被 run_agent_workflow 内部复用为
节点执行器。assistant_sub_agent_modes 单次委派白名单只应约束前者；DAG 叶
节点按 workflow 通道校验（与顶层提交校验同一集合），否则收敛型部署的
gd_ops/office 叶节点提交层放行、执行层被拒，DAG 白跑后秒失败
（2026-12-07 莲花山管路清洗查询中助手 DAG 连续 3 次如此失败）。
"""

from types import SimpleNamespace

import pytest

import app.tools.agent_tools.call_sub_agent as call_sub_agent_module
from app.tools.agent_tools.call_sub_agent import CallSubAgentTool


def _assistant_context() -> SimpleNamespace:
    return SimpleNamespace(runtime_mode="assistant", runtime_metadata={})


@pytest.mark.asyncio
async def test_workflow_node_execution_uses_workflow_channel(monkeypatch):
    captured = {}

    def fake_delegation_error(parent_mode, target_modes, *, channel="workflow"):
        captured["parent_mode"] = parent_mode
        captured["target_modes"] = list(target_modes)
        captured["channel"] = channel
        # 返回拒绝串让执行在校验处立即返回，不触达会话创建与模型调用
        return "boundary-stop"

    monkeypatch.setattr(call_sub_agent_module, "delegation_error", fake_delegation_error)
    tool = CallSubAgentTool.__new__(CallSubAgentTool)

    node_result = await tool._execute_foreground(
        context=_assistant_context(),
        target_mode="gd_ops_data_workorder",
        goal="查维护记录",
        _workflow_node=True,
    )
    assert captured == {
        "parent_mode": "assistant",
        "target_modes": ["gd_ops_data_workorder"],
        "channel": "workflow",
    }
    assert "boundary-stop" in str(node_result["result"])

    direct_result = await tool._execute_foreground(
        context=_assistant_context(),
        target_mode="office",
        goal="整理文档",
    )
    assert captured["channel"] == "sub_agent"
    assert "boundary-stop" in str(direct_result["result"])
