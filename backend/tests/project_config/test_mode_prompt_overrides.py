from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.tool_registry import get_tools_by_mode
from config.settings import settings


def test_xuchang_mode_prompts_do_not_change_shared_prompts(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "xuchang")
    xuchang_query = build_react_system_prompt("query")
    xuchang_expert = build_react_system_prompt("expert")

    assert "## Agentic GIS 视觉交互" not in xuchang_query
    assert "每个结论必须区分" not in xuchang_expert
    assert "### 常见机制检查" not in xuchang_expert

    monkeypatch.setattr(settings, "project_id", "default")
    shared_query = build_react_system_prompt("query")
    shared_expert = build_react_system_prompt("expert")

    assert "## Agentic GIS 视觉交互" in shared_query
    assert "每个结论必须区分" in shared_expert
    assert "### 常见机制检查" in shared_expert


def test_xuchang_isolates_guangdong_query_tools(monkeypatch):
    standard_report_tools = {
        "query_city_standard_report",
        "query_city_standard_yoy_report",
        "query_station_standard_report",
        "query_station_standard_yoy_report",
    }
    monkeypatch.setattr(settings, "project_id", "xuchang")
    for mode in ("query", "report"):
        tools = get_tools_by_mode(mode)
        assert "get_5min_data" not in tools
        assert "analyze_city_pollutant_rankings" not in tools
        assert standard_report_tools.isdisjoint(tools)

    monkeypatch.setattr(settings, "project_id", "guangdong")
    assert "get_5min_data" in get_tools_by_mode("query")
    assert "analyze_city_pollutant_rankings" in get_tools_by_mode("query")
    assert standard_report_tools.issubset(get_tools_by_mode("query"))


def test_xuchang_report_mode_is_orchestrator_focused(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "xuchang")

    expert_tools = get_tools_by_mode("expert")
    report_tools = get_tools_by_mode("report")

    assert "broadcast_social_users" not in expert_tools
    assert "broadcast_social_users" not in report_tools
    assert "run_agent_workflow" in report_tools
    assert "call_sub_agent" not in report_tools
    assert {
        "execute_postgres_sql_query",
        "bash",
        "grep",
        "list_directory",
        "search_files",
    }.isdisjoint(report_tools)
    assert {"read_file", "write_file", "edit_file"}.issubset(report_tools)
    assert "execute_python" in expert_tools
    assert "create_report_package" in report_tools
    assert "render_report_package" not in report_tools
    assert "validate_report_package" not in report_tools

    monkeypatch.setattr(settings, "project_id", "default")
    assert "broadcast_social_users" not in get_tools_by_mode("expert")
    assert "broadcast_social_users" not in get_tools_by_mode("report")


def test_report_prompt_has_no_guangdong_business_text(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "xuchang")

    prompt = build_react_system_prompt("report")

    assert "广东" not in prompt
    assert "粤东" not in prompt
    assert "粤西" not in prompt
    assert "粤北" not in prompt
    assert "珠三角" not in prompt


def test_xuchang_assistant_coordinates_instead_of_executing_professional_work(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "xuchang")
    tools = get_tools_by_mode("assistant")

    for required in (
        "web_search",
        "web_fetch",
        "manage_assistant_schedule",
        "send_notification",
        "manage_assistant_memory",
        "manage_assistant_runs",
        "call_sub_agent",
        "run_agent_workflow",
        "manage_assistant_tasks",
        "manage_assistant_coaching",
    ):
        assert required in tools
    for forbidden in (
        "bash",
        "cli_session",
        "terminal_session",
        "spawn",
        "broadcast_social_users",
        "execute_postgres_sql_query",
        "query_xcai_city_history",
        "get_weather_data",
        "execute_python",
        "create_business_chart",
        "create_report_package",
        "knowledge_qa_workflow",
        "knowledge_document_reader",
    ):
        assert forbidden not in tools

    monkeypatch.setattr(settings, "project_id", "default")
    default_social = get_tools_by_mode("assistant")
    assert "bash" not in default_social
    assert "call_sub_agent" in default_social


def test_xuchang_social_prompt_overrides_shared_social_prompt(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "xuchang")

    prompt = build_react_system_prompt("assistant")

    assert "助手模式职责与委派边界" in prompt
    assert "office 子 Agent" in prompt

    monkeypatch.setattr(settings, "project_id", "default")
    assert "用户助理，适用于 Web、App 和社交渠道" in build_react_system_prompt("assistant")


def test_xuchang_mode_prompts_carry_client_channel_branches(monkeypatch):
    """许昌 query/knowledge/expert 用项目级提示词，客户端差异分支必须写在 .md 覆盖层。"""
    monkeypatch.setattr(settings, "project_id", "xuchang")

    query_prompt = build_react_system_prompt("query")
    assert "<client_channel>" in query_prompt
    assert "App 端没有右侧面板" in query_prompt
    assert "不产出 ECharts 交互图资源" in query_prompt
    assert "client_channel 为 web" in query_prompt

    for mode in ("knowledge", "expert"):
        prompt = build_react_system_prompt(mode)
        assert "<client_channel>" in prompt
        assert "App 端没有右侧面板" in prompt
        assert "适当精简" in prompt


def test_audience_contract_is_project_scoped(monkeypatch):
    """受众契约按项目解析：共享默认不点名任何项目地名。

    共享层曾写死"许昌市"，广东部署的所有子 Agent 都被告知服务许昌用户，
    导致广东工作流的子 Agent 在交付摘要里把广东数据标成"许昌市气象实况"
    且通过形状校验（2026-11-01 事故）。

    项目分支的 audience_contract_file 声明不进 main：真实项目断言仅在
    声明存在时生效（项目分支上运行），main 上验证中性默认契约。
    """
    from app.agent.prompts.prompt_builder import AUDIENCE_CONTRACT
    from app.agent.prompts.project_prompt import load_project_audience_contract

    assert "许昌" not in AUDIENCE_CONTRACT

    monkeypatch.setattr(settings, "project_id", "default")
    assert load_project_audience_contract() is None
    default_prompt = build_react_system_prompt("query")
    assert "许昌" not in default_prompt
    assert "生态环境管理部门的用户" in default_prompt

    monkeypatch.setattr(settings, "project_id", "guangdong")
    guangdong_contract = load_project_audience_contract()
    if guangdong_contract is not None:  # 项目分支携带声明时验证真实接入
        assert "广东省" in guangdong_contract
        assert "广东省" in build_react_system_prompt("query")
        assert "许昌" not in build_react_system_prompt("expert_component")

    monkeypatch.setattr(settings, "project_id", "xuchang")
    xuchang_contract = load_project_audience_contract()
    if xuchang_contract is not None:
        assert "许昌市" in xuchang_contract
        assert "许昌市" in build_react_system_prompt("query")
