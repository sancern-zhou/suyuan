"""模式上下文预算守门：防止工具 schema / 系统提示词回归式膨胀。

背景（2026-10-31 上下文瘦身）：execute_guangdong_mart_sql 曾把 42+156 张表的
字段契约整体注入工具描述（单工具 ~20K 字符），run_agent_workflow 曾把编排手册
与 target_mode 契约双份内联（单工具 ~20K），call_sub_agent 曾注入全量四段
子模式契约（~9K）。此类膨胀是静默发生的——每次请求都计费，只有测量可见。

本文件三层防线：
1. estimate_token_count 公式正确性（CJK 感知，替代失真的 len/1.5）；
2. 已知历史膨胀点单工具上限（回归即红）；
3. 全模式扫描的通用上限（单工具 schema、模式工具总量、系统提示词）。

超限时的正确做法不是调大阈值，而是把内容按需化（describe_table / view_skill /
错误信息召回钩子）后缩减注入；三通道选型策略见 AGENTS.md
「上下文注入选型策略（工具描述 / skill / describe_table）」。
"""
import json
import math
from typing import Dict

import pytest

from app.agent.prompts.prompt_builder import (
    AgentMode,
    build_react_system_prompt,
    estimate_token_count,
)
from app.agent.tool_adapter import get_tool_schemas
from app.agent.prompts.tool_registry import get_tools_by_mode

import typing


# ---- 历史膨胀点上限（单位：字符；按 2026-10-31 瘦身后实测值 + 少量余量） ----
PER_TOOL_SCHEMA_CAPS: Dict[str, int] = {
    "execute_guangdong_mart_sql": 2_500,   # 实测 ~1.3K；契约走 describe_table
    "guangdong_query_metrics": 2_500,      # 实测 ~1.9K；语义目录走 describe_cube + 生成产物
    "xuchang_cube_metrics": 2_500,         # 语义目录走 describe_cube + 生成产物（同 guangdong 范式）
    # 2026-12-09 绘图细则去重后实测 ~2.4K（原 3.1K，问数模式剥离手册句后 ~1.8K）；
    # 细则只在 execute_python_chart_manual.md，参数里只留阅读指针/落盘方式/红线。
    "execute_python": 2_600,
    "run_agent_workflow": 5_000,           # 实测 default ~3.8K / guangdong assistant ~4.5K（含叶节点清单，描述 ~1K）；正文迁 view_skill、契约走 describe_mode
    "call_sub_agent": 7_500,               # 实测 ~6.0K；子模式契约一行制
}

# ---- 全模式通用上限 ----
SINGLE_TOOL_SCHEMA_CAP = 10_000      # 当前最大 call_sub_agent ~6.0K
MODE_TOOL_TOTAL_CAP = 65_000         # 当前最大 query ~62.7K
MODE_SYSTEM_PROMPT_CAP = 12_000      # 当前最大 report ~7.7K


def _all_modes():
    shared = [m for m in typing.get_args(AgentMode) if m != "custom"]
    modes = list(shared)
    try:
        from app.project_config import load_project_context
        from config.settings import settings

        project_modes = sorted(
            (load_project_context(settings.project_id).manifest.backend.agent_mode_tools or {}).keys()
        )
    except Exception:  # noqa: BLE001 — 无项目清单时只测共享模式
        project_modes = []
    return list(dict.fromkeys(modes + project_modes))


def test_estimate_token_count_cjk_aware():
    assert estimate_token_count("") == 0
    # 纯中文：每字 2 当量，3 当量 = 1 token
    assert estimate_token_count("一二三四五六") == 4
    # 纯 ASCII：1 字符 1 当量
    assert estimate_token_count("ab" * 3) == 2
    # 混合：20 中文 + 30 ASCII => ceil((40+30)/3) = 24
    mixed = "空气质量" * 5 + "a" * 30
    assert estimate_token_count(mixed) == math.ceil((20 * 2 + 30) / 3) == 24


@pytest.mark.parametrize("tool_name,cap", sorted(PER_TOOL_SCHEMA_CAPS.items()))
def test_known_bloat_prone_tools_stay_within_cap(tool_name, cap):
    """历史上膨胀过的工具单独盯防；判断依据见模块 docstring。"""
    violations = []
    seen = False
    for mode in _all_modes():
        try:
            tools = get_tools_by_mode(mode)
        except ValueError:
            continue
        if tool_name not in tools:
            continue
        for schema in get_tool_schemas(mode=mode):
            if schema.get("name") == tool_name:
                seen = True
                size = len(json.dumps(schema, ensure_ascii=False))
                if size > cap:
                    violations.append(f"{mode}: {size} > {cap}")
    if not seen:
        from config.settings import settings

        tool_project = {
            "execute_guangdong_mart_sql": "guangdong",
            "guangdong_query_metrics": "guangdong",
            "xuchang_cube_metrics": "xuchang",
        }.get(tool_name)
        if tool_project is None or settings.project_id == tool_project:
            pytest.fail(
                f"{tool_name} 未在任何模式注册——确认工具是否改名，并同步更新 PER_TOOL_SCHEMA_CAPS"
            )
        pytest.skip(f"{tool_name} 未在当前部署（{settings.project_id}）注册")
    assert not violations, (
        f"{tool_name} schema 超限（历史膨胀回归）：{violations}。"
        "请按需化内容（describe_table/view_skill/错误召回）而不是调大阈值。"
    )


def test_all_mode_context_budgets():
    """全模式扫描：单工具 schema、模式工具总量、系统提示词三个上限。"""
    violations = []
    for mode in _all_modes():
        try:
            prompt = build_react_system_prompt(mode)
            schemas = get_tool_schemas(mode=mode)
        except ValueError:
            # 未在该部署注册的模式（如共享模式缺项目清单）跳过
            continue
        if len(prompt) > MODE_SYSTEM_PROMPT_CAP:
            violations.append(f"{mode}: system {len(prompt)} > {MODE_SYSTEM_PROMPT_CAP}")
        total = 0
        for schema in schemas:
            size = len(json.dumps(schema, ensure_ascii=False))
            total += size
            name = schema.get("name") or "?"
            if size > SINGLE_TOOL_SCHEMA_CAP:
                violations.append(f"{mode}/{name}: schema {size} > {SINGLE_TOOL_SCHEMA_CAP}")
        if total > MODE_TOOL_TOTAL_CAP:
            violations.append(f"{mode}: tools total {total} > {MODE_TOOL_TOTAL_CAP}")
    assert not violations, "上下文预算超限：\n" + "\n".join(violations)


# ---- deferred tools（tool_search 按需注入 schema）常驻预算 ----
# 存根 = 一句路由摘要 + 提示行 + 宽松参数对象。2026-12-09 存根摘要化后实测
# 最大存根 < 400 字符（此前保留整段描述，最大 ~2.55K）。超限优先怀疑有人把
# 使用说明又塞回存根描述，其次才考虑调阈值。
DEFERRED_STUB_SCHEMA_CAP = 800
# 存根描述（摘要 + 提示行）上限：与 tool_adapter 同源，避免守门值与实现漂移。
from app.agent.tool_adapter import DEFERRED_STUB_DESCRIPTION_CAP  # noqa: E402
TOOL_SEARCH_SCHEMA_CAP = 1_000     # tool_search 自身 schema


def test_deferred_stub_resident_budget_under_synthetic_optin(monkeypatch):
    """opt-in 模式按常驻量计：存根+always_on+tool_search 计入模式总量。

    共享层默认零 opt-in；本测试用合成 opt-in（query，always_on=两大编排
    工具）验证启用后的常驻预算纪律：存根化必须显著缩量且单存根不超限。
    """
    from app.agent.prompts import tool_registry
    from app.agent.tool_adapter import apply_deferred_tool_stubs
    from app.tools.agent_tools.tool_search_tool import ToolSearchTool

    # 隔离项目清单声明：项目声明优先于共享表，避免真实 opt-in 项目（如 jiangxi）
    # 下合成场景语义漂移——本测试只验证共享表 opt-in 的常驻预算纪律。
    from types import SimpleNamespace

    from app.project_config.models import BackendManifest

    monkeypatch.setattr(
        tool_registry,
        "_load_project_context",
        lambda: SimpleNamespace(manifest=SimpleNamespace(backend=BackendManifest())),
    )
    monkeypatch.setitem(
        tool_registry.DEFERRED_TOOL_MODES,
        "query",
        ["run_agent_workflow", "call_sub_agent"],
    )

    schemas = get_tool_schemas(mode="query")
    full_total = sum(len(json.dumps(s, ensure_ascii=False)) for s in schemas)

    from app.agent.prompts.tool_registry import (
        compute_deferred_tool_names,
        resolve_deferred_tool_config,
    )

    config = resolve_deferred_tool_config("query")
    assert config is not None, "合成 opt-in 必须生效"
    deferred = compute_deferred_tool_names("query", config)
    resident, stubbed, _saved = apply_deferred_tool_stubs(schemas, deferred_names=deferred)
    resident.append(ToolSearchTool(mode="query").get_function_schema())

    resident_total = sum(len(json.dumps(s, ensure_ascii=False)) for s in resident)
    assert stubbed > 0
    assert resident_total < full_total

    violations = []
    for schema in resident:
        size = len(json.dumps(schema, ensure_ascii=False))
        name = schema.get("name") or "?"
        if name == "tool_search":
            if size > TOOL_SEARCH_SCHEMA_CAP:
                violations.append(f"tool_search schema {size} > {TOOL_SEARCH_SCHEMA_CAP}")
        elif schema.get("parameters", {}).get("properties") == {}:
            # 存根形态：宽松参数对象是存根的标志
            if size > DEFERRED_STUB_SCHEMA_CAP:
                violations.append(f"stub {name}: {size} > {DEFERRED_STUB_SCHEMA_CAP}")
            description_chars = len(schema.get("description") or "")
            if description_chars > DEFERRED_STUB_DESCRIPTION_CAP:
                violations.append(
                    f"stub {name}: description {description_chars} > "
                    f"{DEFERRED_STUB_DESCRIPTION_CAP}（存根只留路由摘要，用法走 tool_search）"
                )
    assert not violations, "deferred 常驻预算超限：\n" + "\n".join(violations)


def test_stub_summary_stays_thin_for_real_guangdong_tools():
    """广东助手入口的真实存根：描述必须是摘要级，不得回退成整段使用说明。

    2026-12-09 实测：35 个存根的描述共 17K 字符（比参数契约大 6 倍），
    存根化只省了参数、没省描述。本测试用真实工具表守护摘要化成果。
    """
    from config.settings import settings

    if settings.project_id != "guangdong":
        pytest.skip("仅广东部署注册这批工具")
    from app.agent.plugins.loader import load_plugin_catalog
    from app.agent.prompts.tool_registry import (
        compute_deferred_tool_names,
        resolve_deferred_tool_config,
    )
    from app.agent.tool_adapter import apply_deferred_tool_stubs, get_tool_schemas

    config = resolve_deferred_tool_config("assistant")
    assert config is not None, "广东助手入口应已 opt-in deferred tools"
    deferred = compute_deferred_tool_names("assistant", config)
    stubbed, _, _ = apply_deferred_tool_stubs(
        get_tool_schemas(mode="assistant"), deferred_names=deferred
    )
    descriptions = {
        schema["name"]: len(schema.get("description") or "")
        for schema in stubbed
        if schema.get("parameters", {}).get("properties") == {}
    }
    assert descriptions, "助手入口应至少有一个被存根化的工具"
    fat = {name: size for name, size in descriptions.items() if size > DEFERRED_STUB_DESCRIPTION_CAP}
    assert not fat, f"存根描述超限，请给工具补 summary= 或压缩描述：{fat}"
