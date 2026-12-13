"""技能路径与读取契约：只覆盖正式技能（草稿体系已随 create_skill_draft 移除）。"""
from pathlib import Path

import pytest

from app.tools.utility.skill_management.skill_paths import (
    SKILLS_DIR,
    resolve_skill_file,
)
from app.tools.utility.skill_management.view_skill_tool import ViewSkillTool


def test_default_skills_dir_is_under_backend_directory():
    backend_dir = Path(__file__).resolve().parents[2]

    assert SKILLS_DIR == backend_dir / "docs" / "skills"


def test_resolve_skill_file_rejects_unsafe_name(tmp_path: Path):
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()

    with pytest.raises(ValueError):
        resolve_skill_file("../secret", skills_dir=skills_dir)


@pytest.mark.asyncio
async def test_view_skill_reads_official_skill(monkeypatch, tmp_path: Path):
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "excel.md").write_text("# Excel 技能\n\n## 概述\n处理 Excel。", encoding="utf-8")

    import app.tools.utility.skill_management.view_skill_tool as module

    monkeypatch.setattr(module, "active_skill_paths", lambda: skills_dir)

    result = await ViewSkillTool().execute(name="excel")

    assert result["success"] is True
    assert result["data"]["name"] == "Excel 技能"
    assert "处理 Excel" in result["data"]["content"]
    # 草稿体系已移除：读取结果不再带草稿标记。
    assert "is_draft" not in result["data"]


@pytest.mark.asyncio
async def test_view_skill_rejects_path_traversal():
    result = await ViewSkillTool().execute(name="../secret")

    assert result["success"] is False
    assert "路径" in result["summary"] or "名称" in result["summary"]


def test_view_skill_no_longer_accepts_draft_flag():
    """草稿读取入口已删除：schema 不得再暴露 include_drafts。"""
    schema = ViewSkillTool().function_schema

    assert "include_drafts" not in schema["parameters"]["properties"]
