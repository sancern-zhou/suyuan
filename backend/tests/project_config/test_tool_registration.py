from app.project_config.loader import load_project_context
from app.tools import GIS_TOOL_NAMES, create_global_tool_registry


def test_jiangxi_does_not_register_gis_tools():
    context = load_project_context("jiangxi")

    registry = create_global_tool_registry(context=context)

    assert GIS_TOOL_NAMES.isdisjoint(registry.list_tools())



def test_jiangxi_registers_its_noise_tools_only_for_jiangxi():
    context = load_project_context("jiangxi")
    assert "jiangxi-noise" in context.enabled_modules
    names = set(create_global_tool_registry(context=context).list_tools())
    noise = {name for name in context.manifest.backend.tools if "jiangxi_noise" in name}
    assert len(noise) == 11
    assert noise <= names
    default = create_global_tool_registry(context=load_project_context("default"))
    assert noise.isdisjoint(default.list_tools())
