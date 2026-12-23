from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agent

# 覆盖 WeChatSender 的「发送未确认 → 消息库回读查证」逻辑：
# 未确认但已落库按成功处理（绝不重发），未落库才允许重试。
# 全部用替身，不碰真实微信与真实 data/。

ALERT_TEXT = "【浓度告警】2026年12月13日19时10分，芙蓉广场站 CO 浓度快速上升。"
MARK = {
    "username": "44726860342@chatroom",
    "seq": 100,
    "ids": {(100, 5), (90, 4)},
}


class FakeDb:
    def __init__(self, rows):
        self.rows = rows

    def get_messages(self, user, limit=20, offset=0):
        return self.rows[:limit]

    def search_contact(self, name):
        return [{"username": MARK["username"]}]


class FakeGuiForVerify:
    """只服务 _verify_delivered：_get_db + search_contact。"""

    def __init__(self, db):
        self._db = db

    def _get_db(self):
        return self._db


class FakeGuiForSend:
    """服务 send_text 全流程：水位快照 + send_msg 返回值可编排。"""

    def __init__(self, send_results, mark=MARK, db_rows=None):
        self.send_results = list(send_results)
        self.mark = mark
        self.db = FakeDb(db_rows or [])
        self.send_calls = []

    def _send_watermark(self, group_name):
        if isinstance(self.mark, Exception):
            raise self.mark
        return self.mark

    def send_msg(self, text, who=None):
        self.send_calls.append(text)
        result = self.send_results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    def _get_db(self):
        return self.db

    def prepare_for_send(self):
        pass

    def search_contact(self, name):
        return [{"username": MARK["username"]}]


def ok_result(text=ALERT_TEXT):
    return {"status": "成功", "message": f"消息已发送：{text}", "data": {"content": text}}


def unconfirmed_result(text=ALERT_TEXT):
    return {
        "status": "失败",
        "message": "发送失败：多次重试未完成（最后一次卡在：已尝试发送但结果未确认，"
                   "为避免重复发送不再自动重试）",
        "data": {"content": text},
    }


def plain_failure():
    return {
        "status": "失败",
        "message": "发送失败：多次重试未完成（最后一次卡在：会话没打开）",
        "data": None,
    }


def landed_row(text=ALERT_TEXT, seq=110, local_id=6):
    return {"sort_seq": seq, "local_id": local_id, "content": text}


def make_sender(gui):
    sender = object.__new__(agent.WeChatSender)  # 跳过 __init__，不加载 wechatauto
    sender._gui = gui  # _get_gui 复用已注入的替身（会调用其 prepare_for_send）
    return sender


class SenderVerifyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for target, value in (
            ("DATA_DIR", Path(tmp.name)),
            ("LOG_PATH", Path(tmp.name) / "agent.log"),
            ("DB_VERIFY_TIMEOUT_SECONDS", 0.05),
            ("DB_VERIFY_INTERVAL_SECONDS", 0.01),
        ):
            stopper = patch.object(agent, target, value)
            stopper.start()
            self.addCleanup(stopper.stop)
        self.sender = None  # 各用例自建

    def build(self, gui):
        self.sender = make_sender(gui)
        return self.sender

    def test_success_short_circuits_without_verification(self):
        gui = FakeGuiForSend([ok_result()], db_rows=[])
        self.build(gui).send_text("测试群", ALERT_TEXT)
        self.assertEqual(gui.send_calls, [ALERT_TEXT])

    def test_unconfirmed_but_landed_is_success_never_resent(self):
        gui = FakeGuiForSend(
            [unconfirmed_result()],
            db_rows=[landed_row()],
        )
        self.build(gui).send_text("测试群", ALERT_TEXT)  # 不抛异常即按成功处理
        self.assertEqual(gui.send_calls, [ALERT_TEXT])  # 只调用过一次发送

    def test_unconfirmed_and_not_landed_raises_for_retry(self):
        gui = FakeGuiForSend(
            [unconfirmed_result()],
            db_rows=[
                landed_row(seq=95, local_id=3, text="旧消息"),
                landed_row(seq=100, local_id=5, text=ALERT_TEXT),  # 水位内的旧行
            ],
        )
        with self.assertRaisesRegex(RuntimeError, "查证未落库"):
            self.build(gui).send_text("测试群", ALERT_TEXT)
        self.assertEqual(gui.send_calls, [ALERT_TEXT])

    def test_unconfirmed_without_watermark_uses_plain_lookup(self):
        gui = FakeGuiForSend(
            [unconfirmed_result()],
            mark=None,
            db_rows=[landed_row(seq=0, local_id=1)],
        )
        self.build(gui).send_text("测试群", ALERT_TEXT)
        self.assertEqual(gui.send_calls, [ALERT_TEXT])

    def test_unconfirmed_without_watermark_and_missing_text_raises(self):
        gui = FakeGuiForSend(
            [unconfirmed_result()],
            mark=None,
            db_rows=[landed_row(seq=0, local_id=1, text="别的消息")],
        )
        with self.assertRaisesRegex(RuntimeError, "查证未落库"):
            self.build(gui).send_text("测试群", ALERT_TEXT)

    def test_watermark_snapshot_failure_degrades_to_plain_lookup(self):
        gui = FakeGuiForSend(
            [unconfirmed_result()],
            mark=RuntimeError("db locked"),
            db_rows=[landed_row(seq=0, local_id=1)],
        )
        self.build(gui).send_text("测试群", ALERT_TEXT)
        self.assertEqual(gui.send_calls, [ALERT_TEXT])

    def test_regular_failure_keeps_raising(self):
        gui = FakeGuiForSend([plain_failure()])
        with self.assertRaisesRegex(RuntimeError, "发送未确认："):
            self.build(gui).send_text("测试群", ALERT_TEXT)

    def test_unconfirmed_detector_matches_library_wording(self):
        self.assertTrue(agent.WeChatSender._unconfirmed(unconfirmed_result()))
        self.assertFalse(agent.WeChatSender._unconfirmed(ok_result()))
        self.assertFalse(agent.WeChatSender._unconfirmed(plain_failure()))
        self.assertFalse(agent.WeChatSender._unconfirmed(None))

    def test_unconfirmed_detector_with_real_wxresponse(self):
        """真实 WxResponse 重写了 __bool__：失败响应为 falsy。

        2026-12-23 事故根因——`result or {}` 把失败响应短路成空 dict，
        未确认判定恒 False，查证分支从未执行。替身必须用真类型覆盖。
        """
        from wechatauto.param import WxResponse

        failure = WxResponse.failure(
            "已尝试发送但结果未确认，为避免重复发送不再自动重试",
            data={"content": ALERT_TEXT},
        )
        self.assertFalse(bool(failure))  # 库的 falsy 语义（事故前提）
        self.assertTrue(agent.WeChatSender._unconfirmed(failure))
        self.assertEqual(agent.WeChatSender._result_field(failure, "status"), "失败")
        self.assertFalse(agent.WeChatSender._unconfirmed(WxResponse.success("ok")))

    def test_real_unconfirmed_then_landed_is_not_resent(self):
        """真实 WxResponse 走完整 send_text：未确认且已落库→不重发。"""
        from wechatauto.param import WxResponse

        gui = FakeGuiForSend(
            [WxResponse.failure(
                "已尝试发送但结果未确认，为避免重复发送不再自动重试",
                data={"content": ALERT_TEXT},
            )],
            db_rows=[landed_row()],
        )
        self.build(gui).send_text("测试群", ALERT_TEXT)
        self.assertEqual(gui.send_calls, [ALERT_TEXT])

    def test_real_unconfirmed_and_missing_raises_for_retry(self):
        from wechatauto.param import WxResponse

        gui = FakeGuiForSend(
            [WxResponse.failure(
                "已尝试发送但结果未确认，为避免重复发送不再自动重试",
                data={"content": ALERT_TEXT},
            )],
            db_rows=[landed_row(seq=100, local_id=5, text=ALERT_TEXT)],  # 仅水位内旧行
        )
        with self.assertRaisesRegex(RuntimeError, "查证未落库"):
            self.build(gui).send_text("测试群", ALERT_TEXT)


class RecentRowsFilterTests(unittest.TestCase):
    def test_rows_after_mark_excludes_old_and_watermarked(self):
        rows = [
            landed_row(seq=110, local_id=6),
            landed_row(seq=100, local_id=5, text="水位内旧消息"),
            landed_row(seq=90, local_id=4, text="更旧消息"),
        ]
        fresh = agent.WeChatSender._recent_rows_after(FakeDb(rows), MARK)
        self.assertEqual([r["local_id"] for r in fresh], [6])

    def test_rows_any_resolves_contact_and_reads(self):
        db = FakeDb([landed_row(seq=0, local_id=1)])
        rows = agent.WeChatSender._recent_rows_any(db, "测试群")
        self.assertEqual(len(rows), 1)

    def test_rows_any_returns_empty_when_contact_missing(self):
        class NoHitDb(FakeDb):
            def search_contact(self, name):
                return []

        self.assertEqual(agent.WeChatSender._recent_rows_any(NoHitDb([]), "测试群"), [])


if __name__ == "__main__":
    unittest.main()
