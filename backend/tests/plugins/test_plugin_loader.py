"""插件目录加载：不变式 I1–I6、可用性三事实、项目替换与扩展（设计 §3.2、§4、§15）。

用例全部跑在隔离仓库上（见 conftest），只有「宿主基础集互斥」读取真实的
助手白名单。
"""

import pytest

from app.agent.plugins.models import UnavailableReason, schema_chars
from app.project_config.loader import ProjectConfigError


def _unavailable(catalog):
    return {item.id: item for item in catalog.unavailable}


# ---------------------------------------------------------------- 未开放即零变化


def test_project_without_declaration_has_no_plugins(plugin_repo):
    catalog = plugin_repo.load()

    assert catalog.declared is False
    assert catalog.plugins == () and catalog.unavailable == ()
    assert catalog.host_modes == ()


def test_shared_manifests_are_ignored_until_project_opts_in(plugin_repo):
    plugin_repo.manifest("alpha")

    catalog = plugin_repo.load()

    assert catalog.plugins == () and catalog.unavailable == ()


# ---------------------------------------------------------------- 启用与默认值


def test_enabled_plugin_resolves_with_registered_tools(plugin_repo):
    plugin_repo.manifest("alpha", tools={"resident": ["alpha_read"], "deferred": ["alpha_lazy"]})
    plugin_repo.declare({"host_modes": ["assistant"], "enabled": ["alpha"]})

    catalog = plugin_repo.load()
    (plugin,) = catalog.plugins

    assert catalog.host_modes == ("assistant",)
    assert catalog.unavailable == ()
    assert plugin.id == "alpha" and plugin.source == "shared" and plugin.extended is False
    assert plugin.resident == ("alpha_read",) and plugin.deferred == ("alpha_lazy",)
    assert plugin.base_enabled is True


def test_not_enabled_and_project_disabled_are_reported(plugin_repo):
    plugin_repo.manifest("alpha")
    plugin_repo.manifest("beta")
    plugin_repo.declare({"host_modes": ["assistant"], "enabled": ["alpha"], "disabled": ["beta"]})

    catalog = plugin_repo.load()

    assert [plugin.id for plugin in catalog.plugins] == ["alpha"]
    beta = _unavailable(catalog)["beta"]
    assert beta.reason is UnavailableReason.NOT_ENABLED
    assert "禁用" in beta.detail


def test_host_modes_default_to_assistant(plugin_repo):
    plugin_repo.manifest("alpha")
    plugin_repo.declare({"enabled": ["alpha"]})

    assert plugin_repo.load().host_modes == ("assistant",)


def test_project_default_list_wins_over_manifest_flag(plugin_repo):
    plugin_repo.manifest("alpha", default_enabled=False)
    plugin_repo.manifest("beta", default_enabled=True)
    plugin_repo.declare({"enabled": ["alpha", "beta"], "default_enabled": ["alpha"]})

    catalog = plugin_repo.load()

    assert catalog.get("alpha").base_enabled is True
    assert catalog.get("beta").base_enabled is False


def test_omitted_project_default_falls_back_to_manifest_flag(plugin_repo):
    plugin_repo.manifest("alpha", default_enabled=False)
    plugin_repo.manifest("beta")
    plugin_repo.declare({"enabled": ["alpha", "beta"]})

    catalog = plugin_repo.load()

    assert catalog.get("alpha").base_enabled is False
    assert catalog.get("beta").base_enabled is True


# ---------------------------------------------------------------- 项目替换与扩展


def test_project_manifest_replaces_shared_one(plugin_repo):
    plugin_repo.manifest("alpha", name="共享", tools={"resident": ["shared_tool"]})
    plugin_repo.register("project_tool")
    plugin_repo.write_yaml(
        plugin_repo.project_dir / "plugins" / "alpha" / "plugin.yaml",
        {
            "id": "alpha", "name": "项目", "description": "项目清单", "version": 1,
            "risk": "read", "tools": {"resident": ["project_tool"]},
        },
    )
    plugin_repo.declare({"enabled": ["alpha"]})

    catalog = plugin_repo.load()
    (plugin,) = catalog.plugins

    assert plugin.source == "project"
    assert plugin.manifest.name == "项目"
    assert plugin.resident == ("project_tool",)


def test_extension_merges_tools_and_project_tier_wins(plugin_repo):
    plugin_repo.manifest("alpha", tools={"resident": ["alpha_read"], "deferred": ["alpha_lazy"]})
    plugin_repo.register("ext_tool")
    plugin_repo.register("ext_lazy")
    plugin_repo.declare(
        {
            "enabled": ["alpha"],
            "extensions": {"alpha": {"resident": ["ext_tool", "alpha_lazy"], "deferred": ["ext_lazy"]}},
        }
    )

    catalog = plugin_repo.load()
    (plugin,) = catalog.plugins

    assert plugin.extended is True
    # 扩展工具在前，共享工具在后；共享的 deferred 工具被项目提升为 resident
    assert plugin.resident == ("ext_tool", "alpha_lazy", "alpha_read")
    assert plugin.deferred == ("ext_lazy",)


def test_extension_targeting_unknown_plugin_is_invalid(plugin_repo):
    plugin_repo.declare({"enabled": [], "extensions": {"ghost": {"resident": ["ghost_tool"]}}})

    ghost = _unavailable(plugin_repo.load())["ghost"]

    assert ghost.reason is UnavailableReason.INVALID_MANIFEST
    assert "unknown plugin" in ghost.detail


def test_extension_beyond_scale_is_invalid(plugin_repo):
    plugin_repo.manifest("alpha", tools={"resident": [f"t{i}" for i in range(8)]})
    for index in range(5):
        plugin_repo.register(f"e{index}")
    plugin_repo.declare(
        {"enabled": ["alpha"], "extensions": {"alpha": {"resident": [f"e{i}" for i in range(5)]}}}
    )

    alpha = _unavailable(plugin_repo.load())["alpha"]

    assert alpha.reason is UnavailableReason.INVALID_MANIFEST
    assert "extension" in alpha.detail


# ---------------------------------------------------------------- 清单本身写错


@pytest.mark.parametrize(
    "body",
    [
        "id: [unterminated",
        "not: a-plugin",
        "id: alpha\nname: x\n",  # 缺必填字段
        "id: alpha\nname: 测试\ndescription: 测试\nversion: 1\nrisk: read\n"
        "tools:\n  resident: [alpha_tool]\nprompt: 你是……\n",  # 未知字段
    ],
)
def test_broken_manifest_only_removes_that_plugin(plugin_repo, body):
    (plugin_repo.shared / "alpha.yaml").write_text(body, encoding="utf-8")
    plugin_repo.manifest("beta")
    plugin_repo.declare({"enabled": ["alpha", "beta"]})

    catalog = plugin_repo.load()

    assert [plugin.id for plugin in catalog.plugins] == ["beta"]
    assert _unavailable(catalog)["alpha"].reason is UnavailableReason.INVALID_MANIFEST


def test_manifest_id_must_match_file_name(plugin_repo):
    (plugin_repo.shared / "beta.yaml").write_text(
        "id: alpha\nname: 测试\ndescription: 测试\nversion: 1\nrisk: read\n"
        "tools:\n  resident: [alpha_tool]\n",
        encoding="utf-8",
    )
    plugin_repo.declare({"enabled": ["beta"]})

    beta = _unavailable(plugin_repo.load())["beta"]

    assert beta.reason is UnavailableReason.INVALID_MANIFEST
    assert "does not match" in beta.detail


# ---------------------------------------------------------------- 不变式 I1–I5


def test_i1_tool_belongs_to_at_most_one_plugin(plugin_repo):
    plugin_repo.manifest("alpha", tools={"resident": ["shared_tool"]})
    plugin_repo.manifest("beta", tools={"resident": ["beta_tool"], "deferred": ["shared_tool", "beta_only"]})
    plugin_repo.declare({"enabled": ["alpha", "beta"]})

    catalog = plugin_repo.load()

    # id 排序在前的声明方保留工具，后者整体不可用（不留部分组件）
    assert [plugin.id for plugin in catalog.plugins] == ["alpha"]
    assert catalog.get("alpha").resident == ("shared_tool",)
    beta = _unavailable(catalog)["beta"]
    assert beta.reason is UnavailableReason.INVALID_MANIFEST
    assert "'shared_tool'" in beta.detail and "'alpha'" in beta.detail


def test_i2_plugin_tools_cannot_overlap_host_base(plugin_repo):
    from app.agent.prompts.tool_registry import get_tools_by_mode

    base_tool = sorted(get_tools_by_mode("assistant"))[0]
    plugin_repo.manifest("alpha", tools={"resident": ["alpha_read"], "deferred": [base_tool]})
    plugin_repo.declare({"host_modes": ["assistant"], "enabled": ["alpha"]})

    alpha = _unavailable(plugin_repo.load())["alpha"]

    assert alpha.reason is UnavailableReason.INVALID_MANIFEST
    assert "host mode 'assistant'" in alpha.detail and base_tool in alpha.detail


def test_non_assistant_only_configuration_has_no_active_catalog(plugin_repo):
    plugin_repo.manifest("alpha")
    plugin_repo.declare({"host_modes": ["expert"], "enabled": ["alpha"]})

    catalog = plugin_repo.load()

    assert catalog.declared is False
    assert catalog.host_modes == catalog.plugins == catalog.unavailable == ()


def test_mixed_host_configuration_checks_only_assistant_overlap(plugin_repo):
    from app.agent.plugins.loader import FORBIDDEN_PLUGIN_TOOL_NAMES
    from app.agent.prompts.tool_registry import (
        AGENT_HIDDEN_TOOL_NAMES, AGENT_INTERNAL_TOOL_NAMES, get_tools_by_mode,
    )

    expert_only = sorted(
        set(get_tools_by_mode("expert")) - set(get_tools_by_mode("assistant"))
        - FORBIDDEN_PLUGIN_TOOL_NAMES - AGENT_HIDDEN_TOOL_NAMES - AGENT_INTERNAL_TOOL_NAMES - {"spawn"}
    )
    plugin_repo.manifest("alpha", tools={"resident": [expert_only[0]]})
    plugin_repo.declare({"host_modes": ["expert", "assistant"], "enabled": ["alpha"]})

    catalog = plugin_repo.load()

    assert catalog.host_modes == ("assistant",)
    assert [plugin.id for plugin in catalog.plugins] == ["alpha"]


def test_unknown_host_mode_is_a_project_config_error(plugin_repo):
    plugin_repo.manifest("alpha")
    plugin_repo.declare({"host_modes": ["no_such_mode"], "enabled": ["alpha"]})

    with pytest.raises(ProjectConfigError, match="no_such_mode"):
        plugin_repo.load()


@pytest.mark.parametrize("reserved", ["call_sub_agent", "tool_search", "submit_result", "render_report_package"])
def test_i4_reserved_tools_cannot_belong_to_a_plugin(plugin_repo, reserved):
    plugin_repo.manifest("alpha", tools={"resident": ["alpha_read"], "deferred": [reserved]})
    plugin_repo.declare({"enabled": ["alpha"]})

    alpha = _unavailable(plugin_repo.load())["alpha"]

    assert alpha.reason is UnavailableReason.INVALID_MANIFEST
    assert "reserved for the host" in alpha.detail


@pytest.mark.parametrize("memory_tool", ["remember_fact", "replace_memory", "remove_memory"])
def test_i4_memory_tools_cannot_return_through_a_plugin(plugin_repo, memory_tool):
    """记忆三件套只供后台整合器使用：插件不能把它们声明回交互面。"""
    plugin_repo.manifest("alpha", tools={"resident": [memory_tool]})
    plugin_repo.declare({"enabled": ["alpha"]})

    alpha = _unavailable(plugin_repo.load())["alpha"]

    assert alpha.reason is UnavailableReason.INVALID_MANIFEST
    assert "reserved for the host" in alpha.detail


def test_i3_requires_must_point_at_declared_plugins(plugin_repo):
    plugin_repo.manifest("alpha", requires=["ghost"])
    plugin_repo.declare({"enabled": ["alpha"]})

    alpha = _unavailable(plugin_repo.load())["alpha"]

    assert alpha.reason is UnavailableReason.INVALID_MANIFEST
    assert "undeclared" in alpha.detail


def test_i3_circular_requires_invalidate_every_plugin_in_the_cycle(plugin_repo):
    plugin_repo.manifest("alpha", requires=["gamma"])
    plugin_repo.manifest("beta", requires=["alpha"])
    plugin_repo.manifest("gamma", requires=["alpha"])
    plugin_repo.declare({"enabled": ["alpha", "beta", "gamma"]})

    unavailable = _unavailable(plugin_repo.load())

    # alpha -> gamma -> alpha 成环，两者不可用；beta 只依赖成环方，可用性另算
    assert set(unavailable) == {"alpha", "gamma", "beta"}
    assert unavailable["alpha"].reason is UnavailableReason.INVALID_MANIFEST
    assert "circular" in unavailable["alpha"].detail
    assert unavailable["gamma"].reason is UnavailableReason.INVALID_MANIFEST
    assert unavailable["beta"].reason is UnavailableReason.DEPENDENCY_UNAVAILABLE


def test_i5_skills_must_be_published_and_may_be_shared_across_plugins(plugin_repo):
    plugin_repo.manifest("alpha", skills=["missing_skill"])
    plugin_repo.declare({"enabled": ["alpha"]})

    alpha = _unavailable(plugin_repo.load(skill_ids=lambda: frozenset()))["alpha"]

    assert alpha.reason is UnavailableReason.INVALID_MANIFEST
    assert "not published" in alpha.detail

    # 技能是独立资源：同一技能可被多个插件声明，两个插件都可用，
    # 目录装配时按技能去重（见 tests/plugins/test_skill_catalog.py）。
    plugin_repo.manifest("alpha", skills=["shared_skill"])
    plugin_repo.manifest("beta", skills=["shared_skill", "beta_skill"])
    plugin_repo.declare({"enabled": ["alpha", "beta"]})

    catalog = plugin_repo.load(skill_ids=lambda: frozenset({"shared_skill", "beta_skill"}))

    assert [plugin.id for plugin in catalog.plugins] == ["alpha", "beta"]
    assert catalog.unavailable == ()


# ---------------------------------------------------------------- 可用性：工具与预算


def test_missing_resident_tool_makes_plugin_unavailable(plugin_repo):
    plugin_repo.manifest("alpha", tools={"resident": ["alpha_read", "gone_tool"]})
    plugin_repo.schemas.pop("gone_tool")
    plugin_repo.declare({"enabled": ["alpha"]})

    alpha = _unavailable(plugin_repo.load())["alpha"]

    assert alpha.reason is UnavailableReason.TOOL_MISSING
    assert "gone_tool" in alpha.detail


def test_missing_deferred_tool_is_dropped_without_affecting_the_plugin(plugin_repo):
    plugin_repo.manifest("alpha", tools={"resident": ["alpha_read"], "deferred": ["lazy_a", "gone_tool"]})
    plugin_repo.schemas.pop("gone_tool")
    plugin_repo.declare({"enabled": ["alpha"]})

    catalog = plugin_repo.load()

    assert catalog.unavailable == ()
    assert catalog.get("alpha").deferred == ("lazy_a",)


def test_all_deferred_tools_missing_makes_plugin_unavailable(plugin_repo):
    # deferred 默认档下的空壳规则：剪裁后一个可用工具都不剩的插件按缺工具
    # 处理，不允许"已启用但零可调用面"的静默空壳。
    plugin_repo.manifest("alpha", tools={"deferred": ["lazy_a", "gone_tool"]})
    plugin_repo.schemas.pop("gone_tool")
    plugin_repo.schemas.pop("lazy_a")
    plugin_repo.declare({"enabled": ["alpha"]})

    alpha = _unavailable(plugin_repo.load())["alpha"]

    assert alpha.reason is UnavailableReason.TOOL_MISSING
    assert "gone_tool" in alpha.detail


def test_all_deferred_manifest_resolves_when_tools_are_registered(plugin_repo):
    # resident 为空的合法清单：插件可用、全部工具进 deferred 档。
    plugin_repo.manifest("alpha", tools={"deferred": ["lazy_a", "lazy_b"]})
    plugin_repo.declare({"enabled": ["alpha"]})

    catalog = plugin_repo.load()

    assert catalog.unavailable == ()
    plugin = catalog.get("alpha")
    assert plugin.resident == () and plugin.deferred == ("lazy_a", "lazy_b")


def test_project_disabled_tools_count_as_missing(plugin_repo):
    plugin_repo.manifest("alpha", tools={"resident": ["alpha_read"], "deferred": ["alpha_lazy"]})
    plugin_repo.declare({"enabled": ["alpha"]}, disabled_tools=["alpha_read"])

    alpha = _unavailable(plugin_repo.load())["alpha"]

    assert alpha.reason is UnavailableReason.TOOL_MISSING


def test_resident_schema_budget_is_per_plugin(plugin_repo):
    plugin_repo.manifest("alpha", tools={"resident": ["alpha_read"]})
    plugin_repo.schemas["alpha_read"]["description"] = "字" * 30_001
    plugin_repo.declare({"enabled": ["alpha"]})

    alpha = _unavailable(plugin_repo.load())["alpha"]

    assert alpha.reason is UnavailableReason.BUDGET_EXCEEDED


def test_initial_deferred_budget_uses_planner_stubs_and_exemptions(plugin_repo):
    from app.agent.tool_adapter import make_stub_schema

    plugin_repo.manifest("alpha", tools={"resident": ["full"], "deferred": ["small", "large", "gone"]})
    plugin_repo.schemas["large"]["parameters"]["properties"]["q"]["description"] = "参数" * 1_000
    plugin_repo.schemas.pop("gone")
    plugin_repo.declare({"enabled": ["alpha"]})

    plugin = plugin_repo.load().get("alpha")

    assert plugin.resident_schema_chars == schema_chars(plugin_repo.schemas["full"])
    assert plugin.deferred_schema_chars == (
        schema_chars(plugin_repo.schemas["small"]) + schema_chars(make_stub_schema(plugin_repo.schemas["large"]))
    )


@pytest.mark.parametrize("reason", [UnavailableReason.TOOL_MISSING, UnavailableReason.INVALID_MANIFEST,
                                    UnavailableReason.NOT_ENABLED, UnavailableReason.BUDGET_EXCEEDED])
def test_unavailable_dependency_propagates_transitively(plugin_repo, reason):
    path = plugin_repo.manifest("zeta")
    enabled = ["alpha", "middle", "zeta"]
    if reason is UnavailableReason.TOOL_MISSING:
        plugin_repo.schemas.pop("zeta_tool")
    elif reason is UnavailableReason.INVALID_MANIFEST:
        path.write_text("id: [broken", encoding="utf-8")
    elif reason is UnavailableReason.NOT_ENABLED:
        enabled.remove("zeta")
    else:
        plugin_repo.schemas["zeta_tool"]["description"] = "字" * 30_001
    plugin_repo.manifest("alpha", requires=["middle"])
    plugin_repo.manifest("middle", requires=["zeta"])
    plugin_repo.declare({"enabled": enabled})

    catalog = plugin_repo.load()
    unavailable = _unavailable(catalog)

    assert catalog.plugins == ()
    assert unavailable["zeta"].reason is reason
    assert unavailable["middle"].reason is UnavailableReason.DEPENDENCY_UNAVAILABLE
    assert "zeta" in unavailable["middle"].detail
    assert unavailable["alpha"].reason is UnavailableReason.DEPENDENCY_UNAVAILABLE
    assert "middle" in unavailable["alpha"].detail


def test_plugins_are_ordered_requires_first_then_by_id(plugin_repo):
    plugin_repo.manifest("zeta", requires=["alpha"])
    plugin_repo.manifest("beta", requires=["zeta"])
    plugin_repo.manifest("alpha")
    plugin_repo.declare({"enabled": ["beta", "zeta", "alpha"]})

    catalog = plugin_repo.load()

    assert [plugin.id for plugin in catalog.plugins] == ["alpha", "zeta", "beta"]


def test_unavailable_plugins_are_listed_not_swallowed(plugin_repo):
    plugin_repo.manifest("alpha", default_enabled=True)
    plugin_repo.manifest("beta")
    (plugin_repo.shared / "gamma.yaml").write_text("id: [broken", encoding="utf-8")
    plugin_repo.declare({"enabled": ["alpha", "gamma"]})

    catalog = plugin_repo.load()

    assert [item.to_dict()["id"] for item in catalog.unavailable] == ["beta", "gamma"]
    assert catalog.unavailable_reason("gamma").reason is UnavailableReason.INVALID_MANIFEST
    assert catalog.unavailable_reason("alpha") is None
    assert catalog.get("ghost") is None


def test_availability_follows_the_registry_between_loads(plugin_repo):
    """注册表相关的可用性每次加载重新判定，不被文件签名缓存冻结。"""
    plugin_repo.manifest("alpha")
    plugin_repo.declare({"enabled": ["alpha"]})

    assert [plugin.id for plugin in plugin_repo.load().plugins] == ["alpha"]
    plugin_repo.schemas.pop("alpha_tool")
    catalog = plugin_repo.load()

    assert catalog.plugins == ()
    assert _unavailable(catalog)["alpha"].reason is UnavailableReason.TOOL_MISSING

