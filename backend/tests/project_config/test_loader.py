from pathlib import Path

import pytest

import app.tools as tools_module
from app.project_config.loader import ProjectConfigError, load_project_context

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_default_project_loads_legacy_module():
    context = load_project_context("default", repo_root=REPO_ROOT)

    assert context.manifest.project == "default"
    assert context.enabled_modules == frozenset({"core", "legacy"})
    assert context.manifest.frontend.theme == "default"
    assert context.manifest.frontend.brand_name == "风清气智"
    assert context.manifest.frontend.agent_modes == [
        "assistant",
        "ppt",
        "expert",
        "query",
        "report",
        "chart",
        "board",
        "ops",
    ]
    assert context.manifest.frontend.agent_platform_layout == "scenes"
    assert context.manifest.backend.tools  # project-scoped tools declared explicitly
    assert context.manifest.backend.fetchers_enabled is True
    assert context.manifest.backend.mode_prompt_files == {}
    assert context.manifest.knowledge.collections == []


def test_jiangxi_project_enables_fetchers_with_explicit_allowlist():
    context = load_project_context("jiangxi", repo_root=REPO_ROOT)

    assert context.manifest.frontend.brand_name == "江西省噪声智能分析平台"
    assert context.manifest.frontend.agent_modes == [
        "query",
        "knowledge",
        "expert",
        "report",
    ]
    assert context.manifest.frontend.default_agent_mode == "query"
    assert (
        context.manifest.frontend.agent_mode_overrides["query"]["name"]
        == "智能问数生图智能体"
    )
    assert context.manifest.frontend.agent_platform_layout == "environment-grid"
    assert context.manifest.backend.fetchers_enabled is True
    # 江西只注册显式声明的抓取器（任务人工反馈学习 + 周报/月报证据包），不继承全量注册
    assert context.manifest.backend.fetchers == [
        "task_review_feedback",
        "jiangxi_noise_weekly_evidence_fetcher",
        "jiangxi_noise_monthly_evidence_fetcher",
    ]
    assert context.manifest.backend.gis_tools_enabled is False
    assert context.manifest.backend.data_source_map_enabled is False
    assert context.manifest.backend.air_quality_standard_transition is False
    assert context.manifest.backend.mode_prompt_files == {
        "knowledge": "projects/jiangxi/prompts/knowledge_qa.md",
        "query": "projects/jiangxi/prompts/query.md",
        "expert": "projects/jiangxi/prompts/expert.md",
        "report": "projects/jiangxi/prompts/report.md",
        "noise_query_monitoring": "projects/jiangxi/prompts/internal/noise_query_monitoring.md",
        "noise_query_evaluation": "projects/jiangxi/prompts/internal/noise_query_evaluation.md",
        "noise_expert_analysis": "projects/jiangxi/prompts/internal/noise_expert_analysis.md",
    }
    assert (
        context.manifest.backend.report_final_review_prompt_file
        == "projects/jiangxi/prompts/report_final_review.md"
    )
    # 江西项目首个启用私有技能目录：周报/月报技能与共享技能库叠加检索
    assert context.manifest.backend.skills_dir == "projects/jiangxi/skills"
    assert context.manifest.scheduled_tasks == [
        "task_jiangxi_noise_weekly_report",
        "task_jiangxi_noise_monthly_report",
    ]
    assert context.manifest.backend.tools == [
        "get_jiangxi_noise_data",
        "get_jiangxi_noise_statistics",
        "get_jiangxi_noise_trends",
        "get_jiangxi_noise_events",
        "get_jiangxi_noise_runtime_status",
        "get_jiangxi_noise_directory",
        "get_jiangxi_noise_alarm_analysis",
        "get_jiangxi_noise_compliance",
        "search_jiangxi_noise_apis",
        "describe_jiangxi_noise_api",
        "call_jiangxi_noise_api",
    ]
    assert context.manifest.backend.agent_mode_tools["knowledge"] == [
        "knowledge_qa_workflow",
        "knowledge_document_reader",
        "knowledge_graph_query",
        "read_session_resource",
        "read_file",
        "publish_session_file",
        "edit_file",
    ]
    # 江西部署无外网访问：联网类工具全模式禁用（共享白名单不受影响）
    assert context.manifest.backend.disabled_tools == [
        "web_search",
        "web_fetch",
        "browser",
    ]
    for mode in ("query", "expert", "chart"):
        assert "get_jiangxi_noise_data" in context.manifest.backend.agent_mode_tools[mode]
    # 2026-11-17 report 收敛为整合者：业务取数下沉到问数子节点，父模式不再持有
    # 噪声取数工具，只保留核算、图表、报告包与 DAG 委派
    assert "run_agent_workflow" in context.manifest.backend.agent_mode_tools["report"]
    assert not set(context.manifest.backend.agent_mode_tools["report"]) & {
        "get_jiangxi_noise_data",
        "get_jiangxi_noise_statistics",
        "get_jiangxi_noise_trends",
        "get_jiangxi_noise_events",
        "get_jiangxi_noise_alarm_analysis",
        "get_jiangxi_noise_compliance",
        "execute_postgres_sql_query",
        "search_jiangxi_noise_apis",
    }


def test_xuchang_project_composes_shared_and_customer_modules():
    context = load_project_context("xuchang", repo_root=REPO_ROOT)

    assert context.enabled_modules == frozenset(
        {
            "core",
            "legacy",
            "satellite",
            "xuchang-air-quality",
            "xuchang-satellite",
        }
    )
    assert context.manifest.frontend.brand_name == "许昌市AI应用智能体"
    assert context.manifest.frontend.agent_modes == [
        "query",
        "knowledge",
        "expert",
        "report",
    ]
    assert context.manifest.frontend.agent_platform_layout == "scenes"
    assert context.manifest.backend.tools == [
        "get_gems_image",
        "get_sentinel5p_image",
        "analyze_xuchang_upwind_permit_sources",
        "query_xuchang_emission_inventory",
        "query_airdata_platform",
        "airdata_calc_report_summary",
        "xuchang_station_catalog",
    ]
    assert context.manifest.backend.agent_mode_tools["expert"][-1] == (
        "view_skill"
    )
    assert context.manifest.backend.agent_mode_tools["report"][-1] == (
        "view_skill"
    )
    assert context.manifest.backend.fetchers == [
        "city_weather_history",
        "nmc_observed_weather",
        "nmc_weather_chart",
        "xuchang_daily_attainment_forecast_fetcher",
        "xuchang_annual_attainment_forecast_fetcher",
        "xuchang_city_exceedance_fetcher",
        "xuchang_henan_month_year_accumulate_fetcher",
        "xuchang_nmc_hourly_forecast_fetcher",
        "xuchang_weather_com_daily_forecast_fetcher",
        "xuchang_air_quality_forecast_fetcher",
        "xuchang_weather_situation_evidence_fetcher",
        "xuchang_station_deviation_alert_fetcher",
        "xuchang_station_daily_pollution_fetcher",
        "xuchang_transport_analysis_fetcher",
        "xuchang_zhongda_station_minute_fetcher",
        "xuchang_zhongda_station_hour_fetcher",
        "xuchang_zhongda_city_hour_fetcher",
        "gems_xuchang_image_fetcher",
    ]
    # 广东数据源工具已收敛为项目专属（共享白名单不含、默认不注册），
    # 许昌不再需要逐项禁用；仅保留非项目工具的显式禁用项。
    assert context.manifest.backend.disabled_tools == [
        "get_observed_meteorology",
    ]
    assert context.manifest.scheduled_tasks == [
        "task_xuchang_station_deviation_alert",
        "task_xuchang_station_daily_source_report",
        "task_xuchang_station_daily_source_analysis_report",
        "task_xuchang_weekly_weather_situation_report",
        "task_xuchang_mee_cnemc_weekly_news",
    ]
    assert context.manifest.knowledge.collections == ["xuchang"]


def test_default_project_does_not_enable_satellite_project_tools():
    context = load_project_context("default", repo_root=REPO_ROOT)

    assert not tools_module.is_project_tool_enabled(
        context, "satellite", "get_gems_image"
    )
    assert not tools_module.is_project_tool_enabled(
        context, "satellite", "get_sentinel5p_image"
    )


def test_xuchang_project_enables_only_declared_satellite_tools():
    context = load_project_context("xuchang", repo_root=REPO_ROOT)

    assert tools_module.is_project_tool_enabled(
        context, "satellite", "get_gems_image"
    )
    assert tools_module.is_project_tool_enabled(
        context, "satellite", "get_sentinel5p_image"
    )
    assert not tools_module.is_project_tool_enabled(
        context, "satellite", "undeclared_satellite_tool"
    )
    # 项目专属工具不再依赖 disabled_tools 屏蔽：未声明即不注册。
    assert not tools_module.is_project_tool_disabled(
        context, "analyze_city_pollutant_rankings"
    )
    assert not tools_module.is_project_tool_disabled(context, "get_5min_data")
    assert not tools_module.is_project_tool_enabled(context, "legacy", "get_5min_data")


def test_unknown_module_fails_closed(tmp_path: Path):
    (tmp_path / "projects" / "broken").mkdir(parents=True)
    (tmp_path / "modules").mkdir()
    (tmp_path / "projects" / "broken" / "project.yaml").write_text(
        "schema_version: 1\nproject: broken\nmodules: [missing]\n",
        encoding="utf-8",
    )

    with pytest.raises(ProjectConfigError, match="unknown module: missing"):
        load_project_context("broken", repo_root=tmp_path)


def test_missing_dependency_fails_closed(tmp_path: Path):
    (tmp_path / "projects" / "demo").mkdir(parents=True)
    (tmp_path / "modules" / "noise").mkdir(parents=True)
    (tmp_path / "projects" / "demo" / "project.yaml").write_text(
        "schema_version: 1\nproject: demo\nmodules: [noise]\n",
        encoding="utf-8",
    )
    (tmp_path / "modules" / "noise" / "module.yaml").write_text(
        "schema_version: 1\nmodule: noise\ndependencies: [atmosphere]\n",
        encoding="utf-8",
    )

    with pytest.raises(ProjectConfigError, match="noise requires atmosphere"):
        load_project_context("demo", repo_root=tmp_path)


@pytest.mark.parametrize("project_id", ["../secret", "a/b", "", "UPPER CASE"])
def test_unsafe_project_identifier_is_rejected(project_id: str, tmp_path: Path):
    with pytest.raises(ProjectConfigError, match="invalid project identifier"):
        load_project_context(project_id, repo_root=tmp_path)


def test_manifest_parse_cache_is_not_mutated_by_callers(tmp_path: Path):
    (tmp_path / "projects" / "demo").mkdir(parents=True)
    manifest_path = tmp_path / "projects" / "demo" / "project.yaml"
    manifest_path.write_text("schema_version: 1\nproject: demo\nmodules: []\n", encoding="utf-8")

    first = load_project_context("demo", repo_root=tmp_path)
    first.manifest.backend.tools.append("mutated_tool")
    first.manifest.frontend.brand_name = "mutated"

    second = load_project_context("demo", repo_root=tmp_path)

    assert second.manifest.backend.tools == []
    assert second.manifest.frontend.brand_name == "风清气智"


def test_manifest_parse_cache_picks_up_content_changes(tmp_path: Path):
    (tmp_path / "projects" / "demo").mkdir(parents=True)
    manifest_path = tmp_path / "projects" / "demo" / "project.yaml"
    manifest_path.write_text("schema_version: 1\nproject: demo\nmodules: []\n", encoding="utf-8")
    load_project_context("demo", repo_root=tmp_path)

    manifest_path.write_text(
        "schema_version: 1\nproject: demo\nmodules: []\nbackend:\n  tools: [new_tool]\n",
        encoding="utf-8",
    )

    reloaded = load_project_context("demo", repo_root=tmp_path)

    assert reloaded.manifest.backend.tools == ["new_tool"]
