from __future__ import annotations

import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agent

# 覆盖 load_config / restrict_backends / apply_ocr_setting；不碰真实微信与真实 data/。


def backend(name: str = "demo", **overrides) -> str:
    """生成一段 [[backend]]；overrides 的值是 TOML 字面量，传 None 表示不写这一项。"""
    fields = {
        "base_url": '"http://127.0.0.1:8000/suyuan/"',
        "token": '"unit-test-token"',
        "prefix": '"/api/demo-wechat-push"',
        "group_name": '"测试群"',
        "message_prefix": '"【站点告警】"',
    }
    fields.update(overrides)
    body = "".join(f"{key} = {value}\n" for key, value in fields.items() if value is not None)
    return f'[[backend]]\nname = "{name}"\n{body}'


def config_text(*backends: str, wechat: str = "", agent: str = "") -> str:
    return "".join(backends) + f"\n[wechat]\n{wechat}\n[agent]\n{agent}\n"


class LoadConfigTests(unittest.TestCase):
    def load(self, text: str) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(text, encoding="utf-8")
            with patch.object(agent, "CONFIG_PATH", path):
                return agent.load_config()

    def test_enable_ocr_defaults_to_true(self):
        self.assertTrue(self.load(config_text(backend(), wechat=""))["enable_ocr"])

    def test_enable_ocr_false_parsed(self):
        self.assertFalse(self.load(config_text(backend(), wechat="enable_ocr = false\n"))["enable_ocr"])

    def test_enable_ocr_rejects_non_bool(self):
        with self.assertRaisesRegex(agent.ConfigError, "enable_ocr"):
            self.load(config_text(backend(), wechat='enable_ocr = "false"\n'))

    def test_backend_fields_parsed(self):
        cfg = self.load(config_text(backend()))
        self.assertEqual(len(cfg["backends"]), 1)
        parsed = cfg["backends"][0]
        self.assertEqual(parsed["name"], "demo")
        self.assertEqual(parsed["base_url"], "http://127.0.0.1:8000/suyuan")
        self.assertEqual(parsed["token"], "unit-test-token")
        self.assertEqual(parsed["prefix"], "/api/demo-wechat-push")
        self.assertEqual(parsed["group_name"], "测试群")
        self.assertEqual(parsed["message_prefix"], "【站点告警】")
        self.assertEqual(parsed["agent_id"], socket.gethostname())
        self.assertEqual(cfg["autostart_shortcut"], agent.DEFAULT_STARTUP_SHORTCUT)

    def test_several_backends_keep_order_and_own_settings(self):
        cfg = self.load(
            config_text(
                backend("first", token='"token-one"', group_name='"甲群"'),
                backend("second", token='"token-two"', group_name='"乙群"', message_prefix='""'),
            )
        )
        self.assertEqual([item["name"] for item in cfg["backends"]], ["first", "second"])
        self.assertEqual([item["token"] for item in cfg["backends"]], ["token-one", "token-two"])
        self.assertEqual([item["group_name"] for item in cfg["backends"]], ["甲群", "乙群"])
        self.assertEqual(cfg["backends"][1]["message_prefix"], "")

    def test_autostart_shortcut_can_be_renamed(self):
        cfg = self.load(config_text(backend(), agent='autostart_shortcut = "项目甲-推送看门狗.lnk"\n'))
        self.assertEqual(cfg["autostart_shortcut"], "项目甲-推送看门狗.lnk")

    def test_missing_backend_section_rejected(self):
        with self.assertRaisesRegex(agent.ConfigError, r"\[\[backend\]\]"):
            self.load(config_text())

    def test_legacy_single_backend_table_is_rejected(self):
        # 旧版单后端写法（[backend] 表）不再是合法配置：错误信息要指向新写法
        with self.assertRaisesRegex(agent.ConfigError, r"\[\[backend\]\]"):
            self.load('[backend]\nbase_url = "http://127.0.0.1:8000"\ntoken = "t"\n')

    def test_incomplete_backend_error_names_that_backend(self):
        with self.assertRaisesRegex(agent.ConfigError, "broken.*token"):
            self.load(config_text(backend("good"), backend("broken", token='""')))

    def test_placeholder_token_rejected(self):
        with self.assertRaisesRegex(agent.ConfigError, "token"):
            self.load(config_text(backend(token='"change-me"')))

    def test_missing_name_rejected(self):
        with self.assertRaisesRegex(agent.ConfigError, "name"):
            self.load('[[backend]]\nbase_url = "http://x"\ntoken = "t"\nprefix = "/api/p"\ngroup_name = "g"\n')

    def test_duplicate_name_rejected(self):
        with self.assertRaisesRegex(agent.ConfigError, "重复"):
            self.load(config_text(backend("same"), backend("same")))

    def test_bad_prefix_rejected(self):
        with self.assertRaisesRegex(agent.ConfigError, "prefix"):
            self.load(config_text(backend(prefix='"api/push"')))

    def test_bad_base_url_rejected(self):
        with self.assertRaisesRegex(agent.ConfigError, "base_url"):
            self.load(config_text(backend(base_url='"127.0.0.1:8000"')))


class RestrictBackendsTests(unittest.TestCase):
    def cfg(self) -> dict:
        return {"backends": [{"name": "first"}, {"name": "second"}], "keep": 1}

    def test_keeps_only_named_backend_and_the_rest_of_cfg(self):
        cfg = agent.restrict_backends(self.cfg(), "second")
        self.assertEqual([item["name"] for item in cfg["backends"]], ["second"])
        self.assertEqual(cfg["keep"], 1)

    def test_unknown_name_lists_what_is_configured(self):
        with self.assertRaisesRegex(agent.ConfigError, "first、second"):
            agent.restrict_backends(self.cfg(), "nope")


class ApplyOcrSettingTests(unittest.TestCase):
    def setUp(self):
        from wechatauto.param import WxParam

        self.flag_owner = WxParam
        self.original = WxParam.ENABLE_OCR
        self.addCleanup(setattr, WxParam, "ENABLE_OCR", self.original)
        # log() 会写 data/agent.log：指到临时目录，别污染真实日志
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for target, value in (
            ("DATA_DIR", Path(tmp.name)),
            ("LOG_PATH", Path(tmp.name) / "agent.log"),
        ):
            stopper = patch.object(agent, target, value)
            stopper.start()
            self.addCleanup(stopper.stop)

    def test_disabled_sets_wechatauto_flag(self):
        agent.apply_ocr_setting({"enable_ocr": False})
        self.assertFalse(self.flag_owner.ENABLE_OCR)

    def test_enabled_keeps_flag(self):
        self.flag_owner.ENABLE_OCR = True
        agent.apply_ocr_setting({"enable_ocr": True})
        self.assertTrue(self.flag_owner.ENABLE_OCR)


if __name__ == "__main__":
    unittest.main()
