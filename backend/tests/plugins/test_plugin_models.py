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
    with pytest.raises(ValidationError):
        _manifest(tools={"resident": []})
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
