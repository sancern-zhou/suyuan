"""session_resources 目录投影行格式测试。

静态图统一文件路径、不做 ID 映射：图表行只给可解析的 [[chart:<路径>]]
标记，不暴露 resource_id；其余资源保持 id + path 行。
"""

from datetime import datetime

from app.agent.resources.resource_map import project_agent_resource_map
from app.agent.resources.resource_service import StoredResource

SNAPSHOT_PATH = (
    "/root/suyuan/backend/backend_data_registry/sessions/resource_content/"
    "chart_snapshots/74ec7090a/782bd16ee32c.png"
)


def _stored(**overrides) -> StoredResource:
    fields = dict(
        resource_id="a" * 32,
        session_id="s",
        group_id="g",
        parent_resource_id=None,
        resource_key="chart-image",
        relation="rendition",
        kind="file",
        role="output",
        label="matplotlib_demo.png",
        locator={"path": SNAPSHOT_PATH},
        format="png",
        media_type="image/png",
        renderer="image",
        capabilities=["preview"],
        metadata={"inline_chart": True},
        tool_name="execute_python",
        run_id="r",
        turn_sequence=1,
        version=1,
        status="active",
        created_at=datetime(2026, 12, 2, 10, 0, 0),
        updated_at=datetime(2026, 12, 2, 10, 0, 0),
    )
    fields.update(overrides)
    return StoredResource(**fields)


def test_chart_row_hides_resource_id_and_shows_path_marker():
    text = project_agent_resource_map([_stored()])

    assert "- chart | matplotlib_demo.png | " in text
    assert "[[chart:backend/backend_data_registry/sessions/resource_content/chart_snapshots/74ec7090a/782bd16ee32c.png]]" in text
    assert "a" * 32 not in text


def test_non_chart_row_keeps_resource_id():
    item = _stored(
        resource_id="b" * 32,
        resource_key="data:json",
        kind="data",
        label="result.json",
        locator={"path": "/tmp/outside-project/result.json"},
        metadata={},
    )

    text = project_agent_resource_map([item])

    data_line = next(line for line in text.splitlines() if line.startswith("- "))
    assert "b" * 32 in data_line
    assert "result.json" in data_line
    assert "[[chart:" not in data_line
