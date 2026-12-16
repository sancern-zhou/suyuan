"""read_file 图片读取：同时返回对话模型摘要与原生图片附件。"""

import base64

import pytest

from app.services import llm_service as llm_module
from app.tools.utility.read_file_tool import ReadFileTool


PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
)


@pytest.mark.asyncio
async def test_image_read_returns_conversation_summary_and_attachment(tmp_path, monkeypatch):
    image_path = tmp_path / "chart.png"
    image_path.write_bytes(PNG_1X1)
    captured = {}

    async def fake_chat_anthropic(**kwargs):
        captured.update(kwargs)
        return {"content": [{"type": "text", "text": "期次|城市|综合指数\n12/7|许昌|8.389"}]}

    monkeypatch.setattr(llm_module.llm_service, "chat_anthropic", fake_chat_anthropic)

    result = await ReadFileTool()._read_image_as_multimodal_attachment(
        image_path, image_path.stat().st_size
    )

    assert result["success"] is True
    assert result["data"]["analysis"] == "期次|城市|综合指数\n12/7|许昌|8.389"
    assert result["data"]["analysis_source"] == "conversation_model"
    assert result["attachments"][0]["type"] == "image"
    assert result["attachments"][0]["local_path"] == str(image_path)

    image_block, text_block = captured["messages"][0]["content"]
    assert image_block["type"] == "image"
    assert image_block["source"]["type"] == "base64"
    assert "完整表头" in text_block["text"]
    assert "不要计算" in text_block["text"]
    assert captured["temperature"] == 0


@pytest.mark.asyncio
async def test_image_summary_failure_keeps_native_attachment(tmp_path, monkeypatch):
    image_path = tmp_path / "chart.png"
    image_path.write_bytes(PNG_1X1)

    async def failing_chat_anthropic(**kwargs):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(llm_module.llm_service, "chat_anthropic", failing_chat_anthropic)

    result = await ReadFileTool()._read_image_as_multimodal_attachment(
        image_path, image_path.stat().st_size
    )

    assert result["success"] is True
    assert "analysis" not in result["data"]
    assert "model unavailable" in result["data"]["analysis_error"]
    assert result["attachments"][0]["type"] == "image"


@pytest.mark.asyncio
async def test_empty_image_is_rejected_without_calling_model(tmp_path, monkeypatch):
    image_path = tmp_path / "empty.png"
    image_path.write_bytes(b"")
    called = False

    async def fake_chat_anthropic(**kwargs):
        nonlocal called
        called = True
        return {"content": []}

    monkeypatch.setattr(llm_module.llm_service, "chat_anthropic", fake_chat_anthropic)

    result = await ReadFileTool()._read_image_as_multimodal_attachment(
        image_path, image_path.stat().st_size
    )

    assert result["success"] is False
    assert result["status"] == "failed"
    assert result["data"]["size"] == 0
    assert "为空" in result["data"]["error"]
    assert result["summary"].startswith("图片文件为空")
    assert called is False


@pytest.mark.asyncio
async def test_large_image_is_downscaled_before_summary(tmp_path, monkeypatch):
    import io
    import os

    Image = pytest.importorskip("PIL.Image")

    image_path = tmp_path / "evidence.jpg"
    raw = os.urandom(1600 * 1200 * 3)
    Image.frombytes("RGB", (1600, 1200), raw).save(image_path, "JPEG", quality=92)
    original_size = image_path.stat().st_size
    assert 512 * 1024 < original_size <= 5 * 1024 * 1024

    captured = {}

    async def fake_chat_anthropic(**kwargs):
        captured.update(kwargs)
        return {"content": [{"type": "text", "text": "摘要"}]}

    monkeypatch.setattr(llm_module.llm_service, "chat_anthropic", fake_chat_anthropic)

    result = await ReadFileTool()._read_image_as_multimodal_attachment(
        image_path, original_size
    )

    image_block = captured["messages"][0]["content"][0]
    assert image_block["source"]["media_type"] == "image/jpeg"
    decoded = base64.b64decode(image_block["source"]["data"])
    assert len(decoded) < original_size
    with Image.open(io.BytesIO(decoded)) as image:
        assert max(image.size) <= 1568
    assert result["data"]["analysis"] == "摘要"
