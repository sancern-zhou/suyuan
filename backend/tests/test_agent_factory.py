from unittest.mock import Mock

import pytest

from app.agent import tool_adapter
from app.agent.react_agent import create_react_agent
from app.tools import _loading_tool


@pytest.mark.parametrize("registry", [{}, {"custom": object()}])
def test_explicit_registry_does_not_load_global_tools(monkeypatch, registry):
    load = Mock(side_effect=AssertionError("unexpected global tool load"))
    monkeypatch.setattr(tool_adapter, "get_react_agent_tool_registry", load)

    agent = create_react_agent(tool_registry=registry, enable_memory=False)

    load.assert_not_called()
    assert agent.executor.tool_registry is registry
    assert agent.planner.tool_registry is registry
    assert agent.get_available_tools() == list(registry)


def test_refresh_keeps_planner_and_executor_in_sync(monkeypatch):
    load = Mock(side_effect=[{"old": object()}, {"new": object()}])
    monkeypatch.setattr(tool_adapter, "get_react_agent_tool_registry", load)
    agent = create_react_agent(enable_memory=False)
    registry = agent.planner.tool_registry
    assert list(registry) == ["old"]

    agent.refresh_tools()

    assert agent.executor.tool_registry is agent.planner.tool_registry is registry
    assert list(registry) == ["new"]


def test_optional_tool_loading_only_suppresses_import_errors():
    with _loading_tool("optional"):
        raise ModuleNotFoundError("missing optional dependency")
    with pytest.raises(ValueError, match="duplicate"):
        with _loading_tool("duplicate"):
            raise ValueError("duplicate tool")
