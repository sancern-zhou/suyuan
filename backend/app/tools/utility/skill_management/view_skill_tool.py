from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.tools.utility.skill_management.skill_paths import (
    active_skill_paths,
    list_skill_titles,
    parse_skill_metadata,
    resolve_skill_file,
)

class ViewSkillTool(LLMTool):
    def __init__(self):
        super().__init__(
            name="view_skill",
            description=(
                "读取技能正文并按其中的方法完成任务。可用技能以一行一条的形式列在会话目录里："
                "任务匹配某个技能的描述时，先调用本工具读取正文再动手，不要凭经验替代。"
                "支持按技能名（目录里的名字）、技能标题或文件名读取；"
                "默认只读正式技能，include_drafts=true 时也可读取候选草稿。"
            ),
            category=ToolCategory.QUERY,
            version="1.0.0",
            requires_context=False,
            function_schema={
                "name": "view_skill",
                "description": (
                    "读取技能正文。可用技能已在会话目录中列出；任务匹配某条描述时先读它再执行。"
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "技能标题或文件名，例如「分析报告通用工作流」、excel 或 excel.md。",
                        },
                        "include_drafts": {
                            "type": "boolean",
                            "description": "是否允许读取 .drafts 候选技能草稿。",
                            "default": False,
                        },
                    },
                    "required": ["name"],
                },
            },
        )
        # 执行层管理员技能校验需要运行时身份（executor 经 __execution_context 注入）。
        self.wants_context = True

    async def execute(
        self,
        name: str,
        include_drafts: bool = False,
        context: Any = None,
        **kwargs
    ) -> Dict[str, Any]:
        skills_dir = drafts_dir = None
        search_dirs: list = []
        try:
            skills_dir, drafts_dir = active_skill_paths()
            from app.agent.selection_context import active_skill_dirs

            # 主目录（测试可注入）优先，其余激活技能目录（项目目录/共享库）按序去重追加。
            search_dirs = [skills_dir]
            search_dirs.extend(
                directory
                for directory in active_skill_dirs()
                if directory.resolve() != Path(skills_dir).resolve()
            )
            skill_file = resolve_skill_file(
                name,
                include_drafts=include_drafts,
                skills_dir=search_dirs,
                drafts_dir=drafts_dir,
            )
            content = skill_file.read_text(encoding="utf-8")
            metadata = parse_skill_metadata(content, skill_file.name)
            is_draft = drafts_dir.resolve() in skill_file.resolve().parents

            # 项目声明为仅管理员的技能：非管理员即使拿到 id 也读不到正文。
            from app.agent.admin_scope import admin_only_skills, is_admin_context

            if (
                not is_admin_context(context)
                and self._skill_id(skill_file) in admin_only_skills()
            ):
                return {
                    "success": False,
                    "error": f"skill_admin_only: {name}",
                    "summary": "该技能仅对管理员开放，当前账号无权读取。",
                    "admin_only": True,
                }

            return {
                "success": True,
                "data": {
                    "name": metadata["title"],
                    "description": metadata["description"],
                    "file": str(skill_file),
                    "is_draft": is_draft,
                    "content": content,
                },
                "summary": f"已读取技能文档：{metadata['title']}",
            }
        except FileNotFoundError:
            try:
                titles = list_skill_titles(
                    skills_dir=search_dirs or skills_dir,
                    drafts_dir=drafts_dir,
                    include_drafts=include_drafts,
                )
            except Exception:
                titles = []
            hint = f"。可用技能：{'、'.join(titles)}" if titles else ""
            return {
                "success": False,
                "error": f"Skill not found: {name}",
                "summary": f"未找到技能文档：{name}{hint}",
            }
        except ValueError as exc:
            return {
                "success": False,
                "error": str(exc),
                "summary": f"技能名称或路径不安全：{exc}",
            }
        except Exception as exc:
            return {
                "success": False,
                "error": str(exc),
                "summary": f"读取技能失败：{str(exc)[:80]}",
            }

    @staticmethod
    def _skill_id(skill_file: Path) -> str:
        """与目录公告一致的技能 id：目录包取目录名，平铺文件取文件名。"""
        return skill_file.parent.name if skill_file.name == "SKILL.md" else skill_file.stem
