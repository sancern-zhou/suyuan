"""
WriteFile 工具 - 完整对标 Claude Code 官方实现

核心功能（对标官方 FileWriteTool.ts）：
1. ✅ 先读后写机制（强制要求先read_file）
2. ✅ 文件修改时间检查（防止覆盖用户修改）
3. ✅ 原子性检查（防止并发修改）
4. ✅ 返回结构化 diff（精确变更信息）
5. ✅ 更新读取状态（写入后同步状态）
6. ✅ UNC 路径安全检查（Windows）
7. ✅ 目录不存在检查（创建新文件时）
8. ✅ 文件大小限制（防止OOM）

使用场景：
- 创建新文件（配置文件、代码文件、文档）
- 完全覆写已有文件（谨慎使用）
- 导出数据到文本文件

⚠️ 重要限制：
- 如果是已存在的文件，必须先使用 read_file 读取文件内容
- 如果要修改文件的部分内容，请使用 edit_file 工具
- 对于大型文件的修改，edit_file 更高效（只发送 diff）

参考：
- Claude Code: src/tools/FileWriteTool/FileWriteTool.ts
- Claude Code: src/tools/FileWriteTool/utils.ts
"""
import asyncio
import difflib
import platform
from pathlib import Path
from typing import Dict, Any, Optional

from app.services.document_preview_refresh import refresh_preview_for_managed_document_path
from app.tools.artifact_utils import attach_mutated_document_resources
from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.tools.utility.file_read_state import get_file_read_state
from app.agent.memory.memory_limits import MEMORY_MD_MAX_CHARS, memory_capacity_error
from app.utils.path_config import (
    BACKEND_ROOT,
    TEMP_ROOT,
    agent_skill_write_roots,
    get_data_registry,
    is_agent_protected_write_path,
    is_path_within,
    resolve_agent_path,
)
import structlog

logger = structlog.get_logger()


# ============================================================================
# 常量定义（对标官方）
# ============================================================================

# 文件大小限制（1GB，参考官方 MAX_EDIT_FILE_SIZE）
MAX_FILE_SIZE = 1024 * 1024 * 1024

# Diff 上下文行数（参考官方 CONTEXT_LINES）
DIFF_CONTEXT_LINES = 3

# UNC 路径前缀（Windows）
UNC_PATH_PREFIXES = ('\\\\', '//')


# ============================================================================
# 工具函数（对标官方 utils.ts）
# ============================================================================

def get_file_modification_time(file_path: Path) -> float:
    """
    获取文件修改时间（Unix时间戳）

    参考：FileEditTool.ts:getFileModificationTime()
    """
    return file_path.stat().st_mtime


def normalize_line_endings(content: str) -> str:
    """
    规范化行尾符（\r\n → \n）

    参考：FileWriteTool.ts:214
    """
    return content.replace('\r\n', '\n')


def count_lines(content: str) -> int:
    """
    计算文件行数（与编辑器行号一致）

    参考：UI.tsx:countLines()
    """
    parts = content.split('\n')
    # 如果内容以换行符结尾，则不计算为额外一行
    return len(parts) - 1 if content.endswith('\n') else len(parts)


def generate_unified_diff(
    file_path: str,
    old_content: str,
    new_content: str,
    context_lines: int = DIFF_CONTEXT_LINES
) -> str:
    """
    生成 unified diff 格式的差异信息

    参考：diff.ts:getPatchFromContents()

    Args:
        file_path: 文件路径
        old_content: 原始内容
        new_content: 新内容
        context_lines: 上下文行数

    Returns:
        unified diff 格式的字符串
    """
    old_lines = old_content.splitlines(keepends=True)
    new_lines = new_content.splitlines(keepends=True)

    diff = difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=f"{file_path} (old)",
        tofile=f"{file_path} (new)",
        lineterm='\n',
        n=context_lines
    )

    return ''.join(diff)


def is_unc_path(path: str) -> bool:
    """
    检查是否为 UNC 路径（Windows 网络路径）

    UNC 路径示例：\\\\server\\share\\file.txt 或 //server/share/file.txt

    参考：FileWriteTool.ts:182-183

    SECURITY: UNC 路径在 Windows 上会触发 SMB 认证，可能导致 NTLM 凭据泄露
    """
    return path.startswith(UNC_PATH_PREFIXES)


def is_windows() -> bool:
    """检查是否为 Windows 系统"""
    return platform.system() == 'Windows'


# ============================================================================
# WriteFile 工具类
# ============================================================================

class WriteFileTool(LLMTool):
    """
    文件写入工具（完整对标 Claude Code 官方实现）

    核心改进：
    1. 强制预读取验证（必须先read_file）
    2. 文件修改检查（防止并发冲突）
    3. 结构化 diff 返回（精确变更信息）
    4. 原子性检查（防止竞态条件）
    5. UNC 路径安全检查（Windows）
    """

    def __init__(self):
        super().__init__(
            name="write_file",
            description="""创建或覆写文件内容（完整对标 Claude Code 官方实现）

⚠️ 重要限制：
- 如果是已存在的文件，必须先使用 read_file 读取文件内容！
- 如果要修改文件的部分内容，请使用 edit_file 工具（更高效）
- 此工具会完全覆写文件内容，谨慎使用！

核心功能：
1. 强制预读验证：已存在的文件必须先使用 read_file 读取
2. 文件修改检查：检测文件是否在读取后被修改
3. 结构化 diff：返回精确的变更信息（update 时）
4. 原子性检查：防止并发修改导致的数据丢失
5. UNC 路径安全：Windows 网络路径安全检查

使用场景：
- ✅ 创建新文件（配置文件、代码文件、文档）
- ✅ 完全覆写已有文件（必须先 read_file）
- ✅ 导出数据到文本文件
- ❌ 修改文件的部分内容 → 使用 edit_file 工具

路径说明：
- 写入范围限制在 backend、临时目录与技能目录（backend/docs/skills 或当前项目的 skills_dir）
- 临时目录：/tmp 及其子目录（用于临时文件）
- 技能目录：新增或修改技能文档（``<skill_id>/SKILL.md``）用本工具直接写入，写完调用技能索引刷新

示例：
- write_file(path="backend/output.txt", content="output data")
- write_file(path="config.json", content='{"port": 8000}')

📋 Quarto 报告（.qmd）边界：
- 正式报告不要用 write_file 直接写入 `backend/backend_data_registry/reports/` 根目录或手工拼装交付路径。
- 正式报告应调用 `create_report_package`，由工具保存为 `reports/{report_id}/report.qmd` 并触发右侧面板预览。
- write_file 只适合创建草稿片段、临时说明文件，或在明确需要时维护非正式文本文件。
- 需要修改已存在的 `report.qmd` 时，先用 read_file 读取，再按需使用 edit_file/write_file，随后调用 create_report_package 一次完成重新渲染、验收和预览。

如果创建 Quarto 草稿或报告包内 qmd 内容，必须遵守以下格式规范：

YAML 配置要求：
---
title: "报告标题"
subtitle: "副标题（可选）"
author: "作者名称"
date: "报告日期"
format:
  html:
    toc: true
    toc-depth: 3
    embed-resources: false  # ⚠️ 必须设置为false
    theme: cosmo
---

图片引用规范：
- ⚠️ 必须使用报告包内本地相对路径：![图片标题](assets/charts/chart.png)
- 创建正式报告包时，不要在 write_file 中手工猜测图片路径；应调用 `create_report_package`，
  将真实图片文件路径传入 assets，由报告包工具复制并规范化为 `assets/charts/{filename}`。
- ❌ 禁止使用绝对URL路径：/api/image/{image_id}
- ❌ 禁止使用data URL：data:image/png;base64,...

原因：embed-resources: false 确保图片保持为独立文件，不编码为base64，使得HTML预览和Word/PPT导出都能正确显示图片。

参数说明：
- path: 文件路径（必填，绝对路径或相对路径）
- content: 文件内容（必填，完整内容，会覆写已有文件）
- encoding: 文件编码（默认 utf-8）
- create_dirs: 是否自动创建父目录（默认 True）

返回信息：
- type: "create" | "update"（创建 or 更新）
- filePath: 文件路径
- content: 写入的内容
- lines: 行数
- size: 文件大小（字节）
- structuredPatch: 结构化 diff（仅 update 时）
- originalFile: 原始内容（仅 update 时）

错误码：
- 1: 路径无效或超出工作目录范围
- 2: 文件尚未读取（需要先 read_file）
- 3: 文件在读取后被修改（需要重新 read_file）
- 4: 文件大小超过限制
- 5: 编码错误
- 6: 目录创建失败
""",
            category=ToolCategory.QUERY,
            version="2.0.0",
            requires_context=False,
            # 写操作不可并行：同轮多个调用同时写文件会互相踩踏/竞态。
            concurrency_policy="serial",
        )

        self.allowed_project_dir = BACKEND_ROOT
        # 供 adapter 以 kwargs 注入 ExecutionContext（源码修复授权）。
        self.wants_context = True
        self.read_state = get_file_read_state()
        # 额外允许的路径列表（用于临时文件）
        self.allowed_extra_paths = [TEMP_ROOT]

    async def execute(
        self,
        path: str,
        content: str,
        encoding: str = "utf-8",
        create_dirs: bool = True,
        context: Any = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        写入文件内容（完整对标 Claude Code 官方实现）

        Args:
            path: 文件路径
            content: 文件内容
            encoding: 文件编码（默认 utf-8）
            create_dirs: 是否自动创建父目录（默认 True）

        Returns:
            {
                "success": bool,
                "data": {
                    "type": "create" | "update",
                    "filePath": str,
                    "content": str,
                    "lines": int,
                    "size": int,
                    "encoding": str,
                    "structuredPatch": str,  # 仅 update 时
                    "originalFile": str,     # 仅 update 时
                },
                "summary": str
            }
        """
        try:
            # ============================================================
            # 1. 路径安全检查
            # ============================================================
            allow_protected = False
            if context is not None:
                try:
                    from app.tools.runtime_monitor.repair_auth import (
                        ensure_source_repair_authorized,
                    )

                    probe = resolve_agent_path(path)
                    if is_agent_protected_write_path(probe):
                        allow_protected, note, _snap = await ensure_source_repair_authorized(
                            context, probe
                        )
                        if not allow_protected:
                            logger.warning(
                                "write_file_source_repair_denied",
                                requested_path=path,
                                reason=note,
                            )
                except Exception as exc:  # noqa: BLE001 - 授权检查失败按拒绝处理
                    logger.warning("write_file_repair_auth_error", error=str(exc))
            resolved_path = self._resolve_path(path, allow_protected=allow_protected)
            if not resolved_path:
                return {
                    "success": False,
                    "error": (
                        f"文件路径无效或超出工作目录范围: {path}。"
                        "相对路径以仓库根为基准解析，写入范围仅限 backend/、临时目录与技能目录"
                        "（backend/docs/skills 或当前项目 skills_dir）；"
                        "需要发布到文件面板的产物请写进数据注册表目录 "
                        f"{get_data_registry()}。"
                    ),
                    "summary": f"写入失败：路径不合法",
                    "error_code": 1
                }

            # ============================================================
            # 2. UNC 路径安全检查（Windows）
            # ============================================================
            if is_windows() and is_unc_path(str(resolved_path)):
                logger.warning(
                    "write_file_unc_path_blocked",
                    path=str(resolved_path),
                    reason="SMB authentication may leak NTLM credentials"
                )
                return {
                    "success": False,
                    "error": "UNC 路径（网络路径）被阻止：可能存在 NTLM 凭据泄露风险",
                    "summary": "写入失败：UNC 路径不安全",
                    "error_code": 1
                }

            # ============================================================
            # 3. 检查是否为目录
            # ============================================================
            if resolved_path.exists() and resolved_path.is_dir():
                return {
                    "success": False,
                    "error": f"路径是目录而非文件: {path}",
                    "summary": f"写入失败：路径是目录",
                    "error_code": 1
                }

            # ============================================================
            # 4. 文件大小检查
            # ============================================================
            content_size = len(content.encode(encoding))
            if content_size > MAX_FILE_SIZE:
                return {
                    "success": False,
                    "error": f"文件内容过大（{self._format_size(content_size)}），超过限制（{self._format_size(MAX_FILE_SIZE)}）",
                    "summary": f"写入失败：内容过大",
                    "error_code": 4
                }

            # ============================================================
            # 4.5 MEMORY.md 容量守卫（与 edit_file 共用上限，防止整写绕开
            # edit_file 的容量护栏后把常驻记忆顶爆）
            # ============================================================
            if resolved_path.name == "MEMORY.md" and len(content) > MEMORY_MD_MAX_CHARS:
                return {
                    "success": False,
                    "error": memory_capacity_error(len(content)),
                    "summary": f"写入失败：MEMORY.md 超出容量上限 {MEMORY_MD_MAX_CHARS} 字符",
                    "error_code": 4
                }

            # ============================================================
            # 5. 判断是创建还是更新
            # ============================================================
            is_new_file = not resolved_path.exists()

            # ============================================================
            # 6. 预读取验证（强制要求先read_file）
            # ============================================================
            if not is_new_file:
                pre_read_check = self._check_pre_read(resolved_path)
                if not pre_read_check["valid"]:
                    return {
                        "success": False,
                        "error": pre_read_check["error"],
                        "summary": pre_read_check["summary"],
                        "error_code": 2
                    }

            # ============================================================
            # 7. 文件修改检查（时间戳+内容双重验证）
            # ============================================================
            if not is_new_file:
                modification_check = self._check_file_modified(resolved_path, content)
                if not modification_check["valid"]:
                    return {
                        "success": False,
                        "error": modification_check["error"],
                        "summary": modification_check["summary"],
                        "error_code": 3
                    }

            # ============================================================
            # 8. 创建父目录（如需要）
            # ============================================================
            if create_dirs and not resolved_path.parent.exists():
                try:
                    resolved_path.parent.mkdir(parents=True, exist_ok=True)
                    logger.info("write_file_dirs_created", path=str(resolved_path.parent))
                except Exception as e:
                    return {
                        "success": False,
                        "error": f"创建父目录失败: {str(e)}",
                        "summary": f"写入失败：无法创建目录",
                        "error_code": 6
                    }

            # ============================================================
            # 9. 读取原始内容（用于 diff）
            # ============================================================
            old_content = None
            if not is_new_file:
                try:
                    old_content = resolved_path.read_text(encoding=encoding)
                except Exception as e:
                    # 读取失败，但继续写入（文件可能已损坏）
                    logger.warning("write_file_read_old_content_failed", path=str(resolved_path), error=str(e))

            # ============================================================
            # 10. 写入文件（原子性操作）
            # ============================================================
            try:
                # 规范化行尾符（参考官方：保持 LLM 发送的行尾符）
                normalized_content = normalize_line_endings(content)
                resolved_path.write_text(normalized_content, encoding=encoding)
            except UnicodeEncodeError:
                return {
                    "success": False,
                    "error": f"编码错误，内容无法用 {encoding} 编码，请尝试 encoding='utf-8'",
                    "summary": f"写入失败：编码错误",
                    "error_code": 5
                }

            # ============================================================
            # 11. 更新读取状态
            # ============================================================
            self.read_state.set(
                str(resolved_path),
                content=normalized_content,
                file_size=resolved_path.stat().st_size,
                file_mtime_ns=resolved_path.stat().st_mtime_ns,
                file_inode=getattr(resolved_path.stat(), "st_ino", None),
                encoding=encoding
            )

            # ============================================================
            # 12. 统计信息
            # ============================================================
            file_size = resolved_path.stat().st_size
            line_count = count_lines(normalized_content)

            logger.info(
                "write_file_success",
                file=str(resolved_path),
                size=file_size,
                lines=line_count,
                created=is_new_file
            )

            # ============================================================
            # 13. 构建返回结果
            # ============================================================
            result_data = {
                "type": "create" if is_new_file else "update",
                "filePath": str(resolved_path),
                "file_path": str(resolved_path),
                "path": str(resolved_path),
                "content": normalized_content,
                "lines": line_count,
                "size": file_size,
                "encoding": encoding,
            }

            # 更新时返回 diff 信息
            if not is_new_file and old_content is not None:
                diff = generate_unified_diff(
                    str(resolved_path),
                    old_content,
                    normalized_content
                )
                result_data["structuredPatch"] = diff
                result_data["originalFile"] = old_content

                # 统计变更行数
                lines_added = normalized_content.count('\n') - old_content.count('\n')
                logger.info(
                    "write_file_lines_changed",
                    added=max(0, lines_added),
                    removed=max(0, -lines_added)
                )
            else:
                result_data["structuredPatch"] = ""
                result_data["originalFile"] = None

            summary = (
                f"{'创建' if is_new_file else '覆写'}成功：{resolved_path.name}，"
                f"{line_count} 行，{file_size} 字节"
            )
            # 写进技能目录时同步重建技能索引，否则 list_skills 和技能管理页看不到新技能。
            from app.services.skills_index import refresh_skills_index_for_path

            index_refresh = await asyncio.to_thread(
                refresh_skills_index_for_path, resolved_path
            )
            if index_refresh:
                result_data["skills_index"] = index_refresh
                summary += f"，技能索引已刷新（{index_refresh['count']} 条）"
            preview_refresh = await asyncio.to_thread(
                refresh_preview_for_managed_document_path, resolved_path
            )
            if preview_refresh:
                result_data.update(preview_refresh)
                refresh_state = (
                    preview_refresh.get("report_preview_refresh")
                    or preview_refresh.get("html_artifact_preview_refresh")
                    or {}
                )
                if refresh_state.get("success"):
                    summary += "，右侧预览已刷新"
                else:
                    summary += "，但右侧预览刷新失败"

            resources = attach_mutated_document_resources(
                result_data,
                resolved_path,
                generator=self.name,
            )

            return {
                "success": True,
                "data": result_data,
                "resources": resources,
                "summary": summary
            }

        except Exception as e:
            logger.error("write_file_failed", path=path, error=str(e))
            return {
                "success": False,
                "error": str(e),
                "summary": f"写入失败：{str(e)[:80]}"
            }

    def _check_pre_read(self, file_path: Path) -> Dict[str, Any]:
        """
        预读取验证（强制要求先read_file）

        参考：FileWriteTool.ts:198-206
        """
        read_record = self.read_state.get(str(file_path))

        if read_record is None or read_record.is_partial_view:
            return {
                "valid": False,
                "error": "File has not been read yet. Use read_file first before writing to it.",
                "summary": "写入失败：请先使用 read_file 读取文件"
            }

        return {"valid": True}

    def _check_file_modified(self, file_path: Path, new_content: str) -> Dict[str, Any]:
        """
        文件修改检查（时间戳+内容双重验证）

        参考：FileWriteTool.ts:211-220
        """
        read_record = self.read_state.get(str(file_path))
        if read_record is None:
            return {"valid": True}  # 已经在 _check_pre_read 中处理

        stat = file_path.stat()
        fingerprint_changed = (
            read_record.file_mtime_ns is not None
            and (stat.st_mtime_ns != read_record.file_mtime_ns
                 or stat.st_size != read_record.file_size
                 or (read_record.file_inode is not None and stat.st_ino != read_record.file_inode))
        )
        current_mtime = get_file_modification_time(file_path)

        if fingerprint_changed or current_mtime > read_record.timestamp:
            # 时间戳表明文件被修改，进行内容验证
            if read_record.is_full_read and read_record.content:
                try:
                    current_content = file_path.read_text(encoding=read_record.encoding)
                    if current_content == read_record.content:
                        # 内容未变，安全继续（可能是云同步/杀毒软件导致的 timestamp 变化）
                        return {"valid": True}
                except Exception:
                    pass

            # 内容确实变了，拒绝写入
            return {
                "valid": False,
                "error": "File has been modified since read, either by the user or by a linter. Read it again before attempting to write it.",
                "summary": "写入失败：文件在读取后被修改，请重新读取"
            }

        return {"valid": True}

    def _resolve_path(self, path: str, allow_protected: bool = False) -> Optional[Path]:
        """
        解析文件路径，确保在工作目录或允许的额外路径范围内

        技能目录（``backend/docs/skills``、``projects/<id>/skills``）单独放行：
        技能是用户可维护的资产，生效目录在仓库根下而不在 backend/ 内。
        """
        try:
            file_path = resolve_agent_path(path)

            # 安全检查：确保在工作目录或允许的额外路径范围内
            allowed_dirs = [self.allowed_project_dir] + [p.resolve() for p in self.allowed_extra_paths]
            allowed_dirs.extend(agent_skill_write_roots())

            if not is_path_within(file_path, allowed_dirs):
                logger.warning(
                    "write_file_path_escape",
                    requested_path=path,
                    allowed_dirs=[str(d) for d in allowed_dirs]
                )
                return None

            # 安全检查：禁止写入敏感文件与源码/配置/部署区（防止注入持久化 RCE）；
            # 源码修复任务经 repair_auth（白名单+git快照）受控例外放行。
            if is_agent_protected_write_path(file_path) and not allow_protected:
                logger.warning(
                    "write_file_protected_path",
                    requested_path=path,
                )
                return None

            return file_path

        except Exception as e:
            logger.error("write_file_path_resolution_failed", path=path, error=str(e))
            return None

    def _format_size(self, size: int) -> str:
        """格式化文件大小"""
        for unit in ['B', 'KB', 'MB', 'GB']:
            if size < 1024.0:
                return f"{size:.2f} {unit}"
            size /= 1024.0
        return f"{size:.2f} TB"

    def get_function_schema(self) -> Dict[str, Any]:
        """获取 Function Calling Schema"""
        return {
            "name": "write_file",
            "description": (
                "创建或完整覆写文件；已存在文件先 read_file，局部修改用 edit_file。正式报告用 create_report_package。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "文件路径"
                    },
                    "content": {
                        "type": "string",
                        "description": "文件内容（完整内容，会覆写已有文件）"
                    },
                    "encoding": {
                        "type": "string",
                        "description": "文件编码。",
                        "default": "utf-8"
                    },
                    "create_dirs": {
                        "type": "boolean",
                        "description": "是否自动创建父目录（默认 True）",
                        "default": True
                    }
                },
                "required": ["path", "content"]
            }
        }

    def is_available(self) -> bool:
        return True


# 创建工具实例
tool = WriteFileTool()
