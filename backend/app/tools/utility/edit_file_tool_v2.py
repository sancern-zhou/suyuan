"""
EditFile 工具 V2 - 完整对标 Claude Code 官方实现

改进点（对标官方 FileEditTool.ts + utils.ts）：
1. ✅ 预读取验证（要求先read_file；分页读取命中已读片段时允许精确编辑）
2. ✅ 引号规范化（弯引号↔直引号自动转换）
3. ✅ Trailing空格处理（自动去除，Markdown除外）
4. ✅ 文件修改检查（时间戳+内容双重验证）
5. ✅ 模糊匹配（findActualString容错机制）
6. ✅ 增强错误提示（显示实际匹配内容）
7. ✅ 行尾符规范化（\r\n → \n）
8. ✅ 编码自动检测（UTF-8 vs UTF-16LE vs GBK）
9. ✅ 文件大小限制（防止OOM）
10. ✅ 多匹配检查（replace_all验证）

使用场景：
- 修改代码文件（.py, .js, .ts 等）
- 更新配置文件（.json, .yaml, .xml 等）
- 替换文档内容（.txt, .md 等）

⚠️ 不适用于：
- Word 文档（.docx）→ 当前助手模式不暴露 Word 编辑工具
- Word XML（document.xml）→ 不要手动编辑 Office XML

参考：
- Claude Code: src/tools/FileEditTool/FileEditTool.ts
- Claude Code: src/tools/FileEditTool/utils.ts
"""
import asyncio
import os
import re
import time
from pathlib import Path
from typing import Dict, Any, Optional, Tuple
from app.services.document_preview_refresh import refresh_preview_for_managed_document_path
from app.tools.artifact_utils import attach_mutated_document_resources
from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.tools.utility.file_read_state import get_file_read_state
from app.agent.memory.memory_limits import (
    MEMORY_MD_HINT_CHARS,
    MEMORY_MD_MAX_CHARS,
    memory_capacity_error,
)
from app.utils.path_config import BACKEND_ROOT, TEMP_ROOT, agent_skill_write_roots, get_data_registry, is_agent_protected_write_path, is_path_within, resolve_agent_path
import structlog

logger = structlog.get_logger()


# ============================================================================
# 引号常量（LLM无法输出弯引号，所以定义为常量供LLM使用）
# ============================================================================
LEFT_SINGLE_CURLY_QUOTE = '''"'''  # '
RIGHT_SINGLE_CURLY_QUOTE = ''''''   # '
LEFT_DOUBLE_CURLY_QUOTE = '"'      # "
RIGHT_DOUBLE_CURLY_QUOTE = '"'     # "


# ============================================================================
# 工具函数（对标官方 utils.ts）
# ============================================================================

def normalize_quotes(s: str) -> str:
    """
    规范化引号（弯引号 → 直引号）

    参考：utils.ts:normalizeQuotes()
    """
    return (s
        .replace(LEFT_SINGLE_CURLY_QUOTE, "'")
        .replace(RIGHT_SINGLE_CURLY_QUOTE, "'")
        .replace(LEFT_DOUBLE_CURLY_QUOTE, '"')
        .replace(RIGHT_DOUBLE_CURLY_QUOTE, '"'))


def strip_trailing_whitespace(s: str) -> str:
    """
    去除每行末尾空格（保留换行符）

    参考：utils.ts:stripTrailingWhitespace()
    """
    lines = s.split('\n')
    return '\n'.join(line.rstrip() for line in lines)


def find_actual_string(file_content: str, search_string: str) -> Optional[str]:
    """
    模糊匹配：在文件中查找实际字符串（支持引号规范化）

    参考：utils.ts:findActualString()

    Args:
        file_content: 文件内容
        search_string: 要查找的字符串

    Returns:
        实际在文件中找到的字符串（保留原始引号风格），未找到返回 None
    """
    # 1. 尝试精确匹配
    if search_string in file_content:
        return search_string

    # 2. 尝试引号规范化后的匹配
    normalized_search = normalize_quotes(search_string)
    normalized_file = normalize_quotes(file_content)

    try:
        search_index = normalized_file.index(normalized_search)
    except ValueError:
        return None

    # 3. 返回实际在文件中的字符串（保留原始引号风格）
    actual_string = file_content[search_index:search_index + len(search_string)]
    return actual_string


def preserve_quote_style(old_string: str, actual_old_string: str, new_string: str) -> str:
    """
    保留引号风格：如果old_string通过引号规范化匹配，则对new_string应用相同的引号风格

    参考：utils.ts:preserveQuoteStyle()

    Args:
        old_string: LLM提供的原始字符串（直引号）
        actual_old_string: 实际在文件中的字符串（可能有弯引号）
        new_string: LLM提供的新字符串（直引号）

    Returns:
        应用引号风格后的new_string
    """
    # 如果没有发生规范化，直接返回
    if old_string == actual_old_string:
        return new_string

    # 检测文件中使用了哪种弯引号
    has_double_quotes = (LEFT_DOUBLE_CURLY_QUOTE in actual_old_string or
                        RIGHT_DOUBLE_CURLY_QUOTE in actual_old_string)
    has_single_quotes = (LEFT_SINGLE_CURLY_QUOTE in actual_old_string or
                        RIGHT_SINGLE_CURLY_QUOTE in actual_old_string)

    if not has_double_quotes and not has_single_quotes:
        return new_string

    result = new_string

    if has_double_quotes:
        result = _apply_curly_double_quotes(result)
    if has_single_quotes:
        result = _apply_curly_single_quotes(result)

    return result


def _is_opening_context(chars: list, index: int) -> bool:
    """
    判断引号是否是开引号（基于上下文）

    参考：utils.ts:isOpeningContext()
    """
    if index == 0:
        return True

    prev = chars[index - 1]
    return prev in (' ', '\t', '\n', '\r', '(', '[', '{', '\u2014', '\u2013')


def _apply_curly_double_quotes(s: str) -> str:
    """应用双弯引号"""
    chars = list(s)
    result = []
    for i, char in enumerate(chars):
        if char == '"':
            result.append(
                LEFT_DOUBLE_CURLY_QUOTE if _is_opening_context(chars, i)
                else RIGHT_DOUBLE_CURLY_QUOTE
            )
        else:
            result.append(char)
    return ''.join(result)


def _apply_curly_single_quotes(s: str) -> str:
    """应用单弯引号（避免缩写中的撇号）"""
    chars = list(s)
    result = []
    for i, char in enumerate(chars):
        if char == "'":
            # 避免缩写中的撇号（don't, it's 等）
            prev = chars[i - 1] if i > 0 else None
            next_char = chars[i + 1] if i < len(chars) - 1 else None

            # 检查是否是撇号（在两个字母之间）
            prev_is_letter = prev is not None and prev.isalpha()
            next_is_letter = next_char is not None and next_char.isalpha()

            if prev_is_letter and next_is_letter:
                # 缩写中的撇号，使用右单引号
                result.append(RIGHT_SINGLE_CURLY_QUOTE)
            else:
                # 普通引号
                result.append(
                    LEFT_SINGLE_CURLY_QUOTE if _is_opening_context(chars, i)
                    else RIGHT_SINGLE_CURLY_QUOTE
                )
        else:
            result.append(char)
    return ''.join(result)


def normalize_line_endings(content: str) -> str:
    """
    规范化行尾符（\r\n → \n，孤立 \r 一并归一为 \n）

    参考：FileEditTool.ts:214
    """
    return content.replace('\r\n', '\n').replace('\r', '\n')


def detect_line_ending(content: str) -> str:
    """
    检测文件主导行尾符（返回 '\r\n' 或 '\n'）

    CRLF 行数多于 LF 行数时视为 CRLF 文件；纯 LF、混合或无换行一律按 LF 处理。
    须在 normalize_line_endings 之前调用（用 newline='' 读取保留原始行尾）。
    """
    crlf = content.count('\r\n')
    lf = content.count('\n') - crlf
    return '\r\n' if crlf > lf else '\n'


def restore_line_endings(content: str, line_ending: str) -> str:
    """
    把 LF 内容按检测到的行尾风格还原（配合 newline='' 写入，避免被二次翻译成 os.linesep）
    """
    if line_ending == '\r\n':
        return content.replace('\n', '\r\n')
    return content


def detect_encoding(file_path: Path) -> str:
    """
    自动检测文件编码

    参考：FileEditTool.ts:208-213

    Args:
        file_path: 文件路径

    Returns:
        编码格式（'utf-8' 或 'utf-16-le' 或 'gbk'）
    """
    try:
        with open(file_path, 'rb') as f:
            header = f.read(2)

            # UTF-16 LE (BOM: FF FE)
            if len(header) >= 2 and header[0] == 0xFF and header[1] == 0xFE:
                return 'utf-16-le'

    except Exception:
        pass

    # 默认UTF-8，如果失败则尝试GBK
    return 'utf-8'


def get_file_modification_time(file_path: Path) -> float:
    """
    获取文件修改时间（Unix时间戳）

    参考：FileEditTool.ts:getFileModificationTime()
    """
    return file_path.stat().st_mtime


# ============================================================================
# EditFile 工具类
# ============================================================================

class EditFileToolV2(LLMTool):
    """
    文件精确编辑工具 V2（完整对标 Claude Code 官方实现）

    核心改进：
    1. 预读取验证（必须先调用read_file；分页读取命中已读片段时允许精确编辑）
    2. 引号规范化（自动处理弯引号）
    3. Trailing空格处理（自动去除）
    4. 文件修改检查（防止并发冲突）
    5. 模糊匹配（findActualString容错）
    6. 增强错误提示（显示实际内容）
    """

    # 文件大小限制（1GiB，参考官方）
    MAX_EDIT_FILE_SIZE = 1024 * 1024 * 1024

    # Markdown文件扩展名（不处理trailing空格）
    MARKDOWN_EXTENSIONS = {'.md', '.mdx', '.markdown'}

    # MEMORY.md（长期记忆，常驻注入每次会话）容量上限
    # 数值定义在 app/agent/memory/memory_limits.py，与 write_file、人工编辑 API 共用；
    # 此处保留类属性别名供既有测试与调用方引用。
    MEMORY_MD_MAX_CHARS = MEMORY_MD_MAX_CHARS
    # 超限提示中的建议目标（提示 Agent 精简到该水位以下）
    MEMORY_MAX_HINT_CHARS = MEMORY_MD_HINT_CHARS

    def __init__(self):
        super().__init__(
            name="edit_file",
            description="""精确编辑文件内容（完整对标 Claude Code 官方实现）

⚠️ 重要限制：
- ❌ 不适用于编辑 Word 文档（.docx）！
  - 当前助手模式不暴露 Word 编辑工具
- ❌ 不适用于编辑 Word XML 文件（document.xml）！
  - 不要手动编辑 Office XML
- ✅ 适用于：代码文件（.py, .js, .ts 等）、配置文件（.json, .yaml, .xml 等）、文本文件（.txt, .md 等）

核心功能：
1. 预读验证：必须先使用 read_file 读取文件；分页读取命中 old_string 时也可编辑
2. 引号规范化：自动处理弯引号（"..." ↔ "..."）
3. Trailing空格处理：自动去除每行末尾空格（Markdown除外）
4. 文件修改检查：检测文件是否在读取后被修改
5. 模糊匹配：支持引号规范化后的容错匹配
6. 增强错误提示：显示实际在文件中找到的内容

使用场景：
- ✅ 修改代码（函数体、变量值、导入语句）
- ✅ 更新配置文件（端口、路径、参数）
- ✅ 编辑文本文件（Markdown、TXT、JSON、YAML 等）
- ❌ 编辑 Word 文档或 Office XML

示例：
- edit_file(path="D:/work/config.py", old_string="PORT = 8000", new_string="PORT = 9000")
- edit_file(path="D:/work/main.py", old_string="def old_func():\\n    pass", new_string="def new_func():\\n    return True")
- edit_file(path="D:/work/log.txt", old_string="ERROR", new_string="WARNING", replace_all=True)

参数说明：
- path: 文件路径（必填）
- old_string: 要替换的原内容（必填，必须与文件完全一致）
- new_string: 替换后的新内容（必填）
- replace_all: 是否替换所有匹配项（默认 False，仅替换第一个）
- encoding: 文件编码（默认 utf-8，自动检测）

⚠️ JSON格式要求（重要）：
- old_string 和 new_string 中的换行符必须写成 \\n（不是真实换行）
- 引号必须写成 \\"
- 反斜杠必须写成 \\\\
- 示例：多行文本应该是 "line1\\nline2\\nline3" 而不是直接换行

注意：
- 必须先使用 read_file 读取文件，否则会报错；分页读取只允许编辑已读取片段中的唯一匹配内容
- 编辑后文件读取状态自动同步，无需为确认结果而重新 read_file
- 保留原文件的行尾风格（CRLF/LF），编辑不会改变行尾格式
- old_string 在文件中不存在时会提供详细诊断信息
- old_string 在文件中出现多次且 replace_all=False 时报错
- 自动处理引号规范化和trailing空格
- 路径限制：项目后端目录、配置的持久化数据目录及 /tmp 目录
""",
            category=ToolCategory.QUERY,
            version="2.0.0",
            requires_context=False
        )

        # 持久化目录可能位于代码工作树之外，必须使用部署配置。
        self.allowed_dirs = [BACKEND_ROOT.resolve(), get_data_registry(), TEMP_ROOT]
        # 供 adapter 以 kwargs 注入 ExecutionContext（源码修复授权需要定时
        # 任务上下文做受控例外判定；签名保持位置参数兼容）。
        self.wants_context = True

        # 文件读取状态管理器
        self.read_state = get_file_read_state()

    async def execute(
        self,
        path: str,
        old_string: str,
        new_string: str,
        replace_all: bool = False,
        encoding: Optional[str] = None,
        context: Any = None,
        **kwargs
    ) -> Dict[str, Any]:
        """
        精确编辑文件内容（完整版）

        Args:
            path: 文件路径
            old_string: 要替换的原内容
            new_string: 替换后的新内容
            replace_all: 是否替换所有匹配项
            encoding: 文件编码（None表示自动检测）

        Returns:
            {
                "success": bool,
                "data": {...},
                "summary": str
            }
        """
        try:
            # 模型可能传入 \r\n：统一归一到 LF 再做匹配与替换，写回时按原文件风格还原
            old_string = normalize_line_endings(old_string)
            new_string = normalize_line_endings(new_string)

            # ============================================================
            # 1. 路径安全检查（受保护源码目录需通过 repair_auth 受控例外）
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
                                "edit_file_v2_source_repair_denied",
                                requested_path=path,
                                reason=note,
                            )
                except Exception as exc:  # noqa: BLE001 - 授权检查失败按拒绝处理
                    logger.warning("edit_file_v2_repair_auth_error", error=str(exc))
            resolved_path = self._resolve_path(path, allow_protected=allow_protected)
            if not resolved_path:
                return {
                    "success": False,
                    "error": f"文件路径无效或超出工作目录范围: {path}",
                    "summary": f"编辑失败：路径不合法 {path}"
                }

            # ============================================================
            # 2. 检查文件存在
            # ============================================================
            if not resolved_path.exists():
                return {
                    "success": False,
                    "error": f"文件不存在: {path}",
                    "summary": f"编辑失败：文件不存在 {path}"
                }

            if resolved_path.is_dir():
                return {
                    "success": False,
                    "error": f"路径是目录而非文件: {path}",
                    "summary": f"编辑失败：路径是目录"
                }

            # ============================================================
            # 3. 文件大小限制检查（防止OOM）
            # ============================================================
            file_size = resolved_path.stat().st_size
            if file_size > self.MAX_EDIT_FILE_SIZE:
                return {
                    "success": False,
                    "error": f"文件过大（{self._format_size(file_size)}），最大支持 {self._format_size(self.MAX_EDIT_FILE_SIZE)}",
                    "summary": f"编辑失败：文件过大"
                }

            # ============================================================
            # 4. 预读取验证（要求先read_file，支持已读分页片段）
            # ============================================================
            pre_read_check = self._check_pre_read(resolved_path, old_string, replace_all)
            if not pre_read_check["valid"]:
                return {
                    "success": False,
                    "error": pre_read_check["error"],
                    "summary": pre_read_check["summary"]
                }

            # ============================================================
            # 5. 文件修改检查（时间戳+内容双重验证）
            # ============================================================
            modification_check = self._check_file_modified(resolved_path)
            if not modification_check["valid"]:
                return {
                    "success": False,
                    "error": modification_check["error"],
                    "summary": modification_check["summary"]
                }

            # ============================================================
            # 6. 读取文件内容
            # ============================================================
            read_result = self._read_file_content(resolved_path, encoding)
            if not read_result["success"]:
                return read_result

            content = read_result["content"]
            actual_encoding = read_result["encoding"]

            # ============================================================
            # 7. 检查 old_string 是否存在（使用模糊匹配）
            # ============================================================
            actual_old_string = find_actual_string(content, old_string)
            if actual_old_string is None:
                return self._create_not_found_error(
                    resolved_path, content, old_string
                )

            # ============================================================
            # 8. 多匹配检查
            # ============================================================
            count = content.count(actual_old_string)
            if count > 1 and not replace_all:
                return {
                    "success": False,
                    "error": f"old_string 在文件中出现了 {count} 次，请设置 replace_all=True 替换全部，或提供更多上下文使 old_string 唯一",
                    "data": {
                        "occurrence_count": count,
                        "old_string_preview": old_string[:100],
                        "actual_old_string_preview": actual_old_string[:100]
                    },
                    "summary": f"编辑失败：old_string 不唯一（出现 {count} 次），请使用 replace_all=True 或扩大匹配范围"
                }

            # ============================================================
            # 9. 规范化 new_string（引号风格+trailing空格）
            # ============================================================
            actual_new_string = self._normalize_new_string(
                resolved_path,
                old_string,
                actual_old_string,
                new_string
            )

            # ============================================================
            # 10. 执行替换
            # ============================================================
            if replace_all:
                new_content = content.replace(actual_old_string, actual_new_string)
                changes = count
            else:
                new_content = content.replace(actual_old_string, actual_new_string, 1)
                changes = 1

            # ============================================================
            # 10.5 MEMORY.md 容量守卫（长期记忆常驻注入，须保持精炼）
            # ============================================================
            if resolved_path.name == "MEMORY.md" and len(new_content) > self.MEMORY_MD_MAX_CHARS:
                return {
                    "success": False,
                    "error": memory_capacity_error(len(new_content)),
                    "summary": f"编辑失败：MEMORY.md 超出容量上限 {self.MEMORY_MD_MAX_CHARS} 字符"
                }

            # ============================================================
            # 11. 写回文件（保留原文件行尾风格）
            # ============================================================
            file_line_ending = read_result.get("line_ending") or "\n"
            disk_content = restore_line_endings(new_content, file_line_ending)
            # newline='' 禁用写端换行翻译，避免还原后的 \r\n 被展开成 \r\r\n
            resolved_path.write_text(disk_content, encoding=actual_encoding, newline="")

            # ============================================================
            # 12. 更新读取状态（指纹取磁盘实际 stat：CRLF 文件的磁盘字节数与 LF 内容长度不同）
            # ============================================================
            stat_after = resolved_path.stat()
            self.read_state.set(
                str(resolved_path),
                content=new_content,
                file_size=stat_after.st_size,
                file_mtime_ns=stat_after.st_mtime_ns,
                file_inode=getattr(stat_after, "st_ino", None),
                encoding=actual_encoding
            )

            logger.info(
                "edit_file_v2_success",
                file=str(resolved_path),
                changes=changes,
                replace_all=replace_all,
                encoding=actual_encoding
            )

            result_data = {
                "path": str(resolved_path),
                "file_path": str(resolved_path),
                "changes": changes,
                "old_string_preview": actual_old_string[:80] + ("..." if len(actual_old_string) > 80 else ""),
                "new_string_preview": actual_new_string[:80] + ("..." if len(actual_new_string) > 80 else ""),
                "replace_all": replace_all,
                "encoding": actual_encoding
            }
            summary = f"编辑成功：{resolved_path.name}，替换了 {changes} 处；文件读取状态已同步，无需 read_file 重读确认"

            # 改的是技能文档时同步重建技能索引，否则描述变化进不了 list_skills 与技能页。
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
            logger.error("edit_file_v2_failed", path=path, error=str(e), exc_info=True)
            return {
                "success": False,
                "error": str(e),
                "summary": f"编辑失败：{str(e)[:80]}"
            }

    # ========================================================================
    # 辅助方法
    # ========================================================================

    def _resolve_path(self, path: str, allow_protected: bool = False) -> Optional[Path]:
        """解析文件路径，确保在允许目录范围内

        技能目录（``backend/docs/skills``、``projects/<id>/skills``）单独放行：
        技能是用户可维护的资产，生效目录在仓库根下而不在 backend/ 内。
        """
        try:
            file_path = resolve_agent_path(path)

            allowed_dirs = self.allowed_dirs + agent_skill_write_roots()
            if not is_path_within(file_path, allowed_dirs):
                logger.warning(
                    "edit_file_v2_path_escape",
                    requested_path=path,
                    allowed_dirs=", ".join(str(allowed_dir) for allowed_dir in allowed_dirs)
                )
                return None

            if is_agent_protected_write_path(file_path) and not allow_protected:
                logger.warning(
                    "edit_file_v2_protected_path",
                    requested_path=path,
                )
                return None

            return file_path

        except Exception as e:
            logger.error("edit_file_v2_path_resolution_failed", path=path, error=str(e))
            return None

    def _check_pre_read(
        self,
        file_path: Path,
        old_string: str,
        replace_all: bool = False
    ) -> Dict[str, Any]:
        """
        预读取验证。

        完整读取始终允许编辑。分页读取时，如果 old_string 命中已读取片段，
        允许非 replace_all 的精确编辑；最终仍会基于全文件做唯一性检查。
        """
        read_record = self.read_state.get(str(file_path))

        if read_record is None:
            return {
                "valid": False,
                "error": "File has not been read yet. Use read_file first before editing.",
                "summary": "编辑失败：请先使用 read_file 读取文件"
            }

        if read_record.is_full_read:
            return {"valid": True}

        if replace_all:
            return {
                "valid": False,
                "error": "replace_all=True requires a full read before editing.",
                "summary": "编辑失败：replace_all=True 需要先完整读取文件"
            }

        viewed_content = read_record.content or ""
        if find_actual_string(viewed_content, old_string) is None:
            line_hint = ""
            if read_record.offset is not None and read_record.limit is not None:
                start_line = read_record.offset + 1
                end_line = read_record.offset + read_record.limit
                line_hint = f"（已读范围约第 {start_line}-{end_line} 行）"
            return {
                "valid": False,
                "error": "old_string is not present in the previously read file segment. Read the target segment first, or read the full file.",
                "summary": f"编辑失败：old_string 不在已读取片段中{line_hint}"
            }

        return {"valid": True}

    def _check_file_modified(self, file_path: Path) -> Dict[str, Any]:
        """
        文件修改检查（时间戳+内容双重验证）

        参考：FileEditTool.ts:290-310
        """
        read_record = self.read_state.get(str(file_path))
        if read_record is None:
            return {"valid": True}  # 已经在_pre_read_check中处理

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

            # 内容确实变了，拒绝编辑
            return {
                "valid": False,
                "error": "File has been modified since read. Read it again before editing.",
                "summary": "编辑失败：文件在读取后被修改，请重新读取"
            }

        return {"valid": True}

    def _read_file_content(self, file_path: Path, encoding: Optional[str]) -> Dict[str, Any]:
        """
        读取文件内容（自动检测编码+规范化行尾符）

        参考：FileEditTool.ts:206-221
        """
        try:
            # 自动检测编码
            if encoding is None:
                encoding = detect_encoding(file_path)

            # newline='' 保留原始行尾符，先检测风格再统一到 LF 参与匹配。
            # 注意：Path.read_text() 在 Python 3.13 才支持 newline 参数，3.11 会
            # 直接 TypeError，因此这里必须用 open() 读取。
            with file_path.open(encoding=encoding, newline="") as handle:
                raw_content = handle.read()
            line_ending = detect_line_ending(raw_content)
            content = normalize_line_endings(raw_content)

            return {
                "success": True,
                "content": content,
                "encoding": encoding,
                "line_ending": line_ending
            }

        except UnicodeDecodeError:
            # 尝试GBK编码
            try:
                with file_path.open(encoding='gbk', newline="") as handle:
                    raw_content = handle.read()
                line_ending = detect_line_ending(raw_content)
                content = normalize_line_endings(raw_content)
                return {
                    "success": True,
                    "content": content,
                    "encoding": 'gbk',
                    "line_ending": line_ending
                }
            except Exception:
                return {
                    "success": False,
                    "error": "文件编码错误，尝试了 utf-8 和 gbk",
                    "summary": "编辑失败：编码错误"
                }

        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "summary": f"编辑失败：{str(e)[:80]}"
            }

    def _normalize_new_string(
        self,
        file_path: Path,
        old_string: str,
        actual_old_string: str,
        new_string: str
    ) -> str:
        """
        规范化 new_string（引号风格+trailing空格）

        参考：FileEditTool.ts:474-479
        """
        # 1. 保留引号风格
        result = preserve_quote_style(old_string, actual_old_string, new_string)

        # 2. 处理trailing空格（Markdown除外）
        is_markdown = file_path.suffix.lower() in self.MARKDOWN_EXTENSIONS
        if not is_markdown:
            result = strip_trailing_whitespace(result)

        return result

    def _create_not_found_error(
        self,
        file_path: Path,
        content: str,
        old_string: str
    ) -> Dict[str, Any]:
        """
        创建未找到错误（带详细诊断信息）

        参考：FileEditTool.ts:318-327
        """
        # 检测是否是 Word XML 文件
        is_word_xml = "document.xml" in file_path.name and file_path.parent.name == "word"

        # 提供文件预览
        preview = content[:200].replace('\n', '\\n')

        # 构建hints
        hints = [
            "1. old_string 必须与文件内容完全一致（包括空格、缩进、换行、标点符号）",
            "2. 建议先用 read_file 查看文件的实际内容，确保 old_string 匹配"
        ]

        # 如果是 Word XML，添加特殊提示
        if is_word_xml:
            hints.insert(0, "⚠️ 检测到这是 Word XML 文件！")
            hints.insert(1, "   不要手动编辑 Office XML；当前助手模式不暴露 Word 编辑工具")

        # 尝试引号规范化后的匹配
        normalized_old = normalize_quotes(old_string)
        normalized_content = normalize_quotes(content)

        if normalized_old in normalized_content:
            hints.append("")
            hints.append("💡 提示：文件中使用了弯引号（""''），old_string 使用了直引号（\"\"'')")
            hints.append("   工具会自动处理引号规范化，请确保 old_string 的其他部分（空格、缩进）完全一致")

        return {
            "success": False,
            "error": "old_string 在文件中不存在",
            "data": {
                "file_preview": preview,
                "old_string_preview": old_string[:100],
                "file_type": "word_xml" if is_word_xml else ("xml" if "<" in content else "text"),
                "hints": hints,
                "is_quote_mismatch": normalized_old in normalized_content and old_string not in content
            },
            "summary": f"编辑失败：old_string 未找到（文件: {file_path.name}）"
        }

    def _format_size(self, size_bytes: int) -> str:
        """格式化文件大小"""
        for unit in ['B', 'KB', 'MB', 'GB']:
            if size_bytes < 1024.0:
                return f"{size_bytes:.1f} {unit}"
            size_bytes /= 1024.0
        return f"{size_bytes:.1f} TB"

    def get_function_schema(self) -> Dict[str, Any]:
        """获取 Function Calling Schema"""
        return {
            "name": "edit_file",
            "description": (
                "精确替换代码、配置、文本文件内容；必须先read_file。"
                "不用于docx或Word XML；多行old_string/new_string在JSON中用\\n转义。"
                "会检查文件是否被修改，并支持引号规范化容错匹配。"
                "允许编辑项目后端目录和/tmp目录下的文件。"
                "如果编辑的是标准报告包 reports/{report_id}/report.qmd 或 HTML展示页 html_artifacts/{artifact_id}/index.html，后端会自动刷新右侧预览并返回html_preview。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "文件路径"
                    },
                    "old_string": {
                        "type": "string",
                        "description": "要替换的原内容，需尽量与文件一致；多行用\\n转义"
                    },
                    "new_string": {
                        "type": "string",
                        "description": "替换后的新内容；多行用\\n转义"
                    },
                    "replace_all": {
                        "type": "boolean",
                        "description": "是否替换所有匹配项，默认False",
                        "default": False
                    },
                    "encoding": {
                        "type": "string",
                        "description": "文件编码（默认 None 表示自动检测），支持 utf-8、gbk、utf-16-le",
                        "default": None
                    }
                },
                "required": ["path", "old_string", "new_string"]
            }
        }

    def is_available(self) -> bool:
        return True


# 创建工具实例
tool = EditFileToolV2()
