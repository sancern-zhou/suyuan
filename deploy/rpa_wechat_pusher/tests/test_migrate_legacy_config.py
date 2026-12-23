from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agent
import migrate_legacy_config as migrate

# 旧版单后端配置 → [[backend]] 列表的升级；只操作临时目录。

LEGACY = """[backend]
base_url = "http://127.0.0.1:8000/suyuan/"
token = "secret-token"

[wechat]
group_name = "测试群"
message_prefix = "【站点告警】"
enable_ocr = false

[agent]
poll_interval_seconds = 15
send_retry = 2
"""


class MigrateConfigTextTests(unittest.TestCase):
    def test_legacy_fields_move_into_one_backend_block(self):
        text = migrate.migrate_config_text(LEGACY, "demo", "/api/demo-wechat-push")
        cfg = self.load(text)
        (backend,) = cfg["backends"]
        self.assertEqual(backend["name"], "demo")
        self.assertEqual(backend["base_url"], "http://127.0.0.1:8000/suyuan")
        self.assertEqual(backend["token"], "secret-token")
        self.assertEqual(backend["prefix"], "/api/demo-wechat-push")
        self.assertEqual(backend["group_name"], "测试群")
        self.assertEqual(backend["message_prefix"], "【站点告警】")
        self.assertFalse(cfg["enable_ocr"])
        self.assertEqual(cfg["poll_interval_seconds"], 15)
        self.assertEqual(cfg["send_retry"], 2)

    def test_values_with_quotes_and_backslashes_survive(self):
        legacy = (
            '[backend]\nbase_url = "http://h/"\ntoken = "a\\"b\\\\c"\n'
            '[wechat]\ngroup_name = "说\\"你好\\"的群"\n'
        )
        cfg = self.load(migrate.migrate_config_text(legacy, "x", "/api/p"))
        self.assertEqual(cfg["backends"][0]["token"], 'a"b\\c')
        self.assertEqual(cfg["backends"][0]["group_name"], '说"你好"的群')

    def test_already_migrated_config_is_left_alone(self):
        current = '[[backend]]\nname = "a"\nbase_url = "http://a"\ntoken = "t"\nprefix = "/api/p"\ngroup_name = "g"\n'
        self.assertIsNone(migrate.migrate_config_text(current, "x", "/api/p"))

    def test_unrecognized_shape_is_left_alone(self):
        self.assertIsNone(migrate.migrate_config_text("[wechat]\nenable_ocr = true\n", "x", "/api/p"))

    def load(self, text: str) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text(text, encoding="utf-8")
            with patch.object(agent, "CONFIG_PATH", path):
                return agent.load_config()


class MigrateMarkersTests(unittest.TestCase):
    def test_bare_ids_get_the_backend_prefix_and_keep_timestamps(self):
        data, changed = migrate.migrate_markers(
            {"markers": {"wx-1": "2026-12-23T20:00:00", "wx-2": "2026-12-23T20:01:00"}}, "xuchang"
        )
        self.assertEqual(changed, 2)
        self.assertEqual(
            data["markers"],
            {"xuchang:wx-1": "2026-12-23T20:00:00", "xuchang:wx-2": "2026-12-23T20:01:00"},
        )

    def test_running_twice_changes_nothing(self):
        once, _ = migrate.migrate_markers({"markers": {"wx-1": "t"}}, "xuchang")
        twice, changed = migrate.migrate_markers(once, "xuchang")
        self.assertEqual(changed, 0)
        self.assertEqual(twice, once)

    def test_marker_file_without_markers_key_is_untouched(self):
        data = {"other": 1}
        self.assertEqual(migrate.migrate_markers(data, "x"), ({"other": 1}, 0))


class MainTests(unittest.TestCase):
    def test_end_to_end_upgrade_in_a_deployment_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "config.toml").write_text(LEGACY, encoding="utf-8")
            markers = root / "data" / "sent_markers.json"
            markers.write_text(json.dumps({"markers": {"wx-9": "2026-12-23T20:00:00"}}), encoding="utf-8")
            output = io.StringIO()
            with (
                patch.object(migrate, "ROOT", root),
                patch.object(migrate, "CONFIG_PATH", root / "config.toml"),
                patch.object(migrate, "MARKERS_PATH", markers),
                patch.object(agent, "CONFIG_PATH", root / "config.toml"),
                patch.object(migrate.sys, "argv", ["migrate_legacy_config.py", "--name", "demo", "--prefix", "/api/demo"]),
                contextlib.redirect_stdout(output),
            ):
                code = migrate.main()
                self.assertEqual(agent.load_config()["backends"][0]["name"], "demo")  # 补丁仍生效时校验
            self.assertEqual(code, 0)
            self.assertIn("config.toml 已升级", output.getvalue())
            self.assertNotIn("secret-token", output.getvalue())  # 令牌只进配置文件，不进输出
            backups = list(root.glob("config.toml.bak-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), LEGACY)
            self.assertIn("1 条的键改为「demo:消息 id」", output.getvalue())
            self.assertEqual(
                json.loads(markers.read_text(encoding="utf-8")),
                {"markers": {"demo:wx-9": "2026-12-23T20:00:00"}},
            )

    def test_running_again_is_a_no_op(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.toml").write_text(LEGACY, encoding="utf-8")
            output = io.StringIO()
            with (
                patch.object(migrate, "CONFIG_PATH", root / "config.toml"),
                patch.object(migrate, "MARKERS_PATH", root / "data" / "sent_markers.json"),  # 不存在
                patch.object(agent, "CONFIG_PATH", root / "config.toml"),
                patch.object(migrate.sys, "argv", ["migrate_legacy_config.py", "--name", "demo", "--prefix", "/api/demo"]),
                contextlib.redirect_stdout(output),
            ):
                self.assertEqual(migrate.main(), 0)
                upgraded = (root / "config.toml").read_text(encoding="utf-8")
                self.assertEqual(migrate.main(), 0)
            self.assertEqual((root / "config.toml").read_text(encoding="utf-8"), upgraded)
            self.assertEqual(len(list(root.glob("config.toml.bak-*"))), 1)
            self.assertIn("已是 [[backend]] 列表", output.getvalue())
            self.assertNotIn("条的键改为", output.getvalue())  # 没有标记文件：不产生、也不报错
            self.assertFalse((root / "data").exists())

    def test_bad_argument_leaves_the_original_config_untouched(self):
        # 复现 2026-12-23 的真实一幕：Git Bash 把 --prefix /api/x 转成了 C:/Program Files/Git/api/x
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.toml").write_text(LEGACY, encoding="utf-8")
            output = io.StringIO()
            with (
                patch.object(migrate, "CONFIG_PATH", root / "config.toml"),
                patch.object(migrate, "MARKERS_PATH", root / "data" / "sent_markers.json"),
                patch.object(agent, "CONFIG_PATH", root / "config.toml"),
                patch.object(migrate.sys, "argv", ["migrate_legacy_config.py", "--name", "demo", "--prefix", "C:/Git/api/demo"]),
                contextlib.redirect_stdout(output),
            ):
                self.assertEqual(migrate.main(), 1)
            self.assertEqual((root / "config.toml").read_text(encoding="utf-8"), LEGACY)
            self.assertEqual([path.name for path in root.iterdir()], ["config.toml"])  # 无备份、无残留临时文件
            self.assertIn("原 config.toml 未改动", output.getvalue())
            self.assertIn("prefix", output.getvalue())


if __name__ == "__main__":
    unittest.main()
