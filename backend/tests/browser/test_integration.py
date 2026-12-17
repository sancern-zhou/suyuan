"""Integration tests for Browser Tool v3.x

Tests end-to-end functionality of all browser tool features.
"""
import pytest
from app.tools.browser.tool import BrowserTool


class TestBrowserToolIntegration:
    """Test browser tool integration"""

    @pytest.fixture
    def browser_tool(self):
        """Create BrowserTool instance"""
        return BrowserTool()

    def test_tool_creation(self, browser_tool):
        """Test browser tool can be created"""
        assert browser_tool is not None
        assert browser_tool.name == "browser"
        assert browser_tool.version.startswith("3.")

    def test_supported_actions(self, browser_tool):
        """Test all actions are supported"""
        schema = browser_tool.get_function_schema()
        action_enum = schema["parameters"]["properties"]["action"]["enum"]

        # Original 12 actions
        assert "start" in action_enum
        assert "stop" in action_enum
        assert "status" in action_enum
        assert "tabs" in action_enum
        assert "open" in action_enum
        assert "navigate" in action_enum
        assert "focus" in action_enum
        assert "close" in action_enum
        assert "snapshot" in action_enum
        assert "screenshot" in action_enum
        assert "extract" in action_enum
        assert "act" in action_enum

        # Extended actions
        assert "console" in action_enum
        assert "pdf" in action_enum
        assert "download" in action_enum
        assert "upload" in action_enum
        assert "list_files" in action_enum
        assert "trace" in action_enum
        assert "dialog" in action_enum

        # Total count should be at least 19 (may vary if some actions have aliases)
        assert len(action_enum) >= 19

    def test_action_handlers_registered(self, browser_tool):
        """Test all action handlers are registered"""
        # Test getting handlers for each action
        actions = [
            "start", "stop", "status",
            "tabs", "open", "navigate", "focus", "close",
            "snapshot", "screenshot", "extract", "act",
            "console", "pdf",
            "download", "upload", "list_files",
            "trace", "dialog"
        ]

        for action in actions:
            try:
                handler = browser_tool._get_action_handler(action)
                assert handler is not None
                assert callable(handler)
            except ValueError as e:
                pytest.fail(f"Failed to get handler for action '{action}': {e}")

    def test_v3_schema_shape(self, browser_tool):
        """Test v3 action-based schema shape"""
        schema = browser_tool.get_function_schema()
        properties = schema["parameters"]["properties"]

        # v3 顶层三段式：action + params + session_id
        assert "action" in properties
        assert "params" in properties
        assert "session_id" in properties

        # 高频参数收敛到 params 内
        params = properties["params"]["properties"]
        assert "url" in params
        assert "selector" in params
        assert "text" in params
        assert "click" in params
        assert "timeout" in params
        assert "file_path" in params

    def test_tool_description_mentions_current_version(self, browser_tool):
        """Test tool description mentions current major version and features"""
        description = browser_tool.description
        assert "v3" in description
        assert "snapshot" in description
        assert "console" in description
        assert "pdf" in description
        assert "download" in description
        assert "trace" in description


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
