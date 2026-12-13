"""插件清单模型：schema 级约束（设计 §3.1）。"""

import pytest
from pydantic import ValidationError

from app.agent.plugins.models import (
    MAX_DEFERRED_TOOLS,
    MAX_DESCRIPTION_CHARS,
    MAX_NAME_CHARS,
    MAX_PLUGIN_TOOLS,
    MAX_RESIDENT_TOOLS,
    MAX_TOOL_TIMEOUT_SECONDS,
    PluginManifest,
    PluginRisk,
)


def _manifest(**overrides):
    data = {
        "id": "demo",
        "name": "演示",
        "description": "演示插件",
        "version": 1,
        "risk": "read",
        "tools": {"resident": ["demo_tool"]},
    }
    data.update(overrides)
    return PluginManifest.model_validate(data)


def test_minimal_declaration_has_zcode_defaults():
    manifest = _manifest()
    assert manifest.risk is PluginRisk.READ
    assert manifest.default_enabled is True
    assert manifest.tools.deferred == []
    assert manifest.requires == [] and manifest.skills == []
    assert manifest.all_tools == ("demo_tool",)


def test_resident_is_optional_and_deferred_is_the_default_tier():
    # deferred 默认档（对标 ZCode shouldDefer）：resident 可为空——启用插件
    # 只进 tool_search 检索目录，不默认常驻全 schema；全空清单仍然拒绝。
    all_deferred = _manifest(tools={"deferred": ["d0", "d1"]})
    assert all_deferred.tools.resident == []
    assert all_deferred.all_tools == ("d0", "d1")
    with pytest.raises(ValidationError):
        _manifest(tools={"resident": [], "deferred": []})


@pytest.mark.parametrize("bad_id", ["Demo", "1abc", "a-b", "a", "x" * 49, "demo.plugin"])
def test_plugin_id_must_match_pattern(bad_id):
    with pytest.raises(ValidationError):
        _manifest(id=bad_id)


def test_plugin_is_a_capability_bundle_not_a_role():
    # 刻意不设人格、记忆、模型档位、专属界面与激活策略：未知字段一律拒绝。
    for field in ("prompt", "persona", "memory", "model", "ui", "activation", "system_prompt"):
        with pytest.raises(ValidationError):
            _manifest(**{field: "x"})


def test_name_and_description_limits():
    _manifest(name="字" * MAX_NAME_CHARS, description="字" * MAX_DESCRIPTION_CHARS)
    with pytest.raises(ValidationError):
        _manifest(name="字" * (MAX_NAME_CHARS + 1))
    with pytest.raises(ValidationError):
        _manifest(description="字" * (MAX_DESCRIPTION_CHARS + 1))
    with pytest.raises(ValidationError):
        _manifest(name="   ")
    with pytest.raises(ValidationError):
        _manifest(description="")


def test_tool_count_limits():
    # resident 允许为空（deferred 默认档），但 resident + deferred 至少 1 个
    with pytest.raises(ValidationError):
        _manifest(tools={"resident": [], "deferred": []})
    with pytest.raises(ValidationError):
        _manifest(tools={"resident": [f"t{i}" for i in range(MAX_RESIDENT_TOOLS + 1)]})
    with pytest.raises(ValidationError):
        _manifest(tools={"resident": ["t0"], "deferred": [f"d{i}" for i in range(MAX_DEFERRED_TOOLS + 1)]})
    # deferred 上限 40，但 resident + deferred 合计不得超过 25
    with pytest.raises(ValidationError):
        _manifest(
            tools={
                "resident": [f"t{i}" for i in range(5)],
                "deferred": [f"d{i}" for i in range(MAX_PLUGIN_TOOLS)],
            }
        )
    _manifest(
        tools={
            "resident": [f"t{i}" for i in range(5)],
            "deferred": [f"d{i}" for i in range(MAX_PLUGIN_TOOLS - 5)],
        }
    )
    _manifest(tools={"resident": [], "deferred": [f"d{i}" for i in range(MAX_PLUGIN_TOOLS)]})


def test_never_stub_boundary_tools_are_rejected_at_load():
    # 交互/交付边界工具（tool_registry 永不存根名单）不得由插件承载：
    # tool_search/submit_result/escalate/report_finding 走 loader I4 保留名，
    # ask_user_question 走 I2 宿主基础集重叠——这里只锚定 5 个名字全部被覆盖，
    # 具体错误面由 test_plugin_loader 的 I2/I4 用例守护。
    from app.agent.prompts.tool_registry import DEFERRED_NEVER_STUB_TOOL_NAMES
    from app.agent.plugins.loader import FORBIDDEN_PLUGIN_TOOL_NAMES
    from app.agent.prompts.tool_registry import get_tools_by_mode

    host_base = set(get_tools_by_mode("assistant"))
    for name in DEFERRED_NEVER_STUB_TOOL_NAMES:
        assert name in FORBIDDEN_PLUGIN_TOOL_NAMES or name in host_base, name


def test_tools_are_partitioned_without_duplicates():
    with pytest.raises(ValidationError):
        _manifest(tools={"resident": ["t0", "t0"]})
    with pytest.raises(ValidationError):
        _manifest(tools={"resident": ["t0"], "deferred": ["d0", "d0"]})
    with pytest.raises(ValidationError):
        _manifest(tools={"resident": ["t0"], "deferred": ["t0"]})


def test_tools_timeout_range_and_references():
    _manifest(tools={"resident": ["t0"]}, tools_timeout={"t0": MAX_TOOL_TIMEOUT_SECONDS})
    for seconds in (0, MAX_TOOL_TIMEOUT_SECONDS + 1):
        with pytest.raises(ValidationError):
            _manifest(tools={"resident": ["t0"]}, tools_timeout={"t0": seconds})
    with pytest.raises(ValidationError):
        # 只能给插件自己的工具设超时
        _manifest(tools={"resident": ["t0"]}, tools_timeout={"other_tool": 30})


def test_requires_and_skills_are_unique_lists():
    _manifest(requires=["a", "b"], skills=["s1", "s2"])
    with pytest.raises(ValidationError):
        _manifest(requires=["a", "a"])
    with pytest.raises(ValidationError):
        _manifest(requires=["demo"], skills=[])
    with pytest.raises(ValidationError):
        _manifest(skills=["s1", "s1"])


def test_risk_is_the_authorization_boundary():
    for risk in ("read", "write", "publish"):
        assert _manifest(risk=risk).risk.value == risk
    with pytest.raises(ValidationError):
        _manifest(risk="admin")


def test_with_tools_revalidates_scale_constraints():
    manifest = _manifest(tools={"resident": ["t0"], "deferred": ["d0"]})
    promoted = manifest.with_tools(resident=["d0", "t0"], deferred=[])
    assert promoted.tools.resident == ["d0", "t0"] and promoted.tools.deferred == []
    assert manifest.tools.resident == ["t0"]  # 原清单不变
    with pytest.raises(ValidationError):
        manifest.with_tools(resident=[], deferred=[])
