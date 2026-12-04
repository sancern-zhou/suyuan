"""读取 XLSX 工作簿工具（只读预览）。

与 read_docx/read_pptx 并列的第三种办公文档阅读：
- 返回 sheet 清单与尺寸、表头与指定行数的数据预览
- openpyxl ``data_only=True`` 读缓存值（不重算公式），单元格值截断防刷屏
- 同步 IO 收拢为一个同步函数经 ``asyncio.to_thread`` 执行（大表不冻结事件循环）

不做公式读回、样式还原与批量加工：那是 execute_python（xlsx_authoring 技能）的职责。
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List, Optional

import structlog

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.utils.path_config import resolve_agent_path

logger = structlog.get_logger()

DEFAULT_HEAD_ROWS = 20
MAX_HEAD_ROWS = 50
MAX_CELL_CHARS = 80
MAX_PREVIEW_ROWS = MAX_HEAD_ROWS

# 支持 .xlsx 与启用宏的 .xlsm；旧版 .xls 二进制格式 openpyxl 不读，明确拒绝并给替代路径
SUPPORTED_SUFFIXES = {".xlsx", ".xlsm"}


def _truncate_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    if len(text) > MAX_CELL_CHARS:
        return text[: MAX_CELL_CHARS - 1] + "…"
    return text


def _load_workbook_snapshot(
    file_path: Path,
    sheet_name: Optional[str],
    head_rows: int,
) -> Dict[str, Any]:
    """同步读取工作簿快照；只读模式 + 有界预览，从 to_thread 线程调用。"""
    from openpyxl import load_workbook

    workbook = load_workbook(filename=str(file_path), data_only=True, read_only=True)
    try:
        sheets = []
        for worksheet in workbook.worksheets:
            sheets.append({
                "name": worksheet.title,
                "rows": worksheet.max_row,
                "cols": worksheet.max_column,
            })
        if sheet_name is None:
            worksheet = workbook.worksheets[0]
        else:
            if sheet_name not in workbook.sheetnames:
                raise KeyError(sheet_name)
            worksheet = workbook[sheet_name]

        preview_rows: List[List[str]] = []
        for row in worksheet.iter_rows(
            min_row=1, max_row=min(head_rows, MAX_PREVIEW_ROWS), values_only=True
        ):
            preview_rows.append([_truncate_cell(cell) for cell in row])

        return {
            "sheets": sheets,
            "active_sheet": worksheet.title,
            "preview_rows": preview_rows,
        }
    finally:
        workbook.close()


class ReadXlsxTool(LLMTool):
    """读取 XLSX 工作簿：sheet 清单、尺寸、表头与数据预览。"""

    def __init__(self):
        super().__init__(
            name="read_xlsx",
            description=(
                "读取 XLSX 工作簿：sheet 清单与尺寸、表头与指定行数的数据预览。"
                "只读缓存值，不做公式重算、样式还原与批量加工（那是 execute_python 的职责）。"
            ),
            category=ToolCategory.QUERY,
            version="1.0.0",
            requires_context=False,
        )
        self.function_schema = {
            "name": "read_xlsx",
            "description": "读取 XLSX 工作簿：sheet 清单与尺寸、表头与指定行数的数据预览",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "XLSX 文件路径"},
                    "sheet_name": {"type": "string", "description": "工作表名，默认第一个"},
                    "head_rows": {"type": "integer", "description": "预览行数，默认 20，上限 50"},
                },
                "required": ["path"],
            },
        }

    async def execute(
        self,
        path: str,
        sheet_name: Optional[str] = None,
        head_rows: int = DEFAULT_HEAD_ROWS,
        **kwargs,
    ) -> Dict[str, Any]:
        try:
            head_rows = max(1, min(int(head_rows or DEFAULT_HEAD_ROWS), MAX_HEAD_ROWS))
            file_path = resolve_agent_path(path)
            if not file_path.exists():
                return {
                    "success": False,
                    "data": {"error": f"文件不存在: {path}"},
                    "summary": "文件不存在",
                }
            if file_path.suffix.lower() not in SUPPORTED_SUFFIXES:
                return {
                    "success": False,
                    "data": {
                        "error": (
                            "只支持 .xlsx/.xlsm 文件；旧版 .xls 请先用 execute_python "
                            "经 pandas 转存为 xlsx 再读取"
                        )
                    },
                    "summary": "文件格式不支持",
                }

            try:
                snapshot = await asyncio.to_thread(
                    _load_workbook_snapshot, file_path, sheet_name, head_rows
                )
            except KeyError:
                # KeyError 意味着 sheet_name 不存在；重取一次 sheet 名单用于纠错
                retry = await asyncio.to_thread(
                    _load_workbook_snapshot, file_path, None, 1
                )
                names = "、".join(sheet["name"] for sheet in retry["sheets"])
                return {
                    "success": False,
                    "data": {
                        "error": f"工作表不存在: {sheet_name}；可用: {names}",
                    },
                    "summary": "工作表不存在",
                }

            sheets = snapshot["sheets"]
            preview_rows = snapshot["preview_rows"]
            total_rows = next(
                (sheet["rows"] for sheet in sheets if sheet["name"] == snapshot["active_sheet"]),
                None,
            )
            data = {
                "type": "xlsx",
                "path": str(file_path),
                "file_name": file_path.name,
                "file_size": file_path.stat().st_size,
                "sheet_count": len(sheets),
                "sheets": sheets,
                "active_sheet": snapshot["active_sheet"],
                "header": preview_rows[0] if preview_rows else [],
                "preview_rows": preview_rows[1:head_rows],
                "preview_row_count": max(0, len(preview_rows) - 1),
                "total_rows": total_rows,
                "is_truncated": bool(total_rows and total_rows > len(preview_rows)),
            }
            if total_rows and total_rows > len(preview_rows):
                data["continue_hint"] = (
                    "预览已截断；需要全量数据时用 execute_python（openpyxl/pandas）处理本文件。"
                )
            return {
                "success": True,
                "data": data,
                "summary": (
                    f"读取成功: {file_path.name}（{len(sheets)} 个 sheet，"
                    f"当前 {snapshot['active_sheet']} 预览 {max(0, len(preview_rows) - 1)} 行）"
                ),
                "metadata": {"generator": "read_xlsx", "tool_name": "read_xlsx"},
            }
        except Exception as exc:
            logger.error("read_xlsx_failed", path=path, error=str(exc), exc_info=True)
            return {
                "success": False,
                "data": {"error": str(exc)},
                "summary": f"读取失败: {str(exc)[:50]}",
            }
