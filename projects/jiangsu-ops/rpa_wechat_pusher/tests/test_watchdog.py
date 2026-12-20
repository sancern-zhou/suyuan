from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import watchdog


class AgentInterpreterTests(unittest.TestCase):
    def resolve(self, root: Path, executable: Path) -> Path:
        with (
            patch.object(watchdog, "ROOT", root),
            patch.object(watchdog.sys, "executable", str(executable)),
        ):
            return watchdog.agent_pythonw()

    def test_prefers_venv_pythonw_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            venv_pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
            venv_pythonw.parent.mkdir(parents=True)
            venv_pythonw.touch()
            # 即使看门狗碰巧由别处解释器启动，只要 .venv 在就用 .venv
            self.assertEqual(
                self.resolve(root, Path(r"C:\Python313\pythonw.exe")), venv_pythonw
            )

    def test_portable_runtime_uses_sibling_pythonw(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            runtime_dir = root / "runtime"
            runtime_dir.mkdir()
            # 控制台 python.exe 或无窗口 pythonw.exe 启动看门狗，agent 都走无窗口解释器
            for name in ("python.exe", "pythonw.exe"):
                self.assertEqual(
                    self.resolve(root, runtime_dir / name), runtime_dir / "pythonw.exe"
                )

    def test_unknown_interpreter_keeps_venv_path_so_start_fails_loudly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(
                self.resolve(root, Path(r"C:\Python313\pythonw.exe")),
                root / ".venv" / "Scripts" / "pythonw.exe",
            )

    def test_start_agent_spawns_resolved_interpreter_with_unchanged_argv(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(watchdog, "ROOT", Path(tmp)),
            patch.object(watchdog.subprocess, "Popen") as popen,
        ):
            watchdog.start_agent()
        popen.assert_called_once_with(
            [str(Path(tmp) / ".venv" / "Scripts" / "pythonw.exe"), "agent.py"],
            cwd=tmp,
            creationflags=0x00000008 | 0x08000000,
        )


if __name__ == "__main__":
    unittest.main()
