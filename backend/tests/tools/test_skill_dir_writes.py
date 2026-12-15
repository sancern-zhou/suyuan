"""技能目录写入授权与索引刷新。

技能目录（``backend/docs/skills``、``projects/<id>/skills``）是用户可维护的资产：
助手模式接受"生成/修改技能"任务时，需要能直接写进生效技能目录，并且写完立刻能在
``list_skills`` 与技能管理页看到。本测试守护这两条行为与旁边的安全边界——
放开技能目录不等于放开源码、配置与部署区。
"""

from pathlib import Path

import pytest

from app.services import skills_index
from app.tools.utility import edit_file_tool_v2, write_file_tool
from app.tools.utility.file_read_state import reset_file_read_state
from app.tools.utility.edit_file_tool_v2 import EditFileToolV2
from app.tools.utility.write_file_tool import WriteFileTool
from app.utils import path_config

SKILL_BODY = """---
name: 冒烟自检技能
description: 技能机制冒烟自检。
---

# 冒烟自检技能

按三步检查技能机制是否生效。
"""


@pytest.fixture
def project_skills_dir(tmp_path, monkeypatch):
    """把激活技能目录换成临时项目目录，等价于 projects/<id>/skills 在 backend/ 之外。

    同时摘掉临时目录根：``tmp_path`` 位于系统临时目录下，若保留 TEMP_ROOT 白名单，
    这些用例会因为"写在临时目录里"而假通过，验证不到技能目录放行本身。
    """
    skills_dir = tmp_path / "projects" / "guangdong" / "skills"
    skills_dir.mkdir(parents=True)
    neutral_temp = tmp_path / "neutral-temp"
    neutral_temp.mkdir()
    monkeypatch.setattr(write_file_tool, "TEMP_ROOT", neutral_temp)
    monkeypatch.setattr(edit_file_tool_v2, "TEMP_ROOT", neutral_temp)
    monkeypatch.setattr(
        "app.agent.selection_context.active_skill_dirs", lambda: [skills_dir]
    )
    reset_file_read_state()
    yield skills_dir
    reset_file_read_state()


@pytest.mark.asyncio
async def test_write_file_allows_new_skill_in_project_skills_dir(project_skills_dir):
    target = project_skills_dir / "test-skill-smoke" / "SKILL.md"

    result = await WriteFileTool().execute(path=str(target), content=SKILL_BODY)

    assert result["success"] is True, result
    assert target.read_text(encoding="utf-8") == SKILL_BODY
    # 新技能必须立刻进索引，否则 list_skills 与技能管理页看不到它。
    assert result["data"]["skills_index"]["count"] == 1
    index_text = (project_skills_dir / "SKILLS_INDEX.md").read_text(encoding="utf-8")
    assert "冒烟自检技能" in index_text


@pytest.mark.asyncio
async def test_write_file_rejects_files_outside_all_write_roots(project_skills_dir):
    """技能目录放行只加一个根，不改变其它根之外一律拒绝的既有边界。"""
    result = await WriteFileTool().execute(path="C:/Windows/test.txt", content="x")

    assert result["success"] is False
    assert result["error_code"] == 1


@pytest.mark.asyncio
async def test_edit_file_allows_skill_body_edit_and_refreshes_index(project_skills_dir):
    target = project_skills_dir / "test-skill-smoke" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text(SKILL_BODY, encoding="utf-8")
    target.resolve()
    reset_file_read_state()

    tool = EditFileToolV2()
    tool.read_state.set(
        str(target.resolve()),
        content=SKILL_BODY,
        file_size=len(SKILL_BODY.encode("utf-8")),
        encoding="utf-8",
    )
    result = await tool.execute(
        path=str(target),
        old_string="description: 技能机制冒烟自检。",
        new_string="description: 冒烟自检（已修改）。",
    )

    assert result["success"] is True, result
    assert result["data"]["skills_index"]["count"] == 1
    index_text = (project_skills_dir / "SKILLS_INDEX.md").read_text(encoding="utf-8")
    assert "冒烟自检（已修改）" in index_text


def test_skill_write_root_is_none_for_non_skill_paths(project_skills_dir, tmp_path):
    backend_file = path_config.BACKEND_ROOT / "docs" / "reports" / "x.md"

    assert path_config.agent_skill_write_root(project_skills_dir / "a" / "SKILL.md") == (
        project_skills_dir.resolve()
    )
    assert path_config.agent_skill_write_root(backend_file) is None
    assert path_config.agent_skill_write_root(tmp_path / "elsewhere" / "SKILL.md") is None


@pytest.mark.asyncio
async def test_write_file_still_blocks_protected_source_paths(project_skills_dir):
    """技能目录放行后，源码/配置区的硬保护必须照旧生效。"""
    target = path_config.BACKEND_ROOT / "app" / "tools" / "utility" / "evil_tool.py"

    result = await WriteFileTool().execute(path=str(target), content="print('x')\n")

    assert result["success"] is False
    assert not target.exists()


def test_refresh_skills_index_is_noop_for_non_skill_paths(tmp_path):
    assert skills_index.refresh_skills_index_for_path(tmp_path / "report.md") is None