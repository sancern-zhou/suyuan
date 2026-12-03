"""
技能管理 API

技能是MD文档，描述多步骤工作流。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException

from app.agent.selection_context import active_skill_dirs
from app.services.skills_index import generate_skills_index
from app.auth.dependencies import optional_current_user, require_admin_user
from app.tools.utility.skill_management.skill_paths import (
    DRAFTS_DIR,
    active_skill_paths,
    parse_skill_metadata,
    resolve_skill_file,
)

router = APIRouter(prefix="/api/skills", tags=["skills"])
_DEFAULT_DRAFTS_DIR = DRAFTS_DIR


def _active_skill_paths():
    """Resolve project paths while retaining the established test seam."""
    if DRAFTS_DIR != _DEFAULT_DRAFTS_DIR:
        return DRAFTS_DIR.parent, DRAFTS_DIR
    return active_skill_paths()


async def _effective_tools(mode: str | None, user) -> set[str] | None:
    """Use the Web assistant's tools for authenticated Web assistant requests."""
    if not mode:
        return None
    from app.agent.prompts.tool_registry import get_tools_by_mode

    tools = set(get_tools_by_mode(mode))
    if mode != "assistant" or user is None or user.auth_source == "app":
        return tools
    from app.agent.plugins.runtime import resolve_host_plugins
    from app.agent.runtime.mode_capabilities import WEB_ASSISTANT_HIDDEN_TOOLS
    from app.social.user_preferences import UserPreferences
    from app.social.web_assistant import web_assistant_memory_id

    def _plugin_tools() -> set[str]:
        preferences = UserPreferences(web_assistant_memory_id(user))
        overrides = preferences.get_plugin_overrides()
        entry = preferences.get_preferences().get("assistant_entry")
        resolution = resolve_host_plugins(mode, overrides, entry_id=entry)
        if resolution is None:
            return set()
        return set(resolution.enabled.resident_tools) | set(resolution.enabled.deferred_tools)

    return (tools | await asyncio.to_thread(_plugin_tools)) - WEB_ASSISTANT_HIDDEN_TOOLS


@router.get("")
async def list_skills(
    keyword: str = None,
    mode: str = None,
    user=Depends(optional_current_user),
):
    """
    列出所有技能文档

    参数:
        keyword: 可选，过滤关键词

    返回:
        {
            "success": true,
            "data": {
                "skills": [...],
                "count": 3
            },
            "summary": "找到 3 个技能文档"
        }
    """
    try:
        from app.tools.utility.skill_management.list_skills_tool import ListSkillsTool

        tool = ListSkillsTool()
        result = await tool.execute(keyword=keyword)

        if result.get("success"):
            from app.agent.selection_context import describe_skill_item

            available_tools = await _effective_tools(mode, user)
            data = dict(result["data"])
            data["skills"] = [
                describe_skill_item(item, available_tools=available_tools)
                for item in data.get("skills", [])
            ]
            data["skills"] = [item for item in data["skills"] if item["enabled"]]
            data["count"] = len(data["skills"])
            return {
                "success": True,
                "data": data,
                "summary": result["summary"]
            }
        else:
            raise HTTPException(status_code=500, detail=result.get("error"))

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list skills: {str(e)}")


@router.get("/drafts", dependencies=[Depends(require_admin_user)])
async def list_skill_drafts():
    """列出候选技能草稿。"""
    try:
        _, drafts_dir = _active_skill_paths()
        if not drafts_dir.exists():
            return {
                "success": True,
                "data": {"drafts": [], "count": 0, "drafts_dir": str(drafts_dir)},
                "summary": "当前没有候选技能草稿",
            }

        drafts = []
        for draft_file in sorted(drafts_dir.glob("*.md")):
            content = draft_file.read_text(encoding="utf-8")
            metadata = parse_skill_metadata(content, draft_file.name)
            drafts.append({
                "name": metadata["title"],
                "description": metadata["description"],
                "file": str(draft_file),
                "is_draft": True,
            })

        return {
            "success": True,
            "data": {"drafts": drafts, "count": len(drafts), "drafts_dir": str(drafts_dir)},
            "summary": f"找到 {len(drafts)} 个候选技能草稿",
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list skill drafts: {str(e)}")


@router.get("/drafts/{draft_name}", dependencies=[Depends(require_admin_user)])
async def get_skill_draft_detail(draft_name: str):
    """读取候选技能草稿详情。"""
    try:
        _, drafts_dir = _active_skill_paths()
        draft_file = resolve_skill_file(
            draft_name,
            include_drafts=True,
            skills_dir=drafts_dir,
            drafts_dir=drafts_dir,
        )
        content = draft_file.read_text(encoding="utf-8")
        metadata = parse_skill_metadata(content, draft_file.name)
        return {
            "success": True,
            "data": {
                "name": metadata["title"],
                "description": metadata["description"],
                "file": str(draft_file),
                "is_draft": True,
                "content": content,
            },
        }
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Draft not found: {draft_name}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to get skill draft: {str(e)}")


@router.put("/drafts/{draft_name}", dependencies=[Depends(require_admin_user)])
async def update_skill_draft_detail(draft_name: str, content: dict):
    """更新候选技能草稿内容。"""
    try:
        _, drafts_dir = _active_skill_paths()
        new_content = content.get("content")
        if not new_content:
            raise HTTPException(status_code=400, detail="Content is required")

        draft_file = resolve_skill_file(
            draft_name,
            include_drafts=True,
            skills_dir=drafts_dir,
            drafts_dir=drafts_dir,
        )
        draft_file.write_text(new_content, encoding="utf-8")
        metadata = parse_skill_metadata(new_content, draft_file.name)
        return {
            "success": True,
            "data": {
                "name": metadata["title"],
                "description": metadata["description"],
                "file": str(draft_file),
                "is_draft": True,
                "content": new_content,
            },
            "message": "候选技能草稿保存成功",
        }
    except HTTPException:
        raise
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"Draft not found: {draft_name}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to update skill draft: {str(e)}")


@router.get("/{skill_name}", dependencies=[Depends(require_admin_user)])
async def get_skill_detail(skill_name: str):
    """
    获取单个技能的详细内容

    参数:
        skill_name: 技能名称（如 "excel.md" 或 "excel"）

    返回:
        {
            "success": true,
            "data": {
                "name": "技能名称",
                "file": "文件路径",
                "description": "描述",
                "content": "文档内容"
            }
        }
    """
    try:
        _, drafts_dir = _active_skill_paths()
        try:
            skill_file = resolve_skill_file(
                skill_name,
                skills_dir=active_skill_dirs(),
                drafts_dir=drafts_dir,
            )
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=f"Skill not found: {skill_name}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        # 读取文件内容
        content = skill_file.read_text(encoding='utf-8')

        # 提取基本信息（frontmatter 优先，其次一级标题与概述段落）
        metadata = parse_skill_metadata(content, skill_file.name)
        name = metadata["title"]
        description = metadata["description"]

        return {
            "success": True,
            "data": {
                "name": name,
                "file": str(skill_file),
                "description": description,
                "content": content
            }
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to get skill detail: {str(e)}")


@router.put("/{skill_name}", dependencies=[Depends(require_admin_user)])
async def update_skill(skill_name: str, content: dict):
    """
    更新技能文档内容

    参数:
        skill_name: 技能名称（如 "excel.md" 或 "excel"）
        content: {"content": "新的文档内容"}

    返回:
        {
            "success": true,
            "message": "技能文档保存成功"
        }
    """
    try:
        _, drafts_dir = _active_skill_paths()
        try:
            skill_file = resolve_skill_file(
                skill_name,
                skills_dir=active_skill_dirs(),
                drafts_dir=drafts_dir,
            )
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=f"Skill not found: {skill_name}")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        # 获取新的内容
        new_content = content.get("content")
        if not new_content:
            raise HTTPException(status_code=400, detail="Content is required")

        # 写入文件
        skill_file.write_text(new_content, encoding='utf-8')

        return {
            "success": True,
            "message": "技能文档保存成功"
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to update skill: {str(e)}")


@router.post("/refresh-index", dependencies=[Depends(require_admin_user)])
async def refresh_skills_index():
    """
    重新生成技能索引

    返回:
        {
            "success": true,
            "message": "技能索引刷新成功"
        }
    """
    try:
        result = generate_skills_index()
        return {
            "success": True,
            "message": "技能索引刷新成功",
            "data": result,
        }

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to refresh index: {str(e)}")
