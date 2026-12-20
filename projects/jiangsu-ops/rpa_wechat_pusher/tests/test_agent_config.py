from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agent

# 覆盖 load_config/apply_ocr_setting 的 enable_ocr 行为；不碰真实微信与真实 data/。
CONFIG_TEMPLATE = """[backend]
base_url = "http://127.0.0.1:8000"
token = "unit-test-token"

[wechat]
group_name = "测试群"
message_prefix = "【站点告警】"
{extra_wechat}
[agent]
poll_interval_seconds = 15
"""


class LoadConfigOcrTests(unittest.TestCase):
    def load(self, extra_wechat: str) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(
                CONFIG_TEMPLATE.format(extra_wechat=extra_wechat), encoding="utf-8"
            )
            with patch.object(agent, "CONFIG_PATH", path):
                return agent.load_config()

    def test_enable_ocr_defaults_to_true(self):
        self.assertTrue(self.load("")["enable_ocr"])

    def test_enable_ocr_false_parsed(self):
        self.assertFalse(self.load("enable_ocr = false\n")["enable_ocr"])

    def test_enable_ocr_rejects_non_bool(self):
        with self.assertRaisesRegex(agent.ConfigError, "enable_ocr"):
            self.load('enable_ocr = "false"\n')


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
