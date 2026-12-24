from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import httpx

import agent

# run_round / handle_message / main 的多后端行为；后端接口与微信发送全部用替身，
# 不发网络请求、不碰真实微信与真实 data/。


def make_backend(name: str, **overrides) -> dict:
    backend = {
        "name": name,
        "base_url": f"http://{name}.test",
        "token": f"token-{name}",
        "prefix": "/api/push",
        "group_name": f"{name}-默认群",
        "message_prefix": "",
        "agent_id": "unit-test-host",
    }
    backend.update(overrides)
    return backend


def make_cfg(*backends: dict, **overrides) -> dict:
    cfg = {
        "backends": list(backends),
        "enable_ocr": True,
        "poll_interval_seconds": 15,
        "send_retry": 0,
        "send_retry_delay_seconds": 0,
        "http_timeout_seconds": 1,
    }
    cfg.update(overrides)
    return cfg


def new_state() -> dict:
    return {"failures": 0, "retry_after": 0.0}


def message(id: str, text: str | None = None, **extra) -> dict:
    return {"id": id, "text": text if text is not None else f"正文-{id}", **extra}


class FakeSender:
    """替身发送器：记录（群, 文本），可按正文片段制造发送失败。"""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail_for: str | None = None

    def send_text(self, group_name: str, text: str) -> None:
        if self.fail_for is not None and self.fail_for in text:
            raise RuntimeError(f"模拟发送失败：{text}")
        self.sent.append((group_name, text))


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = "not-json"

    def json(self):
        if self._payload is None:
            raise ValueError("模拟：响应不是 JSON")
        return self._payload


class IsolatedAgentTestCase(unittest.TestCase):
    """把 agent 的落盘位置与日志指到临时目录，后端接口换成替身。"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data_dir = Path(tmp.name)
        for target, value in (
            ("DATA_DIR", data_dir),
            ("LOG_PATH", data_dir / "agent.log"),
            ("SENT_MARKERS_PATH", data_dir / "sent_markers.json"),
        ):
            stopper = patch.object(agent, target, value)
            stopper.start()
            self.addCleanup(stopper.stop)
        self.lines: list[str] = []
        stopper = patch.object(agent, "log", lambda message: self.lines.append(message))
        stopper.start()
        self.addCleanup(stopper.stop)
        self.acks: list[tuple[str, str, str, str | None]] = []
        stopper = patch.object(
            agent,
            "ack",
            lambda cfg, backend, message_id, status, detail=None: self.acks.append(
                (backend["name"], message_id, status, detail)
            )
            or True,
        )
        stopper.start()
        self.addCleanup(stopper.stop)
        self.sender = FakeSender()
        self.markers = {"markers": {}}
        self.requests: list[str] = []
        self.pending: dict[str, list[dict]] = {}
        self.unreachable: set[str] = set()
        self.non_json: set[str] = set()
        self.status_override: dict[str, int] = {}
        stopper = patch.object(agent.httpx, "get", self.fake_get)
        stopper.start()
        self.addCleanup(stopper.stop)
        stopper = patch.object(agent.time, "sleep", lambda seconds: None)
        stopper.start()
        self.addCleanup(stopper.stop)
        # --test 等模式会占单实例锁端口（线上 agent 正占着它）：单测里一律换成替身，不绑真实端口
        self.lock = Mock(return_value=object())
        stopper = patch.object(agent, "acquire_instance_lock", self.lock)
        stopper.start()
        self.addCleanup(stopper.stop)

    def fake_get(self, url, params=None, headers=None, timeout=None):
        self.requests.append(url)
        name = url.split("//", 1)[1].split(".", 1)[0]  # http://a.test/api/push/pending → a
        if name in self.unreachable:
            raise httpx.ConnectTimeout(f"simulated timeout for {url}")
        if name in self.non_json:
            return FakeResponse(200, None)
        return FakeResponse(
            self.status_override.get(name, 200), {"messages": self.pending.get(name, [])}
        )

    def sent_ids(self) -> list[str]:
        return [text.removeprefix("正文-") for _, text in self.sender.sent]

    def run_round(self, cfg: dict, states: dict | None = None, dry_run: bool = False, start: int = 0) -> None:
        backends = cfg["backends"]
        agent.run_round(cfg, self.markers, self.sender, dry_run, states or {b["name"]: new_state() for b in backends}, start)


class RoutingTests(IsolatedAgentTestCase):
    def test_target_group_routes_and_falls_back_to_default_group(self):
        first = make_backend("first")
        self.pending["first"] = [message("m1", target_group="运维一组"), message("m2")]
        self.run_round(make_cfg(first))
        self.assertEqual(self.sender.sent, [("运维一组", "正文-m1"), ("first-默认群", "正文-m2")])
        self.assertEqual(self.acks, [("first", "m1", "sent", None), ("first", "m2", "sent", None)])

    def test_blank_target_group_falls_back_to_default_group(self):
        self.pending["first"] = [message("m1", target_group="   ")]
        self.run_round(make_cfg(make_backend("first")))
        self.assertEqual(self.sender.sent, [("first-默认群", "正文-m1")])

    def test_message_prefix_is_per_backend_and_never_doubled(self):
        self.pending["first"] = [message("m1", "不带前缀"), message("m2", "【污染原因分析】自带前缀")]
        self.pending["second"] = [message("m3", "不带前缀")]
        self.run_round(make_cfg(make_backend("first", message_prefix="【告警】"), make_backend("second")))
        self.assertEqual(
            self.sender.sent,
            [("first-默认群", "【告警】不带前缀"), ("second-默认群", "不带前缀"), ("first-默认群", "【污染原因分析】自带前缀")],
        )

    def test_same_message_id_on_two_backends_is_sent_to_each(self):
        self.pending["first"] = [message("m1")]
        self.pending["second"] = [message("m1", "另一条同号消息")]
        self.run_round(make_cfg(make_backend("first"), make_backend("second")))
        self.assertEqual(self.sender.sent, [("first-默认群", "正文-m1"), ("second-默认群", "另一条同号消息")])
        self.assertEqual(sorted(self.markers["markers"]), ["first:m1", "second:m1"])
        self.assertEqual([(a, b, c) for a, b, c, _ in self.acks], [("first", "m1", "sent"), ("second", "m1", "sent")])


class AlternationTests(IsolatedAgentTestCase):
    def test_backends_alternate_one_message_at_a_time(self):
        self.pending["first"] = [message("f1"), message("f2"), message("f3")]
        self.pending["second"] = [message("s1")]
        self.run_round(make_cfg(make_backend("first"), make_backend("second")))
        self.assertEqual(self.sent_ids(), ["f1", "s1", "f2", "f3"])

    def test_round_start_rotates_so_the_first_listed_backend_is_not_always_first(self):
        self.pending["first"] = [message("f1"), message("f2")]
        self.pending["second"] = [message("s1")]
        self.run_round(make_cfg(make_backend("first"), make_backend("second")), start=1)
        self.assertEqual(self.sent_ids(), ["s1", "f1", "f2"])

    def test_single_backend_drains_its_batch_in_order(self):
        self.pending["only"] = [message("a"), message("b")]
        self.run_round(make_cfg(make_backend("only")))
        self.assertEqual(self.sent_ids(), ["a", "b"])

    def test_message_without_id_or_text_is_skipped_and_not_acked(self):
        self.pending["first"] = [{"id": "", "text": "无号"}, {"id": "m2", "text": ""}, message("m3")]
        self.run_round(make_cfg(make_backend("first")))
        self.assertEqual(self.sent_ids(), ["m3"])
        self.assertEqual(self.acks, [("first", "m3", "sent", None)])


class FailureAccountingTests(IsolatedAgentTestCase):
    def test_sent_marker_only_re_acks_and_never_resends(self):
        self.markers["markers"]["first:m1"] = "2026-12-23T20:00:00"
        self.pending["first"] = [message("m1")]
        self.run_round(make_cfg(make_backend("first")))
        self.assertEqual(self.sender.sent, [])
        self.assertEqual(self.acks, [("first", "m1", "sent", "本地已发送标记补回执")])

    def test_failed_send_acks_failed_and_leaves_no_marker(self):
        self.sender.fail_for = "正文"
        self.pending["first"] = [message("m1")]
        self.run_round(make_cfg(make_backend("first")))
        self.assertEqual(self.acks[0][:3], ("first", "m1", "failed"))
        self.assertIn("模拟发送失败", self.acks[0][3])
        self.assertEqual(self.markers["markers"], {})

    def test_crashing_message_does_not_stop_the_other_backend(self):
        self.pending["first"] = [message("f1")]
        self.pending["second"] = [message("s1")]
        real_save = agent.save_markers
        saves: list[int] = []

        def flaky_save(markers: dict) -> None:
            saves.append(1)
            if len(saves) == 1:  # 只让 first 那条消息的标记落盘失败
                raise OSError("模拟：标记落盘失败")
            real_save(markers)

        with patch.object(agent, "save_markers", flaky_save):
            self.run_round(make_cfg(make_backend("first"), make_backend("second")))
        # first 的消息发出后在落标记时异常：不回执、下一轮重试；second 照常发完并回执
        self.assertEqual(self.sent_ids(), ["f1", "s1"])
        self.assertEqual(self.acks, [("second", "s1", "sent", None)])
        self.assertTrue(any("[first] 消息 f1 处理异常" in line for line in self.lines))

    def test_wechat_unavailable_leaves_everything_queued(self):
        self.pending["first"] = [message("f1")]
        self.pending["second"] = [message("s1")]
        cfg = make_cfg(make_backend("first"), make_backend("second"))
        agent.run_round(cfg, self.markers, None, False, {"first": new_state(), "second": new_state()})
        self.assertEqual(self.sender.sent, [])
        self.assertEqual(self.acks, [])


class BackendOutageTests(IsolatedAgentTestCase):
    def test_unreachable_backend_does_not_block_the_other(self):
        self.unreachable = {"second"}
        self.pending["first"] = [message("f1")]
        states = {"first": new_state(), "second": new_state()}
        self.run_round(make_cfg(make_backend("first"), make_backend("second")), states)
        self.assertEqual(self.sent_ids(), ["f1"])
        self.assertEqual(states["second"]["failures"], 1)
        self.assertGreater(states["second"]["retry_after"], agent.time.time())
        self.assertTrue(any("[second] 后端不可达" in line and "30 秒后重试" in line for line in self.lines))

    def test_backend_is_not_polled_again_until_its_backoff_expires(self):
        self.unreachable = {"second"}
        states = {"first": new_state(), "second": new_state()}
        cfg = make_cfg(make_backend("first"), make_backend("second"))
        self.run_round(cfg, states)
        self.unreachable.clear()
        self.pending["second"] = [message("s1")]
        before = self.requests.count("http://second.test/api/push/pending")
        self.run_round(cfg, states)  # 暂停期内：不再去拉 second
        self.assertEqual(self.requests.count("http://second.test/api/push/pending"), before)
        self.assertEqual(self.sent_ids(), [])
        states["second"]["retry_after"] = 0.0
        self.run_round(cfg, states)  # 暂停期过：恢复轮询并补发
        self.assertEqual(self.sent_ids(), ["s1"])
        self.assertEqual(states["second"], {"failures": 0, "retry_after": 0.0})
        self.assertTrue(any("[second] 后端恢复" in line for line in self.lines))

    def test_repeated_failures_back_off_to_the_cap(self):
        self.unreachable = {"second"}
        states = {"second": new_state()}
        cfg = make_cfg(make_backend("second"))
        for _ in range(4):
            states["second"]["retry_after"] = 0.0
            self.run_round(cfg, states)
        self.assertEqual(states["second"]["failures"], 4)
        self.assertAlmostEqual(states["second"]["retry_after"] - agent.time.time(), agent.BACKOFF_MAX_SECONDS, delta=1)
        self.assertTrue(any("60 秒后重试" in line for line in self.lines))

    def test_auth_errors_are_reported_each_round_without_backoff(self):
        self.status_override["second"] = 401
        states = {"first": new_state(), "second": new_state()}
        cfg = make_cfg(make_backend("first"), make_backend("second"))
        for _ in range(2):
            self.run_round(cfg, states)
        self.assertEqual(states["second"], {"failures": 0, "retry_after": 0.0})
        self.assertEqual(self.requests.count("http://second.test/api/push/pending"), 2)
        self.assertTrue(any("[second] 后端返回 401" in line for line in self.lines))

    def test_disabled_interface_and_server_errors_are_reported(self):
        self.status_override["first"] = 403
        self.status_override["second"] = 502
        states = {"first": new_state(), "second": new_state()}
        self.run_round(make_cfg(make_backend("first"), make_backend("second")), states)
        self.assertTrue(any("[first] 后端返回 403" in line for line in self.lines))
        self.assertTrue(any("[second] 拉取待发消息失败：HTTP 502" in line for line in self.lines))

    def test_non_json_200_is_reported_and_does_not_stop_the_other(self):
        self.non_json = {"first"}
        self.pending["second"] = [message("s1")]
        self.run_round(make_cfg(make_backend("first"), make_backend("second")))
        self.assertEqual(self.sent_ids(), ["s1"])
        self.assertTrue(any("[first] 待发响应不是合法 JSON" in line for line in self.lines))


class DryRunTests(IsolatedAgentTestCase):
    def test_prints_every_backend_without_sending_or_acking(self):
        self.pending["first"] = [message("f1", target_group="运维一组"), message("f2")]
        self.pending["second"] = [message("s1", media=[1, 2], attachments=[{"path": "a.docx"}])]
        self.run_round(make_cfg(make_backend("first"), make_backend("second")), dry_run=True)
        self.assertEqual(self.sender.sent, [])
        self.assertEqual(self.acks, [])
        printed = [line for line in self.lines if line.startswith("[dry-run]")]
        self.assertEqual(len(printed), 3)
        self.assertTrue(any("将发到「运维一组」：正文-f1" in line for line in printed))
        self.assertTrue(any("将发到「second-默认群」：正文-s1...（附图 2 张，附件 1 份）" in line for line in printed))


class MainArgumentTests(IsolatedAgentTestCase):
    def run_main(self, argv: list[str], config_text: str) -> tuple[int, str]:
        path = agent.SENT_MARKERS_PATH.parent / "config.toml"
        path.write_text(config_text, encoding="utf-8")
        errors = io.StringIO()
        with (
            patch.object(agent, "CONFIG_PATH", path),
            patch.object(agent.sys, "argv", ["agent.py", *argv]),  # main() 从 sys.argv 取参数
            contextlib.redirect_stderr(errors),
        ):
            code = agent.main()
        return code, errors.getvalue()

    def two_backends_config(self) -> str:
        return (
            '[[backend]]\nname = "first"\nbase_url = "http://first.test"\ntoken = "t1"\n'
            'prefix = "/api/push"\ngroup_name = "甲群"\n'
            '[[backend]]\nname = "second"\nbase_url = "http://second.test"\ntoken = "t2"\n'
            'prefix = "/api/push"\ngroup_name = "乙群"\n'
        )

    def test_dry_run_never_takes_the_single_instance_lock(self):
        code, _ = self.run_main(["--dry-run"], self.two_backends_config())
        self.assertEqual(code, 0)
        self.lock.assert_not_called()
        self.assertEqual(self.requests, ["http://first.test/api/push/pending", "http://second.test/api/push/pending"])

    def test_backend_flag_limits_dry_run_to_that_backend(self):
        code, _ = self.run_main(["--dry-run", "--backend", "second"], self.two_backends_config())
        self.assertEqual(code, 0)
        self.assertEqual(self.requests, ["http://second.test/api/push/pending"])

    def test_unknown_backend_name_lists_what_is_configured(self):
        code, errors = self.run_main(["--dry-run", "--backend", "nope"], self.two_backends_config())
        self.assertEqual(code, 1)
        self.assertIn("nope", errors)
        self.assertIn("first、second", errors)
        self.assertEqual(self.requests, [])

    def test_test_flag_needs_a_backend_when_several_are_configured(self):
        code, errors = self.run_main(["--test", "你好"], self.two_backends_config())
        self.assertEqual(code, 1)
        self.assertIn("--backend", errors)

    def test_test_flag_sends_to_the_named_backends_default_group(self):
        fake = FakeSender()
        with patch.object(agent, "WeChatSender", lambda: fake):
            code, _ = self.run_main(["--backend", "second", "--test", "你好"], self.two_backends_config())
        self.assertEqual(code, 0)
        self.assertEqual(fake.sent, [("乙群", "你好")])

    def test_broken_config_is_a_clean_error_not_a_traceback(self):
        code, errors = self.run_main(["--dry-run"], "[[backend]\nname = ")
        self.assertEqual(code, 1)
        self.assertIn("config.toml", errors)


if __name__ == "__main__":
    unittest.main()
