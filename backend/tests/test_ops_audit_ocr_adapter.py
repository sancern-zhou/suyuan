from app.services.ops_audit.semantic import ocr_adapter


def test_extract_attachment_text_returns_error_for_missing_file():
    result = ocr_adapter.extract_attachment_text("does-not-exist.png")

    assert result["status"] == "error"
    assert result["confidence"] == 0.0
    assert "不存在" in result["error"]


