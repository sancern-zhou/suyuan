"""Result-contract flag must survive the global-tool wrapper used by scheduled modes."""
from app.agent import tool_adapter


class _SubmitTool:
    expects_submission = True
    is_read_only = lambda self, _args=None: False  # noqa: E731
    concurrency_policy = "serial"


class _ReadTool:
    is_read_only = lambda self, _args=None: True  # noqa: E731
    concurrency_policy = "parallel"


class _Registry:
    def __init__(self):
        self.tools = {"submit_smart_event_judgment": _SubmitTool(), "read_file": _ReadTool()}
        self.meta = {"submit_smart_event_judgment": {"metadata": {"description": "submit"}},
                     "read_file": {"metadata": {"description": "read"}}}

    def list_tools(self):
        return list(self.tools)

    def get_tool_data(self, name):
        return {**self.meta[name], "tool": self.tools[name]}


def test_wrapper_preserves_expects_submission_flag(monkeypatch):
    monkeypatch.setattr(tool_adapter, "global_tool_registry", _Registry())
    registry = tool_adapter.get_react_agent_tool_registry()
    assert getattr(registry["submit_smart_event_judgment"], "expects_submission", False) is True
    assert getattr(registry["read_file"], "expects_submission", False) is False
