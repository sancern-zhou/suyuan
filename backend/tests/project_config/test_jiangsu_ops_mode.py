import re

from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.project_config.loader import load_project_context
from app.tools import create_global_tool_registry
from config.settings import settings


def test_jiangsu_ops_mode_uses_jiangsu_fault_work_order_query_only():
    context = load_project_context("jiangsu-ops")
    tools = context.manifest.backend.agent_mode_tools["ops"]
    override = context.manifest.frontend.agent_mode_overrides["ops"]

    assert override["name"] == "工单审核模式"
    assert override["short_name"] == "智能工单审核"
    assert "jiangsu_fetch_fault_work_orders" in tools
    assert "jiangsu_fetch_fault_work_order_detail" in tools
    # 站房告警/动环历史/质控清单已并入 jiangsu_fetch_review_evidence 的 modules 参数；
    # 质控任务明细面板仍依赖 jiangsu_fetch_qc_task_status 下钻。
    assert "jiangsu_fetch_review_evidence" in tools
    assert "jiangsu_fetch_qc_task_status" in tools
    assert "jiangsu_fetch_station_alarm_logs" not in tools
    assert "jiangsu_fetch_station_environment_history" not in tools
    assert "jiangsu_fetch_qc_task_history" not in tools
    assert "jiangsu_fetch_qc_run_logs" not in tools
    assert "jiangsu_fetch_qc_monitoring_curve" not in tools
    assert "ops_audit_fetch_dataset" not in tools
    assert "ops_audit_run_rules" not in tools
    assert "ops_audit_inspect" not in tools
    assert "execute_ops_sql_query" in tools
    assert "query_gd_suncere_station_hour_new" not in tools
    assert "query_gd_suncere_station_day_new" not in tools
    assert context.manifest.backend.mode_prompt_files["ops"] == (
        "projects/jiangsu-ops/prompts/ops.md"
    )


def test_jiangsu_ops_mode_loads_project_owned_prompt(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "jiangsu-ops")

    prompt = build_react_system_prompt("ops")

    assert "江苏省工单审核模式智能体" in prompt
    assert "jiangsu_fetch_fault_work_orders" in prompt
    assert "jiangsu_fetch_fault_work_order_detail" in prompt
    assert "不要重新查询同一条件" in prompt
    assert "优先使用直接返回的审核投影" in prompt
    assert "才用 `read_file` 读取附件" in prompt
    # 项目自有的 `jiangsu_ops_audit_*` 工具允许出现在提示词中；
    # 这里只禁止未加项目前缀的共享旧工具。
    assert re.search(r"(?<!jiangsu_)ops_audit_fetch_dataset", prompt) is None
    assert re.search(r"(?<!jiangsu_)ops_audit_run_rules", prompt) is None
    assert "query_gd_suncere_station_hour_new" not in prompt


def test_jiangsu_ops_registers_fault_work_order_list_and_detail_tools():
    context = load_project_context("jiangsu-ops")

    registered = create_global_tool_registry(context=context).list_tools()

    assert "jiangsu_fetch_fault_work_orders" in registered
    assert "jiangsu_fetch_fault_work_order_detail" in registered


def test_jiangsu_source_sql_tool_registers_once_when_configured(monkeypatch):
    monkeypatch.setenv("OPS_SQLSERVER_HOST", "127.0.0.1")
    monkeypatch.setenv("OPS_SQLSERVER_DATABASE", "opa_product_data")
    monkeypatch.setenv("OPS_SQLSERVER_USER", "test_reader")
    monkeypatch.setenv("OPS_SQLSERVER_PASSWORD", "test-password")
    context = load_project_context("jiangsu-ops")

    registered = create_global_tool_registry(context=context).list_tools()

    assert registered.count("execute_ops_sql_query") == 1
