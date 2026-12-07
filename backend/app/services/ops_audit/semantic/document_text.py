"""Extract text excerpts from work-order PDF attachments for semantic review.

站点设备维护等附件常见形态是"一张汇总 PDF"：文件名只有车牌/月份，照片
按检查项目分页嵌在 PDF 内，页面上有"仪器时钟及数采仪时钟检查"之类
的文字标题。仅按文件名判断会把这类附件误判为缺少照片证据，因此语义
复核前补充读取 PDF 文本层，把检查项目标题/说明交给模型判断。

约束：
- 只读 PDF 文本层，不做 OCR；无文本层的扫描件不产生证据，不阻断审核；
- 只允许经 ``guarded_get`` 下载，沿用附件域名白名单与 SSRF 防护；
- 单文件大小、页数、文本长度均设上限，失败 fail-open（返回错误信息，
  不影响确定性规则和其他语义复核任务）。
"""

from __future__ import annotations

import os
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import structlog

from app.services.ops_audit.remote_fetch import guarded_get

logger = structlog.get_logger()

DEFAULT_MAX_FILES_PER_ORDER = 2
DEFAULT_MAX_CHARS_PER_FILE = 2000
DEFAULT_MAX_PAGES = 30
DEFAULT_MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
DEFAULT_TIMEOUT_SECONDS = 20
_CACHE_LIMIT = 64

_PDF_TEXT_CACHE: dict[str, dict[str, Any]] = {}
_CACHE_LOCK = threading.Lock()

_EXPLICIT_PATH_FIELDS = (
    "filepath",
    "file_path",
    "FILEPATH",
    "FILE_PATH",
    "FilePath",
    "path",
    "url",
    "URL",
)
_PATH_IN_TEXT_RE = re.compile(r"(/WebFiles/[^\s\"']+|https?://[^\s\"']+\.pdf)", re.IGNORECASE)


def extract_pdf_text_excerpts(
    attachments: list[dict[str, Any]],
    *,
    max_files: int = DEFAULT_MAX_FILES_PER_ORDER,
    max_chars_per_file: int = DEFAULT_MAX_CHARS_PER_FILE,
) -> list[dict[str, Any]]:
    """Return text excerpts for PDF attachments, capped per order.

    Each item: ``{"filename", "filepath", "status", "text", "page_count"}``.
    Non-PDF attachments are skipped. Errors are returned with status="error"
    so callers can log them without treating them as evidence.
    """

    results: list[dict[str, Any]] = []
    seen_sources: set[str] = set()
    for attachment in attachments or []:
        if len(results) >= max(1, int(max_files)):
            break
        if not isinstance(attachment, dict):
            continue
        filename = _attachment_name(attachment)
        filepath = _attachment_filepath(attachment)
        if not _is_pdf(filename, filepath):
            continue
        source = _resolve_source(filepath)
        if not source or source in seen_sources:
            continue
        seen_sources.add(source)
        cached = _cached_text(source)
        if cached is None:
            cached = _extract_one(source, max_chars_per_file=max_chars_per_file)
            _store_cache(source, cached)
        item = {
            "filename": filename or filepath,
            "filepath": filepath,
            **cached,
        }
        results.append(item)
    return results


def _attachment_name(attachment: dict[str, Any]) -> str:
    for field in ("name", "filename", "FILENAME", "file_name", "FileName"):
        value = str(attachment.get(field) or "").strip()
        if value:
            return value
    return ""


def _attachment_filepath(attachment: dict[str, Any]) -> str:
    for field in _EXPLICIT_PATH_FIELDS:
        value = str(attachment.get(field) or "").strip()
        if value:
            return value
    descriptor = str(attachment.get("descriptor") or "")
    match = _PATH_IN_TEXT_RE.search(descriptor)
    return match.group(1) if match else ""


def _is_pdf(filename: str, filepath: str) -> bool:
    for value in (filename, filepath):
        path = urlparse(str(value or "")).path or str(value or "")
        if path.lower().endswith(".pdf"):
            return True
    return False


def _resolve_source(filepath: str) -> str | None:
    text = str(filepath or "").strip().replace("\\", "/")
    if not text:
        return None
    parsed = urlparse(text)
    if parsed.scheme in {"http", "https"}:
        return text
    if text.startswith("/"):
        base_url = _attachment_base_url()
        if base_url:
            return urljoin(base_url.rstrip("/") + "/", text.lstrip("/"))
        return None
    return text


def _attachment_base_url() -> str:
    return str(
        os.getenv("OPS_ATTACHMENT_BASE_URL")
        or os.getenv("ATTACHMENT_BASE_URL")
        or ""
    ).strip()


def _cached_text(source: str) -> dict[str, Any] | None:
    with _CACHE_LOCK:
        cached = _PDF_TEXT_CACHE.get(source)
    return dict(cached) if cached is not None else None


def _store_cache(source: str, value: dict[str, Any]) -> None:
    with _CACHE_LOCK:
        if len(_PDF_TEXT_CACHE) >= _CACHE_LIMIT:
            # 简单 FIFO：删除最早写入的一项，避免缓存无限增长。
            oldest = next(iter(_PDF_TEXT_CACHE))
            _PDF_TEXT_CACHE.pop(oldest, None)
        _PDF_TEXT_CACHE[source] = dict(value)


def _extract_one(source: str, *, max_chars_per_file: int) -> dict[str, Any]:
    try:
        payload, source_label = _load_pdf_bytes(source)
    except Exception as exc:
        logger.warning("ops_audit_pdf_text_download_failed", source=source, error=str(exc))
        return {"status": "error", "error": f"下载PDF失败：{exc}"}

    try:
        import fitz
    except Exception as exc:  # pragma: no cover - 部署缺依赖时 fail-open
        logger.warning("ops_audit_pdf_text_fitz_missing", error=str(exc))
        return {"status": "error", "error": "PyMuPDF 不可用，无法读取PDF文本"}

    doc = None
    try:
        doc = fitz.open(stream=payload, filetype="pdf")
        page_count = doc.page_count
        texts: list[str] = []
        for index in range(min(page_count, DEFAULT_MAX_PAGES)):
            page_text = doc.load_page(index).get_text("text").strip()
            if page_text:
                texts.append(page_text)
    except Exception as exc:
        logger.warning("ops_audit_pdf_text_parse_failed", source=source, error=str(exc))
        return {"status": "error", "error": f"解析PDF文本失败：{exc}"}
    finally:
        if doc is not None:
            doc.close()

    text = _normalize_text("\n".join(texts))
    text = text[: max(0, int(max_chars_per_file))]
    if not text:
        return {"status": "empty", "text": "", "page_count": page_count, "source": source_label}
    return {
        "status": "success",
        "text": text,
        "page_count": page_count,
        "source": source_label,
    }


def _load_pdf_bytes(source: str) -> tuple[bytes, str]:
    parsed = urlparse(source)
    if parsed.scheme in {"http", "https"}:
        response = guarded_get(source, timeout=DEFAULT_TIMEOUT_SECONDS)
        response.raise_for_status()
        declared_length = int(response.headers.get("Content-Length") or 0)
        if declared_length > DEFAULT_MAX_DOWNLOAD_BYTES:
            raise ValueError(f"PDF超过大小上限 {DEFAULT_MAX_DOWNLOAD_BYTES} 字节")
        payload = response.content
        if len(payload) > DEFAULT_MAX_DOWNLOAD_BYTES:
            raise ValueError(f"PDF超过大小上限 {DEFAULT_MAX_DOWNLOAD_BYTES} 字节")
        return payload, source

    path = Path(source).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"文件不存在：{path}")
    if path.stat().st_size > DEFAULT_MAX_DOWNLOAD_BYTES:
        raise ValueError(f"PDF超过大小上限 {DEFAULT_MAX_DOWNLOAD_BYTES} 字节")
    return path.read_bytes(), str(path)


def _normalize_text(text: str) -> str:
    # 保留行结构便于模型识别标题；压缩连续空白与空行。
    lines = [re.sub(r"[ \t\u3000]+", " ", line).strip() for line in str(text or "").splitlines()]
    return "\n".join(line for line in lines if line)
