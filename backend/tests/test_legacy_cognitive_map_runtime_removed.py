from pathlib import Path

# 以 __file__ 定位后端根，避免依赖 pytest 的当前工作目录。
BACKEND_ROOT = Path(__file__).resolve().parents[1]


def test_legacy_cognitive_map_runtime_is_not_registered():
    routing = (BACKEND_ROOT / "app/core/routing.py").read_text(encoding="utf-8")
    tools = (BACKEND_ROOT / "app/tools/__init__.py").read_text(encoding="utf-8")
    registry = (BACKEND_ROOT / "app/agent/prompts/tool_registry.py").read_text(encoding="utf-8")
    agent = (BACKEND_ROOT / "app/agent/react_agent.py").read_text(encoding="utf-8")

    assert "app.api.cognitive_map_routes" not in routing
    for legacy_name in (
        "cognitive_map_guidance",
        "cognitive_map_entity_query",
        "cognitive_map_graph_traverse",
    ):
        assert legacy_name not in tools
        assert legacy_name not in registry
    assert "backend_data_registry/cognitive_maps" not in agent
    for path in (BACKEND_ROOT / "app").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "app.api.cognitive_map_routes" not in source
        assert "app.tools.analysis.cognitive_map_guidance" not in source
