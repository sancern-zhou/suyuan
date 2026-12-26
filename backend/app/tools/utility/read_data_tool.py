"""Bounded record views of JSON/CSV data files."""
import asyncio
import csv
import json

from app.tools.base.tool_interface import LLMTool, ToolCategory
from app.utils.path_config import (
    describe_agent_read_policy,
    format_agent_path,
    is_agent_readable_path,
    resolve_agent_path,
)


class ReadDataTool(LLMTool):
    def __init__(self):
        description = (
            "查看 JSON 或 CSV 数据文件的字段与样本，按 where 等值筛选后分页、选列。默认 5 条，offset 从 0 开始。"
            "JSON 可用 path 定位嵌套记录数组（点号分隔键或数组下标，如 data.station_5minute.data、"
            "data.0.result.alarmLogs）。计算统计使用 Python。"
        )
        super().__init__(name="read_data", description=description, category=ToolCategory.QUERY,
                         requires_context=True, version="1.0.0", function_schema={
            "name": "read_data", "description": description,
            "parameters": {"type": "object", "required": ["file_path"], "additionalProperties": False,
                           "properties": {
                               "file_path": {"type": "string", "description": "JSON 或 CSV 数据文件路径"},
                               "path": {"type": "string", "description": "JSON 内的定位路径，点号分隔键或数组下标"},
                               "where": {"type": "object", "description": "字段到目标值；CSV 使用字符串"},
                               "select": {"type": "array", "items": {"type": "string"}},
                               "offset": {"type": "integer", "minimum": 0},
                               "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                           }},
        })

    async def execute(self, context=None, file_path="", where=None, select=None, offset=0, limit=5, path=None, **kwargs):
        try:
            if not getattr(context, "session_id", None) or not file_path:
                raise PermissionError
            if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 200 or offset < 0:
                raise ValueError("limit 须为 1–200，offset 须为非负整数")
            if where is not None and not isinstance(where, dict):
                raise ValueError("where 须为字段到值的映射")
            if select is not None and (not isinstance(select, list) or not all(isinstance(k, str) for k in select)):
                raise ValueError("select 须为字段列表")
            if path is not None and not isinstance(path, str):
                raise ValueError("path 须为字符串")
            return await asyncio.to_thread(_read_page, context, file_path, where or {}, select, offset, limit, path or "")
        except PermissionError:
            message = "不可读取该文件；" + describe_agent_read_policy()
        except (OSError, UnicodeError, csv.Error, json.JSONDecodeError, RecursionError):
            message = "数据文件不可读或格式错误，请检查文件和编码"
        except ValueError as exc:
            message = str(exc)
        return {"success": False, "status": "failed", "error": message, "summary": message}


def _pick(value, path):
    """按点号分隔的键或数组下标取出嵌套值，如 data.station_5minute.data、data.0.result.alarmLogs。"""
    node = value
    for segment in path.split("."):
        if isinstance(node, dict):
            if segment not in node:
                raise ValueError("path 不存在：" + segment + "；可用键：" + str(list(node)[:12])[:300])
            node = node[segment]
        elif isinstance(node, list):
            if not segment.isdigit() or int(segment) >= len(node):
                raise ValueError(f"path 段 {segment} 不是有效下标（共 {len(node)} 项）")
            node = node[int(segment)]
        else:
            raise ValueError("path 段 " + segment + " 无法在标量上继续：" + str(node)[:80])
    return node


def _read_page(context, file_path, where, select, offset, limit, path=""):
    resolved = resolve_agent_path(file_path)
    extra = [*(getattr(context, "available_file_paths", None) or []),
             *(getattr(context, "authorized_input_paths", None) or [])]
    if not is_agent_readable_path(resolved, extra_allowed=extra):
        raise PermissionError
    if resolved.suffix.lower() not in {".json", ".csv"}:
        raise ValueError("仅支持 JSON 和 CSV")
    if path and resolved.suffix.lower() != ".json":
        raise ValueError("path 仅用于 JSON 文件")
    with resolved.open(encoding="utf-8-sig", newline="") as stream:
        if resolved.suffix.lower() == ".csv":
            reader = csv.DictReader(stream, strict=True)
            return _page(reader, resolved, where, select, offset, limit, reader.fieldnames or [])
        if resolved.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("JSON 超过 32 MiB，请在源查询中缩小范围或直接聚合计算")
        rows = json.load(stream)
        if path:
            rows = _pick(rows, path)
        if isinstance(rows, dict):
            rows = rows["data"] if isinstance(rows.get("data"), list) else [rows]
        if not isinstance(rows, list):
            raise ValueError("需要 JSON 记录数组或对象")
        return _page(rows, resolved, where, select, offset, limit, [])


def _page(rows, path, where, select, offset, limit, fields):
    columns = dict.fromkeys(fields)
    page = []
    total = matched = used = 0
    full = False
    for row in rows:
        if not isinstance(row, dict) or None in row:
            raise ValueError("记录必须与字段对应")
        total += 1
        columns.update(dict.fromkeys(row))
        if any(k not in row or row[k] != v for k, v in where.items()):
            continue
        matched += 1
        if matched <= offset or full:
            continue
        record = {k: row[k] for k in select if k in row} if select else row
        used += len(json.dumps(record, ensure_ascii=False))
        if used > 6000:
            if not page:
                raise ValueError("单条记录过长，请用 select 减少列数。字段：" + str(list(columns)[:20])[:500])
            full = True
            continue
        page.append(record)
        full = len(page) == limit
    unknown = (set(where) | set(select or [])) - columns.keys()
    if columns and unknown:
        raise ValueError("字段不存在：" + str(sorted(unknown))[:200] + "。可用字段：" + str(list(columns)[:20])[:500])
    more = matched > offset + len(page)
    return {"success": True, "status": "success" if page else "empty", "data": page,
            "file_path": format_agent_path(path),
            "metadata": {"fields": [k[:100] for k in list(columns)[:20]], "field_count": len(columns),
                         "total": total, "matched": matched, "next_offset": offset + len(page) if more else None},
            "summary": f"共 {total} 条，匹配 {matched} 条，本页 {len(page)} 条。" + ("仍有后续记录。" if more else "")}
