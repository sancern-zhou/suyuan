"""session_resources 目录投影行格式测试。

静态图统一文件路径、不做 ID 映射：图表行只给可解析的 [[chart:<路径>]]
标记，不暴露 resource_id；其余资源保持 id + path 行。
"""

from datetime import datetime
from pathlib import Path

from app.agent.resources.resource_map import CHART_RESOURCE_KEYS, project_agent_resource_map
from app.agent.resources.resource_service import StoredResource
from app.utils.path_config import get_data_registry

# 用数据注册表内的真实路径：normalize_chart_path 只接受项目内或合法的
# 绝对路径，写死的 POSIX 前缀在 Windows 上会被判为相对路径。
SNAPSHOT_PATH = str(
    get_data_registry()
    / "sessions/resource_content/chart_snapshots/74ec7090a/782bd16ee32c.png"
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
    # 标记给的是项目相对路径（PROJECT_ROOT 为基准），不是绝对路径。
    assert "[[chart:backend/backend_data_registry/sessions/resource_content/" \
           "chart_snapshots/74ec7090a/782bd16ee32c.png]]" in text
    assert "a" * 32 not in text


def test_chart_group_sibling_member_does_not_leak_resource_id():
    """图表组的非内联兄弟成员（chart-spec / chart-image）不得输出裸 resource_id。

    32 位哈希进入上下文后，模型会拿它与快照目录哈希拼接成"看起来像 ID"的
    字符串（2026-12-04 两次事故即此形态）。
    """
    spec = _stored(
        resource_id="c" * 32,
        resource_key="chart-spec",
        relation="primary",
        kind="visual",
        label="广东省PM2.5小时浓度分布",
        locator={"path": str(get_data_registry() / "charts/spec-abc.json")},
        format="json",
        media_type="application/json",
        renderer="chart",
        metadata={},
    )
    text = project_agent_resource_map([spec])

    chart_line = next(line for line in text.splitlines() if line.startswith("- chart |"))
    assert "c" * 32 not in chart_line
    assert "广东省PM2.5小时浓度分布" in chart_line
    assert CHART_RESOURCE_KEYS >= {spec.resource_key}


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
