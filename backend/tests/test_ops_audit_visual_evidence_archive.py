"""视觉证据归档的路径约束：超长路径回退短码目录，短路径保持可读目录。"""

from __future__ import annotations

import hashlib
from pathlib import Path

from app.services.ops_audit.visual_evidence import _archive_one

RULE_ID = "ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW"


def _png_source(tmp_path: Path, name: str = "so2曲线.jpg") -> Path:
    source = tmp_path / name
    source.write_bytes(b"\x89PNG\r\n\x1a\nfake-image-bytes")
    return source


def test_short_path_keeps_readable_rule_dir(tmp_path: Path) -> None:
    source = _png_source(tmp_path)
    evidence_root = tmp_path / "exec" / "ops_audit" / "visual_evidence"
    result = _archive_one(
        {"source": str(source), "filename": source.name},
        evidence_root=evidence_root,
        working_order_code="CH2612171797490668374",
        rule_id=RULE_ID,
        persisted_by_source={},
    )
    assert result["status"] == "success"
    relative = Path(result["relative_path"])
    # 短路径保留完整规则 ID，便于人工翻目录
    assert relative.parts[-2] == RULE_ID
    assert result["filename"] == source.name


def _deep_evidence_root(tmp_path: Path) -> Path:
    """模拟生产布局：多段目录各自正常、总长逼近建目录上限（约 248 字符）。

    用一个调节段把 `evidence_root/工单号/短码` 精确垫到 232 字符：
    短码回退路径可创建（≤248，文件写入也留足余量），完整规则 ID 路径
    （+26 字符）超过 248 —— 这正是生产执行目录的形态。
    """
    digest = hashlib.sha256(RULE_ID.encode("utf-8")).hexdigest()[:12]
    order = "CH2612171797490668374"
    base = tmp_path / "seed"
    without_tune = len(str(base / "visual_evidence" / order / digest))
    tune_len = 232 - without_tune - 1
    assert 0 < tune_len <= 200, f"无法用调节段命中目标长度：需要 {tune_len}"
    return base / ("t" * tune_len) / "visual_evidence"


def test_overlong_path_falls_back_to_digest_rule_dir(tmp_path: Path) -> None:
    source = _png_source(tmp_path, name="一个特别特别长的多点校准曲线图片文件名.jpg")
    evidence_root = _deep_evidence_root(tmp_path)
    evidence_root.mkdir(parents=True)
    digest_dir = evidence_root / "CH2612171797490668374" / (
        hashlib.sha256(RULE_ID.encode("utf-8")).hexdigest()[:12]
    )
    assert len(str(digest_dir)) <= 248
    assert len(str(evidence_root / "CH2612171797490668374" / RULE_ID)) > 248
    result = _archive_one(
        {"source": str(source), "filename": source.name},
        evidence_root=evidence_root,
        working_order_code="CH2612171797490668374",
        rule_id=RULE_ID,
        persisted_by_source={},
    )
    assert result["status"] == "success"
    target = Path(result["local_path"])
    assert target.parent.name == digest_dir.name
    # 文件主名截断到 16 字符 + 10 位内容摘要
    assert len(target.name.split("_")[0]) <= 16
    assert len(target.stem.split("_")[-1]) == 10
    assert target.stat().st_size > 0


def test_overlong_path_manifest_context_is_preserved(tmp_path: Path) -> None:
    """短码目录不丢追溯信息：调用方（manifest/evidence）仍拿得到完整 rule_id 与来源。"""
    source = _png_source(tmp_path)
    evidence_root = _deep_evidence_root(tmp_path)
    evidence_root.mkdir(parents=True)
    result = _archive_one(
        {"source": str(source), "filename": source.name},
        evidence_root=evidence_root,
        working_order_code="CH2612171797490668374",
        rule_id=RULE_ID,
        persisted_by_source={},
    )
    assert result["status"] == "success"
    assert result["filename"] == source.name
    assert result["source"] == str(source)
