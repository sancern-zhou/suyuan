from app.knowledge_base.document_processor import DocumentProcessor


def _processor() -> DocumentProcessor:
    processor = DocumentProcessor.__new__(DocumentProcessor)
    return processor


def test_content_coverage_ignores_table_reflow():
    processor = _processor()
    source = "| 章节 | 现有标准规定 | 调整情况 |\n| 4.2.2.4 | 检查风扇 | 删除风扇 |"
    produced = "| 章节 | 现有标准规定 | 调整情况 |\n|---|---|---|\n| 4.2.2.4 | 检查风扇 | 删除风扇 |"
    assert processor._content_coverage(source, produced) == 1.0


def test_content_coverage_detects_dropped_rows():
    processor = _processor()
    source = "经过调研由于风扇自身声音干扰目前的机箱设计一般没有使用风扇进行散热了"
    produced = "经过调研由于风扇自身声音干扰"
    coverage = processor._content_coverage(source, produced)
    assert coverage < 0.6


def test_guard_falls_back_to_sentence_chunking_when_rows_dropped(monkeypatch):
    processor = _processor()
    segment = "第一条 内容甲。第二条 内容乙。第三条 内容丙。第四条 内容丁。"
    lossy_chunks = [{"content": "第一条 内容甲。", "metadata": {}}]

    fallback_called = {}

    def fake_chunk_sync(content, strategy="llm", chunk_size=800, chunk_overlap=100):
        fallback_called["strategy"] = strategy
        return [{"content": content, "metadata": {}}]

    monkeypatch.setattr(processor, "_chunk_sync", fake_chunk_sync)

    result = processor._guard_segment_coverage(segment, lossy_chunks, 0)

    assert fallback_called["strategy"] == "sentence"
    assert "".join(c["content"] for c in result).count("内容") == 4


def test_guard_keeps_llm_chunks_when_coverage_is_high(monkeypatch):
    processor = _processor()
    segment = "第一条 内容甲。第二条 内容乙。"
    good_chunks = [{"content": segment, "metadata": {}}]

    def fail_chunk_sync(*args, **kwargs):
        raise AssertionError("覆盖度足够时不应回退到句子分块")

    monkeypatch.setattr(processor, "_chunk_sync", fail_chunk_sync)

    result = processor._guard_segment_coverage(segment, good_chunks, 0)

    assert result == good_chunks
