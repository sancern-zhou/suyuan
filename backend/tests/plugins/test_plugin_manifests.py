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
# 2026-12-07 全量工具目录：除宿主基础集外每个已注册工具都归属一个插件，共享
# 清单相应从 11 个扩到 21 个。新增的 10 个全部 default_enabled: false——只写
# main 上对助手可见的注册工具；项目门控、或在 main 隐藏名单里的工具放项目
# 清单（如广东 5 分钟取数、组分计算 analysis_computation）。
# environment_satellite 声明后其三个工具被 main 注册表清理判定死面摘除
# （2026-12-07 chore(tools)），包随之下线，待有存活工具再重新声明。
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
        # ---- 2026-12-07 全量工具目录新增 ----
        "knowledge_ingest",
        "document_parsing",
        "visual_artifacts",
        "task_coordination",
        "developer_tools",
        "personal_memory",
        "platform_ops",
        "social_messaging",
        "regional_business_data",
        "enforcement_exam",
    }
)
# 全量目录新增的包：只声明、默认不装载。
FULL_CATALOG_PLUGIN_IDS = frozenset(
    {
        "knowledge_ingest",
        "document_parsing",
        "visual_artifacts",
        "task_coordination",
        "developer_tools",
        "personal_memory",
        "platform_ops",
        "social_messaging",
        "regional_business_data",
        "enforcement_exam",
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


def test_trajectory_analysis_timeout_exceeds_its_own_client_budget():
    """轨迹分析的包装层超时必须大于客户端内部预算，否则正常慢调用注定被杀。

    NOAA HYSPLIT 客户端自带 6 步串行 HTTP（单请求 180s、重试 3 次）加最长 120s
    轮询等待；2026-12-16 生产实测成功的调用最长 323s，而默认 120s 把 6/12 次
    精确掐断（p50=120s 即半数死于超时）。
    """
    manifest = _shared_manifests()["meteorology"]
    assert manifest.tools_timeout.get("meteorological_trajectory_analysis") == 600


def test_full_catalog_packs_are_declared_but_not_default_enabled():
    """全量目录新增的包：声明存在、默认不装载、不带 resident（全部 deferred 存根），
    是否生效只看项目 enabled 与用户开关。"""
    manifests = _shared_manifests()

    assert FULL_CATALOG_PLUGIN_IDS <= set(manifests)
    for plugin_id in FULL_CATALOG_PLUGIN_IDS:
        manifest = manifests[plugin_id]
        assert manifest.default_enabled is False, plugin_id
        assert manifest.tools.resident == [], plugin_id
        assert manifest.requires == [], plugin_id


def test_gated_tools_are_really_gated_not_misspelled():
    # 门控名单不是拼写错误的藏身处：这些工具在 tools 包里必须有定义。
    tools_package = repository_root() / "backend" / "app" / "tools"
    for tool_name in REGISTRY_GATED_TOOLS:
        assert any(
            f'"{tool_name}"' in path.read_text(encoding="utf-8")
            for path in tools_package.rglob("*.py")
        ), f"{tool_name} 在 app/tools 下找不到定义"


def test_publish_risk_is_limited_to_the_plugins_that_publish():
    """读数据与对外发布不在同一个插件里（设计 §2 判据 1）：发布必须逐次确认。

    publish 风格会让包内**每个**工具逐次确认，所以 publish 包里只能放"对外发送"
    类工具；社交定时任务、历史对话检索这类非外发工具不进 social_messaging。
    """
    by_id = _shared_manifests()

    assert by_id["report_publish"].risk is PluginRisk.PUBLISH
    assert by_id["report_publish"].all_tools == ("publish_report",)
    assert by_id["report_package"].risk is PluginRisk.WRITE
    assert by_id["report_package"].all_tools == ("create_report_package",)
    assert by_id["social_messaging"].risk is PluginRisk.PUBLISH
    assert set(by_id["social_messaging"].all_tools) == {
        "send_notification", "broadcast_social_users",
    }
    publishers = [
        plugin_id for plugin_id, manifest in sorted(by_id.items())
        if manifest.risk is PluginRisk.PUBLISH
    ]
    assert publishers == ["report_publish", "social_messaging"]
    assert by_id["report_publish"].requires == ["report_package"]
    # 非外发工具不得落在 publish 包里（否则每次调用都要用户确认）。
    for plugin_id in ("social_messaging", "report_publish"):
        assert not set(by_id[plugin_id].all_tools) & {"schedule_task", "search_history"}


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


def test_default_shared_packs_and_host_base_fit_the_total_budget(monkeypatch):
    """默认装载的共享包 + 基础集：预算内、零裁剪、无依赖阻断。"""
    catalog = _open_all_shared_plugins(monkeypatch)
    base_chars, search_chars = host_initial_schema_budget("assistant")
    assert base_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP

    resolution = resolve_enabled_plugins(
        catalog, None, host_schema_chars=base_chars, tool_search_extra_chars=search_chars,
    )
    assert resolution.over_budget == () and not resolution.blocked_dependencies
    assert resolution.base_schema_chars + resolution.plugins_schema_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP


def test_all_shared_packs_on_is_trimmed_back_inside_the_budget(monkeypatch):
    """全量工具目录（2026-12-07）后，"全部共享包同时打开"必然超过 65K。

    此前这里断言全开也零裁剪——那是共享清单只有 11 个包时的产物。预算的设计
    行为（设计 §12）是：按依赖拓扑序从后向前丢弃，结果回到预算内，且**保留的
    插件不会失去依赖**。本用例守住这三条，而不是假装全开放得下。
    """
    catalog = _open_all_shared_plugins(monkeypatch)
    base_chars, search_chars = host_initial_schema_budget("assistant")

    resolution = resolve_enabled_plugins(
        catalog, dict.fromkeys(SHARED_PLUGIN_IDS, True),
        host_schema_chars=base_chars, tool_search_extra_chars=search_chars,
    )
    assert base_chars + resolution.plugins_schema_chars <= HOST_TOOL_SCHEMA_TOTAL_CAP
    assert not resolution.blocked_dependencies
    # 只裁用户这次打开的包；有裁剪必须留痕，不静默。
    assert set(resolution.over_budget) <= ASSISTANT_PLUGINS
    loaded = {plugin.id for plugin in resolution.enabled.plugins}
    if loaded < ASSISTANT_PLUGINS:
        assert resolution.over_budget
    # 依赖被裁掉时，依赖它的包必须已经不在保留集里。
    for plugin in resolution.enabled.plugins:
        assert set(plugin.requires) <= loaded, plugin.id


def test_all_shared_deferred_tools_fit_the_stub_budget(monkeypatch):
    """全量目录新增包在默认解析里不装载，存根预算守门要看"全开"时的 deferred：
    任一工具存根不得超过 3K，否则 tool_search 检索目录会被单个工具撑大。"""
    catalog = _open_all_shared_plugins(monkeypatch)
    base_chars, search_chars = host_initial_schema_budget("assistant")
    resolution = resolve_enabled_plugins(
        catalog, dict.fromkeys(SHARED_PLUGIN_IDS, True),
        host_schema_chars=base_chars, tool_search_extra_chars=search_chars,
    )
    schemas = {
        schema["name"]: schema
        for schema in get_tool_schemas(
            mode="assistant", allowed_tool_names=list(resolution.enabled.deferred_tools)
        )
    }

    for name in resolution.enabled.deferred_tools:
        if name not in schemas:
            continue  # 注册受环境门控的工具，当前环境未注册
        full_chars = schema_chars(schemas[name])
        if full_chars <= DEFERRED_STUB_SCHEMA_CHAR_FLOOR:
            continue
        assert schema_chars(make_stub_schema(schemas[name])) <= STUB_SCHEMA_CAP, name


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


def test_compute_switch_keeps_host_owned_read_data_out_of_manifest(monkeypatch):
    """read_data 自 8f4f842e5 起归宿主模式白名单，插件不得再声明。

    compute.yaml 曾在 deferred 声明 read_data；宿主白名单收编后所有权冲突让
    整个 compute 被判 invalid_manifest，连带 execute_python/write_file/
    search_files 与依赖它的 report_package 链路全部下线（2026-12-18 事故）。
    """
    catalog = _open_all_shared_plugins(monkeypatch)
    compute = next(plugin for plugin in catalog.plugins if plugin.id == "compute")
    assert "read_data" not in (*compute.resident, *compute.deferred)
    on = resolve_enabled_plugins(catalog, {"compute": True}).enabled
    off = resolve_enabled_plugins(catalog, {"compute": False}).enabled
    # read_data 由宿主白名单提供，不随 compute 开关消失
    assert on.plugin_id_for("read_data") is None
    assert off.plugin_id_for("read_data") is None
    # compute 自身工具不受影响
    assert "execute_python" in on.resident_tools
    assert "execute_python" not in off.resident_tools + off.deferred_tools
