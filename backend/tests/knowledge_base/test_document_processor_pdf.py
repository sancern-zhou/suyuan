import asyncio

import fitz

from app.knowledge_base.document_processor import (
    DocumentProcessor,
    _page_text_is_mojibake,
    _page_text_is_substantive,
)


def test_mojibake_text_layer_is_not_substantive():
    # GBK 文本层被按 Latin-1 解码后的典型结果（° C → ¡ã C，± → ¡À）
    garbled = "空气温度：(10-35) ¡ã C ; 相对湿度：(20-90) ¡ã ¡¤ " * 3
    assert _page_text_is_mojibake(garbled) is True
    assert _page_text_is_substantive(garbled) is False


def test_legal_symbols_are_not_treated_as_mojibake():
    # 第×页、± 的 ÷、£ 项目符号在老标准原件中合法，不能触发 OCR
    normal = (
        "证书编号××××××—×××× 第×页 共×页 £不外排 £连续排放，流量稳定 "
        "声级计测量范围 20~130 dB，最大允许误差 ±0.5 dB。" * 4
    )
    assert _page_text_is_mojibake(normal) is False
    assert _page_text_is_substantive(normal) is True


def test_dotted_toc_page_is_not_treated_as_mojibake():
    # 目录页的引导符 ·、第×页 的 × 都在老原件里合法，不能被判为乱码页
    toc = (
        "目 次\n"
        "1 适用范围··································································1\n"
        "2 规范性引用文件····························································2\n"
        "3 术语和定义································································3\n"
        "附录A ······································································19\n"
        "第×页 共×页\n"
    )
    assert _page_text_is_mojibake(toc) is False
    assert _page_text_is_substantive(toc) is True


def test_parse_ocrs_mojibake_text_layer_page(tmp_path, monkeypatch):
    pdf_path = tmp_path / "mojibake.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), "¡ã C ¡¤ ¡ã C ¡¤ ¡ã C ¡¤ ¡ã C ¡¤ ¡ã C ¡¤ ¡ã C ¡¤")
        page.draw_rect(fitz.Rect(72, 120, 200, 260), color=(0, 0, 0), fill=(0, 0, 0))
        document.save(pdf_path)

    processor = DocumentProcessor.__new__(DocumentProcessor)
    monkeypatch.setattr(processor, "_extract_tables_with_pdfplumber", lambda _path: [])

    ocr_pages: list[int] = []

    async def fake_ocr(_file_path, page_indices=None):
        ocr_pages.extend(page_indices)
        return {page_num: "空气温度：23 ℃" for page_num in page_indices}

    monkeypatch.setattr(processor, "_process_pdf_with_ocr", fake_ocr)

    content = asyncio.run(processor.parse(str(pdf_path)))

    assert ocr_pages == [0]
    assert "空气温度：23 ℃" in content
    assert "¡ã" not in content


def test_fast_pdf_parse_does_not_load_unstructured(tmp_path, monkeypatch):
    pdf_path = tmp_path / "text.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), "knowledge base PDF text")
        document.save(pdf_path)

    processor = DocumentProcessor.__new__(DocumentProcessor)
    monkeypatch.setattr(
        processor,
        "_get_unstructured",
        lambda: (_ for _ in ()).throw(
            AssertionError("PDF fast parsing must not load Unstructured")
        ),
    )
    monkeypatch.setattr(processor, "_extract_tables_with_pdfplumber", lambda _path: [])

    page_texts, tables_by_page, graphic_pages = processor._try_fast_pdf_parse(
        str(pdf_path)
    )

    assert "knowledge base PDF text" in page_texts[0]
    assert tables_by_page == {}
    assert graphic_pages == set()


def test_parse_ocrs_only_pages_without_text_layer(tmp_path, monkeypatch):
    pdf_path = tmp_path / "mixed.pdf"
    with fitz.open() as document:
        text_page = document.new_page()
        text_page.insert_text(
            (72, 72), "This page has a real text layer and must not be OCRed."
        )
        image_page = document.new_page()
        image_page.draw_rect(fitz.Rect(72, 72, 200, 200), color=(0, 0, 0), fill=(0, 0, 0))
        empty_page = document.new_page()
        document.save(pdf_path)

    processor = DocumentProcessor.__new__(DocumentProcessor)
    monkeypatch.setattr(processor, "_extract_tables_with_pdfplumber", lambda _path: [])

    calls: list[int] = []

    async def fake_ocr(_file_path, page_indices=None):
        calls.extend(page_indices)
        return {page_num: "扫描页识别文本" for page_num in page_indices}

    monkeypatch.setattr(processor, "_process_pdf_with_ocr", fake_ocr)

    content = asyncio.run(processor.parse(str(pdf_path)))

    assert calls == [1]
    assert "This page has a real text layer" in content
    assert "扫描页识别文本" in content


def test_parse_does_not_treat_watermark_only_pdf_as_text(tmp_path, monkeypatch):
    pdf_path = tmp_path / "watermark.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((72, 72), "学兔兔 www.bzfxw.com 标准下载")
        document.save(pdf_path)

    processor = DocumentProcessor.__new__(DocumentProcessor)
    monkeypatch.setattr(processor, "_extract_tables_with_pdfplumber", lambda _path: [])

    ocr_pages: list[int] = []

    async def fake_ocr(_file_path, page_indices=None):
        ocr_pages.extend(page_indices)
        return {page_num: "正文内容" for page_num in page_indices}

    monkeypatch.setattr(processor, "_process_pdf_with_ocr", fake_ocr)

    content = asyncio.run(processor.parse(str(pdf_path)))

    assert ocr_pages == [0]
    assert "正文内容" in content


def test_empty_table_skeleton_page_is_ocred(tmp_path, monkeypatch):
    # 矢量轮廓字/扫描页上 pdfplumber 只能提出空表格骨架（单元格全空）。
    # 这类页必须走 OCR，否则整页正文与表格会以空白静默丢失。
    pdf_path = tmp_path / "outline.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.draw_rect(
            fitz.Rect(72, 72, 400, 300), color=(0, 0, 0), fill=(1, 1, 1)
        )
        document.save(pdf_path)

    processor = DocumentProcessor.__new__(DocumentProcessor)
    monkeypatch.setattr(
        processor,
        "_extract_tables_with_pdfplumber",
        lambda _path: ["[表格 - 第1页]\n |  |  |  |\n |  |  |  |"],
    )

    ocr_pages: list[int] = []

    async def fake_ocr(_file_path, page_indices=None):
        ocr_pages.extend(page_indices)
        return {
            page_num: "表1 监测点位数量\n\n| 省份 | 点位数 |\n| --- | --- |\n| 江西 | 100 |"
            for page_num in page_indices
        }

    monkeypatch.setattr(processor, "_process_pdf_with_ocr", fake_ocr)

    content = asyncio.run(processor.parse(str(pdf_path)))

    assert ocr_pages == [0]
    assert "江西 | 100" in content.replace("\n", " ")
    # 空骨架表格不得混入内容
    assert "|  |  |  |" not in content


def test_substantive_table_page_keeps_extracted_table(tmp_path, monkeypatch):
    pdf_path = tmp_path / "table.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text(
            (72, 72),
            "Table 1 lists monitoring point counts for every province in detail.",
        )
        document.save(pdf_path)

    processor = DocumentProcessor.__new__(DocumentProcessor)
    monkeypatch.setattr(
        processor,
        "_extract_tables_with_pdfplumber",
        lambda _path: ["[表格 - 第1页]\n| 省份 | 点位数 |\n| 江西 | 100 |"],
    )

    async def fake_ocr(_file_path, page_indices=None):
        raise AssertionError("带真实文本层与真实表格的页不应再 OCR")

    monkeypatch.setattr(processor, "_process_pdf_with_ocr", fake_ocr)

    content = asyncio.run(processor.parse(str(pdf_path)))

    assert "monitoring point counts" in content
    assert "| 江西 | 100 |" in content


def test_no_text_layer_pdf_skips_table_extraction(tmp_path, monkeypatch):
    # 整份 PDF 无文本层时，pdfplumber 只产出空骨架且极慢，应直接跳过表格提取
    pdf_path = tmp_path / "scan.pdf"
    with fitz.open() as document:
        page = document.new_page()
        page.draw_rect(fitz.Rect(72, 72, 400, 300), color=(0, 0, 0), fill=(1, 1, 1))
        document.save(pdf_path)

    processor = DocumentProcessor.__new__(DocumentProcessor)

    def fail_tables(_path):
        raise AssertionError("无文本层 PDF 不应再跑 pdfplumber 表格提取")

    monkeypatch.setattr(processor, "_extract_tables_with_pdfplumber", fail_tables)

    page_texts, tables_by_page, graphic_pages = processor._try_fast_pdf_parse(
        str(pdf_path)
    )

    assert tables_by_page == {}
    assert graphic_pages == {0}
    assert page_texts == {0: ""}
