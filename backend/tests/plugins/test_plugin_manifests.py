"""共享插件清单与真实注册表：清单可用、预算达标、零行为变化（设计 §12、§13、§16）。

前一组用例跑在真实的共享清单与真实工具注册表上，用来挡住四类回归：
清单写错工具名、工具从 main 移除后清单没跟上、清单膨胀超出预算、项目未开放时
机制意外介入。
"""

import json
from pathlib import Path

import pytest

import app.agent.plugins.loader as loader_module
from app.agent.plugins.loader import (
    SHARED_MANIFESTS_DIR,
    _load_manifest_file,
    _registered_tool_schema,
    load_plugin_catalog,
)
from app.agent.plugins.models import (
    HOST_TOOL_SCHEMA_TOTAL_CAP,
    PLUGIN_RESIDENT_SCHEMA_CHAR_CAP,
    PluginRisk,
    schema_chars,
)
from app.agent.plugins.runtime import host_initial_schema_budget, resolve_enabled_plugins
from app.agent.tool_adapter import (
    DEFERRED_STUB_SCHEMA_CHAR_FLOOR,
    get_tool_schemas,
    make_stub_schema,
)
from app.project_config.loader import repository_root
from app.project_config.models import PluginsManifest, ProjectContext

# 清单 id 是稳定标识（设计 §3.1）；这份名单即 main 上共享插件的权威集合。
SHARED_PLUGIN_IDS = frozenset(
    {
        "air_monitoring",
        "meteorology",
        "knowledge_base",
        "compute",
        "charts",
        "report_package",
        "report_publish",
        "word_document",
        "spreadsheet",
        "presentation",
        "gis_spatial",
    }
)
# 设计 §13：对助手开放的共享插件（gis_spatial 仅定义、暂不开放）。
ASSISTANT_PLUGINS = SHARED_PLUGIN_IDS - {"gis_spatial"}

# 注册受环境变量或项目声明门控的工具：本地/CI 未必具备，不当作清单错误。
#   execute_sql_query 需要 XCAI_SQL_PASSWORD；
#   analyze_city_pollutant_rankings 由项目在 backend.tools 中声明才注册。
REGISTRY_GATED_TOOLS = frozenset({"execute_sql_query", "analyze_city_pollutant_rankings"})

# 守门口径，与 tests/test_agent_mode_context_budget.py 的 MODE_TOOL_TOTAL_CAP 一致。
STUB_SCHEMA_CAP = 3_000


def _tool_schema(tool_name):
    """真实注册表；门控工具在未注册时给一个占位 schema，让预算断言不依赖环境。"""
    schema = _registered_tool_schema(tool_name)
    if schema is None and tool_name in REGISTRY_GATED_TOOLS:
        return {"name": tool_name, "description": "注册受环境门控", "parameters": {"type": "object", "properties": {}}}
    return schema


def _shared_manifests():
    return {
        path.stem: _load_manifest_file(path, path.stem)[0]
        for path in sorted(SHARED_MANIFESTS_DIR.glob("*.yaml"))
    }


def _project_ids():
    projects = repository_root() / "projects"
    return sorted(path.name for path in projects.iterdir() if (path / "project.yaml").is_file())


def _open_all_shared_plugins(monkeypatch, enabled=ASSISTANT_PLUGINS):
    """叠加"开放全部共享插件"的项目声明，清单内容不变。

    固定到 default 项目：本组守的是**共享目录**的可用性与预算。项目分支可以用
    项目清单整体替换同名共享清单（如广东的空气/气象工具集更大），那是项目自己的
    预算约束，由项目侧测试守护，不应让共享守门随 ambient project 漂移。
    """
    real = loader_module.load_project_context

    def fake(project_id, *, repo_root=None):
        context = real(project_id, repo_root=repo_root)
        backend = context.manifest.backend.model_copy(
            update={"plugins": PluginsManifest(host_modes=["assistant"], enabled=sorted(enabled))}
        )
        manifest = context.manifest.model_copy(update={"backend": backend})
        return ProjectContext(
            manifest=manifest,
            module_manifests=context.module_manifests,
            enabled_modules=context.enabled_modules,
        )

    monkeypatch.setattr(loader_module, "load_project_context", fake)
    return load_plugin_catalog("default", tool_schema=_tool_schema)


def _active_project_id():
    from config.settings import settings

    return settings.project_id


# ---------------------------------------------------------------- 清单本身


def test_shared_plugins_are_exactly_the_designed_set():
    manifests = _shared_manifests()

    assert set(manifests) == SHARED_PLUGIN_IDS
    assert all(manifest is not None for manifest in manifests.values())


def test_every_manifest_tool_is_registered_on_main():
    """共享清单只写跨项目可注册的工具；项目专属工具由项目 extensions 补入。"""
    unknown = {}

    for plugin_id, manifest in _shared_manifests().items():
        for tool_name in manifest.all_tools:
            if tool_name not in REGISTRY_GATED_TOOLS and _registered_tool_schema(tool_name) is None:
                unknown.setdefault(plugin_id, []).append(tool_name)

    assert unknown == {}, f"清单引用了 main 上未注册的工具: {unknown}"


def test_gated_tools_are_really_gated_not_misspelled():
    # 门控名单不是拼写错误的藏身处：这些工具在 tools 包里必须有定义。
    tools_package = repository_root() / "backend" / "app" / "tools"
    for tool_name in REGISTRY_GATED_TOOLS:
        assert any(
            f'"{tool_name}"' in path.read_text(encoding="utf-8")
            for path in tools_package.rglob("*.py")
        ), f"{tool_name} 在 app/tools 下找不到定义"


def test_publish_risk_is_limited_to_the_plugin_that_publishes():
    """读数据与对外发布不在同一个插件里（设计 §2 判据 1）：发布必须逐次确认。"""
    by_id = _shared_manifests()

    assert by_id["report_publish"].risk is PluginRisk.PUBLISH
    assert by_id["report_publish"].all_tools == ("publish_report",)
    assert by_id["report_package"].risk is PluginRisk.WRITE
    assert by_id["report_package"].all_tools == ("create_report_package",)
    assert [plugin_id for plugin_id, manifest in by_id.items() if manifest.risk is PluginRisk.PUBLISH] == [
        "report_publish"
    ]
    assert by_id["report_publish"].requires == ["report_package"]


def test_gis_spatial_is_defined_but_not_default_enabled():
    manifest = _shared_manifests()["gis_spatial"]

    assert manifest.default_enabled is False


# ---------------------------------------------------------------- 零行为变化


def test_default_and_unconfigured_projects_keep_plugins_off():
    """仅对未开放的项目断言空目录，项目分支可自行声明试点。"""
    assert loader_module.load_project_context("default").manifest.backend.plugins is None
    for project_id in _project_ids():
        if loader_module.load_project_context(project_id).manifest.backend.plugins is not None:
            continue
        catalog = load_plugin_catalog(project_id)

        assert catalog.declared is False, project_id
        assert catalog.plugins == () and catalog.unavailable == (), project_id


# ---------------------------------------------------------------- 开放后的可用性与预算


def test_all_shared_plugins_are_available_when_the_project_opts_in(monkeypatch):
    catalog = _open_all_shared_plugins(monkeypatch)

    assert catalog.host_modes == ("assistant",)
    assert {plugin.id for plugin in catalog.plugins} == ASSISTANT_PLUGINS
    shared_unavailable = [
        (item.id, item.reason.value) for item in catalog.unavailable if item.id in SHARED_PLUGIN_IDS
    ]
    assert shared_unavailable == [("gis_spatial", "not_enabled")]
    # 依赖在前、同层按 id：report_package 的 compute/charts 必须排在它前面
    order = [plugin.id for plugin in catalog.plugins]
    assert order.index("compute") < order.index("report_package")
    assert order.index("charts") < order.index("report_package")
    assert order.index("report_package") < order.index("report_publish")


def test_each_plugin_fits_its_own_resident_budget(monkeypatch):
    catalog = _open_all_shared_plugins(monkeypatch, enabled=SHARED_PLUGIN_IDS)

    for plugin in catalog.plugins:
        assert plugin.resident_schema_chars <= PLUGIN_RESIDENT_SCHEMA_CHAR_CAP, plugin.id
        # deferred 默认档（设计 §13 锚点原则）：resident 是 alwaysLoad 逃生舱，
        # 只放高频锚点与 ≤600 字符存根豁免线以下的小工具，至多 3 个。
        assert len(plugin.resident) <= 3, plugin.id
        assert len(plugin.resident) + len(plugin.deferred) <= 25, plugin.id


def test_enabled_plugins_and_host_base_fit_the_total_budget(monkeypatch):
    catalog = _open_all_shared_plugins(monkeypatch)
    base_chars, search_chars = host_initial_schema_budget("assistant")
    assert base_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP

    for overrides in (None, dict.fromkeys(SHARED_PLUGIN_IDS, True)):
        resolution = resolve_enabled_plugins(
            catalog, overrides, host_schema_chars=base_chars, tool_search_extra_chars=search_chars,
        )
        assert {plugin.id for plugin in resolution.enabled.plugins} == ASSISTANT_PLUGINS
        assert resolution.over_budget == () and not resolution.blocked_dependencies
        assert resolution.base_schema_chars + resolution.plugins_schema_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP


def test_resident_tools_get_full_schemas_in_the_host_mode(monkeypatch):
    catalog = _open_all_shared_plugins(monkeypatch)
    enabled = resolve_enabled_plugins(catalog, None).enabled
    names = [*enabled.resident_tools, *enabled.deferred_tools]

    schemas = {schema["name"]: schema for schema in get_tool_schemas(mode="assistant", allowed_tool_names=names)}

    # 登记在册的插件工具都拿得到 schema（门控工具除外），且与预算统计的体积一致
    measured = sum(
        schema_chars(schemas[name])
        for name in enabled.resident_tools
        if name not in REGISTRY_GATED_TOOLS
    )
    assert measured <= enabled.resident_schema_chars
    for name in enabled.resident_tools:
        if name not in REGISTRY_GATED_TOOLS:
            assert name in schemas, name


def test_every_deferred_tool_is_worth_stubbing_and_fits_the_stub_budget(monkeypatch):
    catalog = _open_all_shared_plugins(monkeypatch)
    enabled = resolve_enabled_plugins(catalog, None).enabled
    schemas = {
        schema["name"]: schema
        for schema in get_tool_schemas(mode="assistant", allowed_tool_names=list(enabled.deferred_tools))
    }

    for name in enabled.deferred_tools:
        if name not in schemas:
            continue  # 注册受环境门控的工具，当前环境未注册
        full_chars = schema_chars(schemas[name])
        if full_chars <= DEFERRED_STUB_SCHEMA_CHAR_FLOOR:
            # ≤600 字符的小工具声明进 deferred 合法：存根豁免让它保持全 schema
            # （事实常驻、不付检索往返），默认档下不强制挪回 resident。
            continue
        assert schema_chars(make_stub_schema(schemas[name])) <= STUB_SCHEMA_CAP, name


def test_tool_partition_matches_the_schema_size_guideline(monkeypatch):
    """锚点原则（设计 §13）：deferred 是默认档，resident 只放高频锚点与
    ≤600 字符小工具；常驻单工具不超过 4K 字符。"""
    catalog = _open_all_shared_plugins(monkeypatch)

    for plugin in catalog.plugins:
        schemas = {
            schema["name"]: schema
            for schema in get_tool_schemas(mode="assistant", allowed_tool_names=list(plugin.resident))
        }
        for name in plugin.resident:
            if name in REGISTRY_GATED_TOOLS:
                continue
            assert schema_chars(schemas[name]) <= 4_000, f"{plugin.id}.{name} 作为常驻工具过大"


def test_json_view_of_the_catalog_is_stable(monkeypatch):
    first = _open_all_shared_plugins(monkeypatch)
    second = _open_all_shared_plugins(monkeypatch)

    def snapshot(catalog):
        return [
            (plugin.id, plugin.resident, plugin.deferred, plugin.resident_schema_chars, plugin.base_enabled)
            for plugin in catalog.plugins
        ]

    assert snapshot(first) == snapshot(second)
    assert json.dumps(snapshot(first), ensure_ascii=False) == json.dumps(snapshot(second), ensure_ascii=False)


def test_path_layout_matches_the_design():
    plugins_dir = SHARED_MANIFESTS_DIR.parent

    assert plugins_dir == Path(loader_module.__file__).resolve().parent
    assert plugins_dir.name == "plugins" and plugins_dir.parent.name == "agent"
    assert sorted(path.name for path in plugins_dir.glob("*.py")) == [
        "__init__.py",
        "loader.py",
        "models.py",
        "publish_approval.py",
        "runtime.py",
    ]
