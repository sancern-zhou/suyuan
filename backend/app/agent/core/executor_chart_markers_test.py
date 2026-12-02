"""_append_chart_markers 的检查指引收敛测试。

发布图表后，summary 中的路径只允许已登记的规范路径（可解析、可
read_file），并明确禁止在回复中使用服务器路径或资源 ID 形态。
"""

from app.agent.core.executor import ToolExecutor

MARKER_PATH = (
    "backend/backend_data_registry/sessions/resource_content/"
    "chart_snapshots/74ec7090a/782bd16ee32c.png"
)


def _observation():
    return {
        "summary": "✅ 工具已执行完成，图表已登记到统一资源目录。",
        "resource_tracking": {"durable": True},
        "chart_references": [{
            "label": "matplotlib_demo.png",
            "path": MARKER_PATH,
            "marker": f"[[chart:{MARKER_PATH}]]",
        }],
    }


def test_summary_appends_marker_and_canonical_inspection_path():
    observation = _observation()
    ToolExecutor._append_chart_markers(object.__new__(ToolExecutor), observation)

    summary = observation["summary"]
    assert f"[[chart:{MARKER_PATH}]]" in summary
    assert f"read_file(path='{MARKER_PATH}', as_multimodal_attachment=true)" in summary
    assert "不得出现服务器路径或图表资源 ID" in summary


def test_non_durable_observation_untouched():
    observation = _observation()
    observation["resource_tracking"] = {"durable": False}

    ToolExecutor._append_chart_markers(object.__new__(ToolExecutor), observation)

    assert observation["summary"] == "✅ 工具已执行完成，图表已登记到统一资源目录。"
