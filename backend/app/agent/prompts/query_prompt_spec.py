from unittest.mock import Mock
from pathlib import Path

import pytest

from app.agent.context.context_builder import SimplifiedContextBuilder
from app.agent.prompts.project_prompt import load_project_mode_prompt
from app.agent.prompts.prompt_builder import build_react_system_prompt
from app.agent.prompts.query_prompt import build_query_prompt
from app.project_config import ProjectConfigError, load_project_context
from config.settings import settings

# projects/jiangxi 的项目资产（提示词覆盖等）不随本仓库分发（部署机私有），
# 依赖它的用例在该项目环境外跳过
_jiangxi_manifest = Path(__file__).resolve().parents[3] / "projects" / "jiangxi" / "project.yaml"
requires_jiangxi_assets = pytest.mark.skipif(
    not _jiangxi_manifest.exists(),
    reason="projects/jiangxi 项目资产不在本工作树（部署机私有），无法验证项目级覆盖",
)


@requires_jiangxi_assets
def test_jiangxi_query_prompt_is_project_owned_role_policy():
    context = load_project_context("jiangxi")
    prompt = load_project_mode_prompt("query", context)

    assert prompt is not None
    assert "数据查询与分析智能体" in prompt
    assert "数据真实性原则" in prompt
    for prohibited in (
        "Agentic GIS",
        "地图视觉",
        "map_context",
        "visual_interaction",
        "工具",
        "schema",
        "file_path",
        "记忆文件路径",
    ):
        assert prohibited not in prompt


def test_default_project_keeps_shared_query_prompt():
    context = load_project_context("default")

    assert load_project_mode_prompt("query", context) is None
    assert "Agentic GIS 视觉交互" in build_query_prompt([])


def test_query_prompt_prioritizes_echarts_with_business_chart_support():
    prompt = build_query_prompt([])
    assert "问数绘图以 `execute_echarts_python`（ECharts 交互图）为主" in prompt
    assert "已支持的专用业务图型必须使用 `create_business_chart`" in prompt
    assert "此规则优先于模式默认工具" in prompt
    assert "常规趋势、比较、分布图优先使用 ECharts" in prompt


def test_query_prompt_forbids_manual_aggregation_of_monitoring_data():
    prompt = build_query_prompt([])
    assert "禁止对空气监测数据做手动聚合计算" in prompt
    assert "不得用小时数据聚合出月度/年度统计" in prompt
    assert "不得用站点数据聚合出区县/城市统计" in prompt


def test_query_sub_mode_prompts_forbid_manual_aggregation_of_monitoring_data():
    from app.agent.prompts.query_data_prompt import (
        build_query_monitoring_city_prompt,
        build_query_monitoring_prompt,
        build_query_monitoring_station_prompt,
    )

    for prompt in (
        build_query_monitoring_prompt([]),
        build_query_monitoring_station_prompt([]),
        build_query_monitoring_city_prompt([]),
    ):
        assert "禁止对空气监测数据做手动聚合计算" in prompt


def test_query_sub_mode_prompts_default_to_actual_state_data():
    from app.agent.prompts.query_data_prompt import (
        build_query_monitoring_city_prompt,
        build_query_monitoring_prompt,
        build_query_monitoring_station_prompt,
    )

    for prompt in (
        build_query_monitoring_prompt([]),
        build_query_monitoring_station_prompt([]),
        build_query_monitoring_city_prompt([]),
    ):
        assert "默认只查询并回答实况数据" in prompt
        assert "仅在用户明确要求标况或实况/标况对比时才查询标况" in prompt
        assert "状态口径与原始/审核、实时/定版、考核口径不是同一维度" in prompt
        assert "数据源未说明差异原因时不得自行解释" in prompt


@requires_jiangxi_assets
def test_jiangxi_query_system_prompt_uses_exact_project_override(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "jiangxi")

    prompt = build_react_system_prompt("query")

    assert prompt == load_project_mode_prompt("query")
    assert "文件系统路径约定" not in prompt
    assert "publish_session_file" not in prompt


@requires_jiangxi_assets
def test_jiangxi_query_map_context_does_not_add_gis_instructions(monkeypatch):
    monkeypatch.setattr(settings, "project_id", "jiangxi")
    builder = SimplifiedContextBuilder(Mock(), Mock(), {})
    builder.current_mode = "query"
    builder.map_context = {"session_id": "session-1", "events": []}

    mode_policy = builder._build_system_context_layers()["mode_policy"]

    assert "Agentic GIS" not in mode_policy
    assert "visual_interaction" not in mode_policy
    assert "map_program" not in mode_policy


@requires_jiangxi_assets
def test_project_prompt_cannot_escape_its_project_directory():
    context = load_project_context("jiangxi")
    context.manifest.backend.mode_prompt_files["query"] = "backend/.env"

    with pytest.raises(ProjectConfigError, match="must be inside projects/jiangxi"):
        load_project_mode_prompt("query", context)
