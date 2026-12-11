import asyncio
from types import SimpleNamespace

from app.agent.memory.agent_case_library import AgentCaseLibrary
from app.agent.memory.memory_paths import MemoryScope
from app.tools.utility import agent_case_library_tool as tool_module


def test_agent_case_library_records_and_searches_agent_authored_cases(tmp_path, monkeypatch):
    libraries = {}

    def library_for(mode):
        return libraries.setdefault(mode, AgentCaseLibrary(mode, base_dir=tmp_path / mode))

    monkeypatch.setattr(tool_module, "AgentCaseLibrary", library_for)
    # 不带记忆的运行（如定时任务）：目标模式取运行模式。
    context = SimpleNamespace(runtime_mode="ops")
    tool = tool_module.AgentCaseLibraryTool()

    result = asyncio.run(tool.execute(
        action="record",
        scenario="ops_work_order_audit",
        title="METONE无采样管温度检查项",
        user_feedback="用户确认排除",
        lesson="同型号且表单字段不适用时不要列入正式问题清单",
        tags=["METONE", "字段不适用"],
        context=context,
    ))
    matches = asyncio.run(tool.execute(
        action="search",
        scenario="ops_work_order_audit",
        query="METONE",
        context=context,
    ))

    assert result["success"] is True
    assert result["mode"] == "ops"
    assert matches["match_count"] == 1
    assert matches["cases"][0]["lesson"].startswith("同型号")
    assert libraries["ops"].cases_file.is_file()


def test_agent_case_library_requires_agent_context():
    result = asyncio.run(tool_module.AgentCaseLibraryTool().execute(
        action="record",
        title="案例",
        lesson="经验",
    ))
    assert result == {"success": False, "error": "case_library_context_missing"}


def test_agent_case_library_tells_user_scoped_runs_to_move_on():
    """整合器对用户隔离范围运行时来查案例库：说明原因，不让它换个动作原地重试。"""
    result = asyncio.run(tool_module.AgentCaseLibraryTool().execute(
        action="search",
        scenario="ops_work_order_audit",
        context=SimpleNamespace(memory_scope=MemoryScope("assistant", "user-a")),
    ))

    assert result["success"] is False
    assert "用户隔离" in result["error"] and "无需" in result["error"]


def test_case_library_mode_follows_the_run_scope():
    """带记忆的运行写自己范围的模式；整合器写调用方绑定的目标，从不写它自己的模式。"""
    from app.tools.utility.agent_case_library_tool import case_library_mode

    assert case_library_mode(SimpleNamespace(memory_scope=MemoryScope("ops"), runtime_mode="ops")) == "ops"
    assert case_library_mode(SimpleNamespace(runtime_mode="ops")) == "ops"
    assert case_library_mode(
        SimpleNamespace(memory_scope=MemoryScope("report"), runtime_mode="memory_consolidator")
    ) == "report"
    # 整合目标未绑定、或范围按用户隔离（案例库在模式内共享）：没有可写的案例库。
    assert case_library_mode(SimpleNamespace(runtime_mode="memory_consolidator")) is None
    assert case_library_mode(
        SimpleNamespace(memory_scope=MemoryScope("assistant", "user-a"), runtime_mode="assistant")
    ) is None
    assert case_library_mode(None) is None
