from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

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


def fake_proc(name: str, *args: str) -> Mock:
    proc = Mock()
    proc.info = {"name": name, "cmdline": list(args)}
    return proc


class FindProcessesTests(unittest.TestCase):
    """看门狗只认「解释器路径落在本目录内 + 脚本名」的进程。"""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def inside(self, interpreter: str, *args: str) -> Mock:
        """本目录内的解释器启动的进程。"""
        return fake_proc(Path(interpreter).name, str(self.root / interpreter), *args)

    def find(self, procs: list, *scripts: str) -> list:
        with (
            patch.object(watchdog, "ROOT", self.root),
            patch.object(watchdog.psutil, "process_iter", lambda attrs=None: procs),
        ):
            return watchdog.find_processes(*scripts)

    def test_agents_of_this_directory_are_found(self):
        # 便携包运行时，以及 venv 部署下的 launcher 与真实解释器两层
        runtime_agent = self.inside("runtime/pythonw.exe", "agent.py")
        venv_launcher = self.inside(".venv/Scripts/pythonw.exe", "agent.py")
        venv_child = self.inside(".venv/Scripts/pythonw.exe", "agent.py")
        found = self.find([runtime_agent, venv_launcher, venv_child], "agent")
        self.assertEqual(found, [runtime_agent, venv_launcher, venv_child])

    def test_agent_in_another_directory_is_ignored_even_with_the_same_folder_name(self):
        other = fake_proc(
            "pythonw.exe",
            r"E:\别的部署\rpa_wechat_pusher\runtime\pythonw.exe",
            "agent.py",
        )
        self.assertEqual(self.find([other], "agent"), [])

    def test_scripts_are_told_apart_by_name(self):
        agent_proc = self.inside("runtime/pythonw.exe", "agent.py")
        watchdog_proc = self.inside("runtime/pythonw.exe", "watchdog.py")
        control_proc = self.inside("runtime/python.exe", "control.py", "status")
        backup = self.inside("runtime/python.exe", "agent.py.bak")
        procs = [agent_proc, watchdog_proc, control_proc, backup]
        self.assertEqual(self.find(procs, "agent"), [agent_proc])
        self.assertEqual(self.find(procs, "watchdog"), [watchdog_proc])
        self.assertEqual(self.find(procs), [agent_proc, watchdog_proc])  # 缺省：agent + watchdog

    def test_non_python_process_or_bare_script_name_is_not_matched(self):
        node = fake_proc("node.exe", str(self.root / "runtime" / "node.exe"), "agent.py")
        bare = fake_proc("python.exe", "agent.py")  # 命令行首项不是落在某目录里的解释器路径
        self.assertEqual(self.find([node, bare], "agent"), [])


if __name__ == "__main__":
    unittest.main()
