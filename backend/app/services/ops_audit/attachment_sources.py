"""附件双来源去重：wo_commonfile_links（attachments）与 WO_COMMONFILE 的镜像行剔除。

审核数据集的附件来自两张表：wo_commonfile_links（引擎内称 attachments）与 WO_COMMONFILE。
广东源库两表是同一批文件的两份镜像（2026-11-30 核对：345,901 vs 345,898 行，WO_COMMONFILE
的全部 file_path 均出现在 wo_commonfile_links），而各规则按工单分组后把两表直接拼接，导致每份
附件被计两次（附件数、证据清单翻倍，如"现有附件 4 个"实为 2 个）。

去重按工单、按（类型码, 文件路径）逐一对应：只剔除 WO_COMMONFILE 中已被 wo_commonfile_links
覆盖的行，wo_commonfile_links 内的行原样保留。两表在其他项目若确为不同来源（键不相等），
不会剔除任何行，行为不变。
"""

from __future__ import annotations

import re
from typing import Any

_TYPECODE_FIELDS = ("TYPECODE", "typecode", "TypeCode", "type_code")
_PATH_FIELDS = (
    "FILEPATH",
    "filepath",
    "FilePath",
    "file_path",
    "FILE_PATH",
    "FILEURL",
    "file_url",
    "URL",
    "url",
)
_NAME_FIELDS = ("FILENAME", "filename", "FileName", "file_name", "NAME", "name")

# 两表对同一文件的路径可能带不同前缀（相对路径 / 完整 URL），统一取 /WebFiles/ 起的部分。
_WEBFILES_PATTERN = re.compile(r"/webfiles/.+$", re.IGNORECASE)


def attachment_source_key(record: dict[str, Any]) -> tuple[str, str] | None:
    """附件行在单一来源内的身份：（类型码, 文件路径）。

    路径缺失时退回文件名；路径与文件名都缺失返回 None（无法确认重复，不参与去重）。
    """

    typecode = _first_present(record, _TYPECODE_FIELDS).strip().lower()
    path = _first_present(record, _PATH_FIELDS)
    identity = _normalize_path(path) or _first_present(record, _NAME_FIELDS).strip().lower()
    if not identity:
        return None
    return typecode, identity


def drop_mirrored_attachments(
    primary_by_code: dict[str, list[dict[str, Any]]],
    mirror_by_code: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    """按工单号剔除 mirror 来源中已被 primary 来源覆盖的附件行，返回剔除后的分组。"""

    deduped: dict[str, list[dict[str, Any]]] = {}
    for code, records in mirror_by_code.items():
        primary_keys = {
            key for key in (attachment_source_key(record) for record in primary_by_code.get(code, [])) if key
        }
        kept = []
        for record in records:
            key = attachment_source_key(record)
            if key is not None and key in primary_keys:
                continue
            kept.append(record)
        deduped[code] = kept
    return deduped


def merge_attachment_records(
    attachments: list[dict[str, Any]] | None,
    wo_commonfiles: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """合并两份附件来源（links 在前），剔除 WO_COMMONFILE 中与 links 镜像的行。

    规则函数直接接收两份来源时使用；引擎侧已按工单去过重，此处再兜一层保证
    附件计数与证据清单不因调用方传入镜像列表而翻倍。
    """

    merged = list(attachments or [])
    seen = {key for key in (attachment_source_key(record) for record in merged) if key}
    for record in wo_commonfiles or []:
        key = attachment_source_key(record)
        if key is not None:
            if key in seen:
                continue
            seen.add(key)
        merged.append(record)
    return merged


def _first_present(record: dict[str, Any], fields: tuple[str, ...]) -> str:
    for field in fields:
        value = record.get(field)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _normalize_path(path: str) -> str:
    text = str(path or "").strip().replace("\\", "/")
    match = _WEBFILES_PATTERN.search(text)
    if match:
        text = match.group(0)
    return re.sub(r"\s+", "", text).lower()
