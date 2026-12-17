from pathlib import Path

from app.agent.plugins.loader import load_plugin_catalog
from app.agent.plugins.models import PLUGIN_RESIDENT_SCHEMA_CHAR_CAP
from app.agent.plugins.runtime import resolve_host_plugins
from app.project_config.loader import load_project_context

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_jiangxi_assistant_catalog_and_unified_entry_are_available():
    context = load_project_context("jiangxi", repo_root=REPO_ROOT)
    declared = context.manifest.backend.plugins
    catalog = load_plugin_catalog("jiangxi", repo_root=REPO_ROOT)

    assert declared is not None
    assert declared.host_modes == ["assistant"]
    assert catalog.host_modes == ("assistant",)

    all_enabled = set(declared.enabled)
    unavailable_enabled = {item.id for item in catalog.unavailable} & all_enabled
    assert not unavailable_enabled, catalog.unavailable
    noise_general = next(entry for entry in catalog.entries if entry.id == "noise_general")
    assert set(noise_general.plugins) == all_enabled
    assert set(noise_general.default_enabled) == all_enabled

    plugin_tools = {
        name
        for plugin in catalog.plugins
        for name in plugin.manifest.all_tools
    }
    assert {
        "get_jiangxi_noise_data",
        "get_jiangxi_noise_statistics",
        "search_jiangxi_noise_apis",
        "call_jiangxi_noise_api",
        "knowledge_qa_workflow",
        "create_report_package",
    } <= plugin_tools
    assert "publish_report" not in plugin_tools
    assert not plugin_tools & set(context.manifest.backend.disabled_tools)

    resolution = resolve_host_plugins("assistant", None, project_id="jiangxi", entry_id="noise_general")
    assert resolution is not None
    assert {plugin.id for plugin in resolution.enabled.plugins} == all_enabled
    assert not resolution.over_budget
    for plugin in resolution.enabled.plugins:
        assert plugin.resident_schema_chars <= PLUGIN_RESIDENT_SCHEMA_CHAR_CAP


def test_jiangxi_floating_assistant_is_the_project_default():
    context = load_project_context("jiangxi", repo_root=REPO_ROOT)

    assert "assistant" in context.manifest.frontend.agent_modes
    assert context.manifest.frontend.default_agent_mode == "assistant"
    assert context.manifest.frontend.features.get("assistant_floating") is True
