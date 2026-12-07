"""PDF 文本摘要提取的离线测试（不访问真实附件服务）。"""

from __future__ import annotations

import fitz

from app.services.ops_audit.semantic import document_text


class _FakeResponse:
    def __init__(self, content: bytes):
        self.content = content
        self.headers = {"Content-Length": str(len(content))}

    def raise_for_status(self) -> None:
        return None


def _pdf_payload(lines: list[str]) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=480, height=240)
    y = 48
    for line in lines:
        page.insert_text((36, y), line)
        y += 24
    payload = doc.tobytes()
    doc.close()
    return payload


def test_extract_pdf_text_excerpts_reads_text_layer(monkeypatch):
    payload = _pdf_payload(["no outing this month", "instrument clock and datalogger clock check"])
    monkeypatch.setenv("OPS_ATTACHMENT_BASE_URL", "https://attachments.example")
    monkeypatch.setattr(
        document_text,
        "guarded_get",
        lambda *args, **kwargs: _FakeResponse(payload),
    )

    items = document_text.extract_pdf_text_excerpts(
        [{"name": "粤ABK983 11月任务.pdf", "filepath": "/WebFiles/2026/11/x.pdf"}]
    )

    assert len(items) == 1
    assert items[0]["status"] == "success"
    assert "instrument clock and datalogger clock check" in items[0]["text"]
    assert items[0]["page_count"] == 1


def test_extract_pdf_text_excerpts_skips_non_pdf_and_limits_files(monkeypatch):
    payload = _pdf_payload(["instrument clock check"])
    monkeypatch.setenv("OPS_ATTACHMENT_BASE_URL", "https://attachments.example")
    calls = []

    def fake_guarded_get(url, **kwargs):
        calls.append(url)
        return _FakeResponse(payload)

    monkeypatch.setattr(document_text, "guarded_get", fake_guarded_get)

    items = document_text.extract_pdf_text_excerpts(
        [
            {"name": "现场照片.jpg", "filepath": "/WebFiles/1.jpg"},
            {"name": "1.pdf", "filepath": "/WebFiles/1.pdf"},
            {"name": "2.pdf", "filepath": "/WebFiles/2.pdf"},
            {"name": "3.pdf", "filepath": "/WebFiles/3.pdf"},
        ],
        max_files=2,
    )

    assert [item["filename"] for item in items] == ["1.pdf", "2.pdf"]
    assert len(calls) == 2


def test_extract_pdf_text_excerpts_fail_open_on_download_error(monkeypatch):
    monkeypatch.setenv("OPS_ATTACHMENT_BASE_URL", "https://attachments.example")

    def broken(_url, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(document_text, "guarded_get", broken)

    items = document_text.extract_pdf_text_excerpts(
        [{"name": "x.pdf", "filepath": "/WebFiles/x.pdf"}]
    )

    assert items[0]["status"] == "error"
    assert "下载PDF失败" in items[0]["error"]
