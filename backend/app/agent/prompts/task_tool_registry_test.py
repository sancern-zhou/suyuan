from app.agent.prompts.tool_registry import ASSISTANT_TOOL_ORDER, BOARD_TOOL_ORDER, get_tools_by_mode
from app.agent.prompts.board_prompt import build_board_prompt
from app.agent.prompts.ops_prompt import build_ops_prompt
from app.agent.prompts.assistant_prompt import build_assistant_prompt
from app.agent.prompts.office_prompt import build_office_prompt


def test_project_specific_mode_is_resolved_before_builtin_validation(monkeypatch):
    monkeypatch.setattr(
        "app.agent.prompts.tool_registry._get_project_tool_names_by_mode",
        lambda mode: ["project_tool", "submit_task_review"] if mode == "project_mode" else None,
    )

    assert list(get_tools_by_mode("project_mode")) == ["project_tool", "submit_task_review"]


def test_undeclared_mode_remains_invalid(monkeypatch):
    monkeypatch.setattr(
        "app.agent.prompts.tool_registry._get_project_tool_names_by_mode",
        lambda mode: None,
    )

    try:
        get_tools_by_mode("unknown_mode")
    except ValueError as exc:
        assert str(exc) == "Unknown mode: unknown_mode"
    else:
        raise AssertionError("undeclared modes must be rejected")



def test_assistant_mode_exposes_only_snapshot_todo_tools():
    tools = get_tools_by_mode("assistant")

    assert {"todo_read", "todo_write"}.issubset(tools)
    assert {"TaskCreate", "TaskUpdate", "TaskList", "TaskGet"}.isdisjoint(tools)
    assert {"todo_read", "todo_write"}.issubset(ASSISTANT_TOOL_ORDER)
    assert {"TaskCreate", "TaskUpdate", "TaskList", "TaskGet"}.isdisjoint(ASSISTANT_TOOL_ORDER)


def test_todo_tools_are_not_exposed_in_professional_modes():
    for mode in ("expert", "query", "report", "ops", "office"):
        assert {"todo_read", "todo_write"}.isdisjoint(get_tools_by_mode(mode))


def test_four_deliberation_roles_expose_snapshot_todo_tools():
    for mode in (
        "deliberation_meteorology",
        "deliberation_monitoring",
        "deliberation_chemistry",
        "deliberation_reviewer",
    ):
        assert {"todo_read", "todo_write"}.issubset(get_tools_by_mode(mode))


def test_assistant_mode_does_not_expose_diagram_artifact_tool():
    tools = get_tools_by_mode("assistant")

    assert "create_diagram_artifact" not in tools
    assert "create_diagram_artifact" not in ASSISTANT_TOOL_ORDER


def test_weather_image_tool_is_reserved_for_expert_mode(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "default")
    assert "get_platform_weather_image" not in get_tools_by_mode("assistant")
    assert "get_platform_weather_image" in get_tools_by_mode("expert")


def test_office_does_not_query_business_databases():
    assert "qianlima_realtime_tender" not in get_tools_by_mode("assistant")
    assert "execute_tender_sql_query" not in ASSISTANT_TOOL_ORDER
    assert "zhiliao_tender_detail" not in get_tools_by_mode("office")


def test_assistant_mode_keeps_lightweight_office_and_web_tools():
    from app.agent.prompts.tool_registry import _get_project_disabled_tool_names

    tools = get_tools_by_mode("office")
    disabled = set(_get_project_disabled_tool_names())

    expected = {
        "list_directory", "search_files", "read_file", "write_file", "edit_file", "grep",
        "create_html_artifact", "execute_python",
    }
    if {"web_search", "web_fetch"} <= disabled:
        # 无外网部署（项目 disabled_tools 下线联网工具）本模式不暴露联网工具。
        assert {"web_search", "web_fetch"}.isdisjoint(tools)
    else:
        expected |= {"web_search", "web_fetch"}
    assert expected.issubset(tools)
    assert "manage_editable_ppt" not in tools
    assert "create_report_package" not in tools
    assert "render_report_package" not in tools
    assert "validate_report_package" not in tools
    assert "bash" not in tools


def test_ops_mode_keeps_call_sub_agent_for_general_ops_tasks():
    tools = get_tools_by_mode("ops")

    assert "call_sub_agent" in tools
    assert "agent_case_library" in tools


def test_ops_mode_exposes_only_create_report_package():
    tools = get_tools_by_mode("ops")

    assert "create_business_chart" not in tools
    assert "create_report_package" in tools
    assert "render_report_package" not in tools
    assert "validate_report_package" not in tools


def test_ops_prompt_generates_and_validates_audit_reports_directly():
    prompt = build_ops_prompt(["call_sub_agent", "ops_audit_run_rules"])

    assert "## 审核与报告交付" in prompt
    assert "report_input_path" in prompt
    assert "call_sub_agent(target_mode='ops')" not in prompt
    assert "ops_audit_submit_review" not in prompt
    assert "report_ready=false" in prompt
    assert "create_report_package" not in prompt
    assert "render_report_package" not in prompt
    assert "validate_report_package" not in prompt
    assert "当前模式直接完成数据抽取、规则/语义复核、结果落盘和运维工单审核正式报告" in prompt


def test_social_mode_has_no_chart_or_report_executor(monkeypatch):
    from config.settings import settings

    monkeypatch.setattr(settings, "project_id", "default")
    tools = get_tools_by_mode("assistant")

    assert "create_business_chart" not in tools
    assert "create_report_package" not in tools
    assert "render_report_package" not in tools
    assert "validate_report_package" not in tools


def test_assistant_prompt_keeps_reports_in_the_report_mode():
    prompt = build_assistant_prompt(
        ["create_business_chart", "create_report_package", "call_sub_agent"],
    )

    assert "报告在报告模式或委派内完成" in prompt
    assert "不让办公子 Agent 代替专业执行器" in prompt
    # 逐场景的委派路由由委派工具描述承载，提示词不再写死 target_mode
    assert "target_mode" not in prompt


def test_ops_prompt_discovers_active_audit_skill_without_hardcoded_shared_path():
    prompt = build_ops_prompt(["list_skills", "read_file", "ops_audit_run_rules"])

    assert "list_skills(keyword='工单审核')" in prompt
    assert "完整读取返回的技能文件" in prompt
    assert "backend/docs/skills" not in prompt
    assert "ops_work_order_audit.md" not in prompt


def test_assistant_prompt_does_not_duplicate_todo_tool_descriptions():
    prompt = build_assistant_prompt(["todo_read", "todo_write"])

    assert "todo_read" not in prompt
    assert "todo_write" not in prompt
    assert "任务清单工具" not in prompt


def test_office_prompt_is_a_bounded_daily_executor():
    prompt = build_office_prompt(["call_sub_agent"])

    assert "办公模式（office）" in prompt
    assert "不再次委派" in prompt
    assert "call_sub_agent" not in prompt
    assert "create_business_chart" not in prompt
    assert "轻量计算" in prompt
    assert "create_diagram_artifact" not in prompt


def test_tender_export_is_direct_and_query_is_guangdong_environment_only():
    from app.agent.prompts.query_prompt import build_query_prompt

    assistant = build_office_prompt(["execute_tender_sql_query", "execute_python", "call_sub_agent"])
    assert "不查询环境业务数据库和气象数据" in assistant
    assert "不调用知识问答工具" in assistant
    assert 'target_mode="query"' not in assistant
    assert 'target_mode="expert"' not in assistant
    assert 'target_mode="report"' not in assistant
    assert '数据查询、统计、同比环比、站点数据 → `target_mode="query"`' not in assistant

    query = build_query_prompt(["execute_sql_query"])
    assert "不承接招投标、中标、企业采购" in query
    assert "仅处理当前项目清单明确启用" in query
    assert "只能在当前项目清单和本模式白名单范围内使用" in query


def test_board_mode_exposes_drawio_board_not_diagram_artifact():
    tools = get_tools_by_mode("board")

    assert "create_drawio_board" in tools
    assert "render_drawio_board_candidate" in tools
    assert "accept_drawio_board_candidate" in tools
    assert "create_drawio_board" in BOARD_TOOL_ORDER
    assert "render_drawio_board_candidate" in BOARD_TOOL_ORDER
    assert "accept_drawio_board_candidate" in BOARD_TOOL_ORDER
    assert "analyze_image" not in tools
    assert "analyze_image" not in BOARD_TOOL_ORDER
    assert "present_artifact" not in tools
    assert "create_diagram_artifact" not in tools
    assert "knowledge_qa_workflow" not in tools
    assert "knowledge_document_reader" not in tools

    from app.agent.tool_adapter import get_tool_schemas

    schemas = get_tool_schemas(mode="board")
    assert "analyze_image" not in {schema["name"] for schema in schemas}


def test_board_prompt_injects_authoritative_board_context():
    prompt = build_board_prompt(
        ["create_drawio_board"],
        board_context={
            "current_xml": "<mxfile><diagram id=\"board-1\">current</diagram></mxfile>",
            "selected_cells": [{"id": "node-1", "value": "站点A"}],
            "viewport": {"scale": 1.2},
            "current_request_images": [{"name": "board.png"}],
        },
    )

    assert '"structure": "current_xml"' in prompt
    assert '"visual_effect": "current_request_images"' in prompt
    assert '"on_conflict": "report_the_observed_difference"' in prompt
    assert "node-1" in prompt
    assert "board.png" in prompt
    assert "<mxfile><diagram id=\"board-1\">current</diagram></mxfile>" in prompt
    assert "render_drawio_board_candidate" in prompt
    assert "建议" in prompt
    assert "自主决定" in prompt
    assert "最多两轮" not in prompt
    assert "不得直接" not in prompt


def test_drawio_tool_schema_does_not_expose_current_xml_to_llm():
    tools = get_tools_by_mode("board")
    assert "create_drawio_board" in tools

    from app.agent.tool_adapter import get_tool_schemas

    schemas = get_tool_schemas(mode="board")
    drawio_schema = next(schema for schema in schemas if schema["name"] == "create_drawio_board")

    assert "current_xml" not in drawio_schema["parameters"]["properties"]
    assert "currentXml" not in drawio_schema["parameters"]["properties"]

