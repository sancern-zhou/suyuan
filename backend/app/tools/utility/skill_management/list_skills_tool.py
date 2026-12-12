"""
技能管理工具 - 列出可用技能文档

技能是MD文档，描述如何使用多个工具完成复杂任务。
此工具用于发现和列出可用的技能文档。
"""
from pathlib import Path
from typing import Dict, Any, List, Optional
from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.tools.utility.skill_management.skill_paths import iter_skill_documents
from app.utils.path_config import resolve_agent_path
import structlog
import re
from datetime import datetime

logger = structlog.get_logger()


class ListSkillsTool(LLMTool):
    """
    列出可用技能文档工具

    功能：
    - 扫描技能目录（backend/docs/skills/）
    - 读取技能索引（SKILLS_INDEX.md）
    - 支持关键词过滤
    - 返回技能列表（名称、描述、文件路径）
    """

    def __init__(self):
        super().__init__(
            name="list_skills",
            description="""【重要】列出【技能文档】（MD文档），不是查看可用工具列表

⚠️ 区别说明：
- 技能文档 = MD教程文档（描述如何组合使用多个工具完成复杂任务）
- 工具列表 = 可直接调用的函数（如 read_file, bash, execute_python）
- 如果用户问"查看工具列表"或"有哪些工具"，请勿使用此工具

此工具用于：
- 浏览系统中的技能教程文档
- 查找特定领域的最佳实践（如"Excel批量处理"、"数据可视化"）
- 学习如何组合多个工具解决复杂问题

功能：
- 列出所有可用的技能文档
- 支持关键词过滤（如 "Excel", "图表", "会商"）
- 返回技能名称、描述和文件路径
- 读取自动生成的技能索引

参数说明：
- keyword: 可选，过滤关键词（不区分大小写；多个词任一命中即可，顺序无关）
- category: 可选，分类过滤（预留字段，当前为扁平结构）

返回格式：
{
    "success": true,
    "data": {
        "skills": [
            {
                "name": "Excel批量处理技能",
                "file": "backend/docs/skills/excel_batch_processing.md",
                "description": "使用pandas和openpyxl批量处理Excel文件"
            }
        ],
        "count": 1
    },
    "summary": "找到1个技能文档"
}

注意：
- 技能文档位于 backend/docs/skills/ 目录
- 修改技能文档后无需重启服务（MD文档即代码）
- 找到相关技能后，使用 read_file() 阅读详细文档
""",
            category=ToolCategory.QUERY,
            version="1.0.0",
            requires_context=False
        )
        # 执行层管理员技能过滤需要运行时身份（executor 经 __execution_context 注入）。
        self.wants_context = True

        # 技能目录路径：主目录（索引/写入位置）+ 组合搜索目录（项目目录 + 共享库）
        from app.tools.utility.skill_management.skill_paths import active_skill_paths
        from app.agent.selection_context import active_skill_dirs
        self.skills_dir, _ = active_skill_paths()
        self.search_dirs = active_skill_dirs()
        self.index_file = self.skills_dir / "SKILLS_INDEX.md"

    async def execute(
        self,
        keyword: Optional[str] = None,
        category: Optional[str] = None,
        context: Any = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        列出可用技能文档

        Args:
            keyword: 可选，过滤关键词（不区分大小写；多个词任一命中即可，顺序无关）
            category: 可选，分类过滤（预留字段）

        Returns:
            {
                "success": bool,
                "data": {
                    "skills": [
                        {
                            "name": str,        # 技能名称
                            "file": str,        # 文件路径
                            "description": str  # 技能描述
                        }
                    ],
                    "count": int,              # 技能数量
                    "keyword": str,            # 搜索关键词（如果有）
                    "index_available": bool    # 索引文件是否可用
                },
                "summary": str
            }
        """
        try:
            # 1. 检查技能目录
            if not self.skills_dir.exists():
                logger.warning("skills_directory_not_found", path=str(self.skills_dir))
                return {
                    "success": False,
                    "error": f"技能目录不存在: {self.skills_dir}",
                    "summary": "技能目录未找到，请创建 backend/docs/skills/ 目录"
                }

            # 2. 尝试读取索引文件
            skills = self._load_skills_from_index()

            # 3. 如果索引不可用，直接扫描目录
            if not skills:
                skills = self._scan_skills_directory()
                index_available = False
            else:
                index_available = True

            # 3b. 项目声明为仅管理员的技能：非管理员不可见（连名字都不返回）。
            from app.agent.admin_scope import admin_only_skills, is_admin_context

            if not is_admin_context(context):
                hidden_skills = admin_only_skills()
                if hidden_skills:
                    skills = [
                        skill for skill in skills
                        if self._skill_id_of(skill) not in hidden_skills
                    ]

            # 4. 关键词过滤
            if keyword:
                skills = self._filter_skills_by_keyword(skills, keyword)

            logger.info(
                "list_skills_success",
                count=len(skills),
                keyword=keyword,
                index_available=index_available
            )

            return {
                "success": True,
                "data": {
                    "skills": skills,
                    "count": len(skills),
                    "keyword": keyword or "",
                    "index_available": index_available,
                    "skills_dir": str(self.skills_dir)
                },
                "summary": self._build_summary(len(skills), keyword)
            }

        except Exception as e:
            logger.error("list_skills_failed", keyword=keyword, error=str(e))
            return {
                "success": False,
                "error": str(e),
                "summary": f"获取技能列表失败：{str(e)[:80]}"
            }

    def _load_skills_from_index(self) -> List[Dict[str, str]]:
        """从索引文件加载技能列表"""
        if not self.index_file.exists():
            return []

        try:
            content = self.index_file.read_text(encoding="utf-8")
            return self._parse_index_content(content)
        except Exception as e:
            logger.warning("load_index_failed", error=str(e))
            return []

    def _parse_index_content(self, content: str) -> List[Dict[str, str]]:
        """解析索引文件内容"""
        skills = []

        # 匹配格式: - [技能名称](文件路径.md) - 描述
        pattern = r'-\s+\[([^\]]+)\]\(([^)]+)\)\s+-\s*(.+)'
        matches = re.findall(pattern, content)

        for name, file_path, description in matches:
            # 仓库相对链接（backend/docs/skills/... 或 projects/<id>/skills/...）按项目根解析，
            # 历史索引里的裸文件名仍按主技能目录拼接。
            if "/" in file_path or "\\" in file_path or Path(file_path).is_absolute():
                full_path = str(resolve_agent_path(file_path))
            else:
                full_path = str(self.skills_dir / file_path)
            # 统一正斜杠，保证跨平台（Windows 本地与 CI）路径断言一致。
            full_path = full_path.replace("\\", "/")
            skills.append({
                "name": name.strip(),
                "file": full_path,
                "description": description.strip()
            })

        return skills

    def _scan_skills_directory(self) -> List[Dict[str, str]]:
        """直接扫描组合技能目录（当索引不可用时），项目目录优先。"""
        skills = []
        seen_ids = set()

        try:
            for directory in self.search_dirs:
                for md_file in iter_skill_documents(directory):
                    skill_id = (
                        md_file.parent.name
                        if md_file.name == "SKILL.md"
                        else md_file.stem
                    )
                    if skill_id in seen_ids:
                        continue
                    seen_ids.add(skill_id)
                    # 尝试解析文档获取名称和描述
                    name, description = self._parse_skill_file(md_file)
                    skills.append({
                        "name": name,
                        # 统一正斜杠，保证跨平台（Windows 本地与 CI）路径断言一致。
                        "file": str(md_file).replace("\\", "/"),
                        "description": description
                    })

        except Exception as e:
            logger.warning("scan_skills_directory_failed", error=str(e))

        return skills

    def _filter_skills_by_keyword(
        self,
        skills: List[Dict[str, str]],
        keyword: str,
    ) -> List[Dict[str, str]]:
        """按关键词过滤技能；多个关键词任一命中即可，顺序无关。"""
        tokens = [
            token.lower()
            for token in re.split(r"[\s,，;；、]+", keyword.strip())
            if token.strip()
        ]
        if not tokens:
            return skills

        filtered = []
        for skill in skills:
            skill_path = Path(skill.get("file", ""))
            # 相对路径含技能目录名（即技能ID，如 daily-operations-supervision-report/SKILL.md），
            # 纳入搜索文本才能按技能ID或部分ID命中包式技能。
            try:
                relative = str(skill_path.relative_to(self.skills_dir)).replace("\\", "/")
            except ValueError:
                relative = skill_path.name
            searchable_text = (
                f"{skill.get('name', '')}\n"
                f"{skill.get('description', '')}\n"
                f"{skill.get('file', '')}"
            ).lower()
            if any(token in searchable_text for token in tokens):
                filtered.append(skill)

        return filtered

    def _parse_skill_file(self, file_path: Path) -> tuple[str, str]:
        """解析技能文件，提取名称和描述"""
        try:
            from app.tools.utility.skill_management.skill_paths import parse_skill_metadata

            content = file_path.read_text(encoding="utf-8")
            metadata = parse_skill_metadata(content, file_path.name)
            return metadata["title"], metadata["description"]

        except Exception as e:
            logger.warning("parse_skill_file_failed", file=str(file_path), error=str(e))
            return file_path.stem, "解析失败"

    def _build_summary(self, count: int, keyword: Optional[str]) -> str:
        """构建摘要信息"""
        if keyword:
            return f"找到 {count} 个与 \"{keyword}\" 相关的技能文档"
        else:
            return f"找到 {count} 个技能文档"

    @staticmethod
    def _skill_id_of(skill: Dict[str, Any]) -> str:
        """从技能条目反推目录公告使用的技能 id（与 listing.skill_id_from_path 一致）。"""
        path = Path(str(skill.get("file") or "").replace("\\", "/"))
        return path.parent.name if path.name == "SKILL.md" else path.stem

    def get_function_schema(self) -> Dict[str, Any]:
        """获取 Function Calling Schema"""
        return {
            "name": "list_skills",
            "description": "检索可用技能目录（不是工具列表）。已启用的技能会直接列在会话目录里；本工具用于按关键词进一步筛选方法与流程类技能。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "过滤关键词；多个词任一命中即可，顺序无关。"
                    },
                    "category": {
                        "type": "string",
                        "description": "分类过滤（预留字段，当前未使用）"
                    }
                }
            }
        }

    def is_available(self) -> bool:
        return True


# 创建工具实例
tool = ListSkillsTool()
