"""江苏微信群推送文件队列单元测试：入队、target_group、顺序、归档清理。"""

from __future__ import annotations

import json
import os
import time

import pytest

from app.scenarios.jiangsu_wechat_push import wechat_push_queue as queue


def _status_path(tmp_path, status):
    return tmp_path / queue.QUEUE_DIR_NAME / status


def test_enqueue_writes_target_group_top_level(tmp_path):
    record = queue.enqueue_wechat_message(
        "smart_event_dispatch",
        "【智能事件派单】正文",
        target_group="江苏苏力运维群",
        metadata={"event_id": "evt-1", "site_id": "1005A"},
        root=tmp_path,
    )

    assert record is not None
    assert record["kind"] == "smart_event_dispatch"
    assert record["target_group"] == "江苏苏力运维群"
    assert record["metadata"]["event_id"] == "evt-1"
    assert record["attempts"] == 0
    stored = json.loads(
        (_status_path(tmp_path, queue.PENDING_DIR) / f"{record['id']}.json").read_text(
            encoding="utf-8"
        )
    )
    assert stored["target_group"] == "江苏苏力运维群"
    assert stored["text"] == "【智能事件派单】正文"


def test_enqueue_blank_target_group_omits_field(tmp_path):
    """空/纯空白 target_group 不写键，agent 回落默认群。"""
    record = queue.enqueue_wechat_message(
        "smart_event_dispatch", "正文", target_group="   ", root=tmp_path
    )
    assert record is not None
    assert "target_group" not in record


def test_enqueue_without_media_defaults_empty_and_strips_blank_metadata(tmp_path):
    record = queue.enqueue_wechat_message(
        "smart_event_dispatch",
        "正文",
        metadata={"event_id": "evt-1", "site_name": None, "note": ""},
        root=tmp_path,
    )
    assert record["media"] == []
    assert record["metadata"] == {"event_id": "evt-1"}


def test_list_pending_orders_by_enqueue_time_and_skips_broken_file(tmp_path):
    first = queue.enqueue_wechat_message("smart_event_dispatch", "第一条", root=tmp_path)
    second = queue.enqueue_wechat_message("smart_event_dispatch", "第二条", root=tmp_path)
    broken = _status_path(tmp_path, queue.PENDING_DIR) / "wx-broken.json"
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_text("{not-json", encoding="utf-8")

    messages = queue.list_pending_messages(root=tmp_path)

    assert [m["id"] for m in messages] == [first["id"], second["id"]]
    assert queue.list_pending_messages(limit=1, root=tmp_path)[0]["id"] == first["id"]


def test_ack_unknown_and_invalid_ids(tmp_path):
    assert queue.ack_message("wx-none", "sent", root=tmp_path) == "unknown"
    with pytest.raises(ValueError):
        queue.ack_message("../escape", "sent", root=tmp_path)
    with pytest.raises(ValueError):
        queue.ack_message("wx-1", "maybe", root=tmp_path)


def test_find_message_prefers_pending_and_falls_back_to_archive(tmp_path):
    record = queue.enqueue_wechat_message(
        "smart_event_dispatch", "正文", target_group="测试群", root=tmp_path
    )

    assert queue.find_message(record["id"], root=tmp_path)["id"] == record["id"]
    queue.ack_message(record["id"], "sent", root=tmp_path)
    assert queue.find_message(record["id"], root=tmp_path)["target_group"] == "测试群"
    assert queue.find_message("wx-none", root=tmp_path) is None
    assert queue.find_message("../escape", root=tmp_path) is None


def test_ack_failed_requeues_then_archives_after_max_attempts(tmp_path):
    record = queue.enqueue_wechat_message("smart_event_dispatch", "正文", root=tmp_path)

    assert queue.ack_message(record["id"], "failed", detail="微信窗口未找到", root=tmp_path) == "requeued"
    assert queue.ack_message(record["id"], "failed", root=tmp_path) == "requeued"
    pending = queue.list_pending_messages(root=tmp_path)
    assert len(pending) == 1
    assert pending[0]["attempts"] == 2
    assert "微信窗口" in pending[0]["last_error"]

    assert queue.ack_message(record["id"], "failed", root=tmp_path) == "archived_failed"
    assert queue.list_pending_messages(root=tmp_path) == []
    assert queue.push_status_snapshot(root=tmp_path)["failed_count"] == 1


def test_cleanup_archive_keeps_recent_files(tmp_path):
    record = queue.enqueue_wechat_message("smart_event_dispatch", "正文", root=tmp_path)
    queue.ack_message(record["id"], "sent", root=tmp_path)
    archived = _status_path(tmp_path, queue.SENT_DIR) / f"{record['id']}.json"
    old_stamp = time.time() - 30 * 86400
    os.utime(archived, (old_stamp, old_stamp))

    removed = queue.cleanup_archive(keep_days=7, root=tmp_path)

    assert removed == 1
    assert not archived.exists()


def test_enqueue_normalizes_attachments_and_keeps_media_semantics(tmp_path):
    record = queue.enqueue_wechat_message(
        "smart_event_dispatch",
        "【智能事件派单】带附件正文",
        target_group="武汉天虹运维群",
        media=["backend_data_registry/jiangsu_smart_events/chart.png"],
        attachments=[
            {
                "path": "backend/backend_data_registry/reports/r1/report.docx",
                "filename": "派单通报_20261220.docx",
                "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            },
            {"path": "  ", "filename": "blank.docx"},
            "backend/backend_data_registry/reports/r2/report.pdf",
        ],
        metadata={"event_id": "evt-2"},
        root=tmp_path,
    )

    assert record is not None
    assert record["media"] == ["backend_data_registry/jiangsu_smart_events/chart.png"]
    assert record["attachments"] == [
        {
            "path": "backend/backend_data_registry/reports/r1/report.docx",
            "filename": "派单通报_20261220.docx",
            "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        },
        {"path": "backend/backend_data_registry/reports/r2/report.pdf"},
    ]
    stored = json.loads(
        (_status_path(tmp_path, queue.PENDING_DIR) / f"{record['id']}.json").read_text(
            encoding="utf-8"
        )
    )
    assert stored["attachments"] == record["attachments"]


def test_list_pending_holds_attachments_for_agents_without_capability(tmp_path):
    plain = queue.enqueue_wechat_message("smart_event_dispatch", "纯文本", root=tmp_path)
    with_attachment = queue.enqueue_wechat_message(
        "smart_event_dispatch",
        "【智能事件派单】带附件",
        attachments=[{"path": "backend/backend_data_registry/reports/r/report.docx"}],
        root=tmp_path,
    )
    assert plain is not None and with_attachment is not None

    legacy_messages = queue.list_pending_messages(
        root=tmp_path, supports_attachments=False
    )
    assert [item["id"] for item in legacy_messages] == [plain["id"]]

    capable_messages = queue.list_pending_messages(root=tmp_path)
    assert [item["id"] for item in capable_messages] == [plain["id"], with_attachment["id"]]


def test_enqueue_blank_text_returns_none(tmp_path):
    assert queue.enqueue_wechat_message("smart_event_dispatch", "  ", root=tmp_path) is None
    assert queue.push_status_snapshot(root=tmp_path)["pending_count"] == 0
