"""树级重启工具的判定逻辑（不触碰真实服务）。

脚本本体是部署机运维工具（deploy-local/，不进 main），但"单代校验""看门狗配置
读取""停树顺序"这些判断一错就会静默留下旧世代进程，因此按普通 Python 模块导入测试。
"""
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy-local" / "restart-backend-tree.py"


@pytest.fixture(scope="module")
def tool():
    spec = importlib.util.spec_from_file_location("restart_backend_tree", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wire(tool, monkeypatch, *, wrapper, primary, workers, listeners):
    monkeypatch.setattr(tool, "_tree", lambda service: (set(wrapper), set(primary), set(workers)))
    monkeypatch.setattr(tool, "_listeners", lambda port: set(listeners))


def test_single_generation_requires_one_wrapper_one_supervisor_and_no_strangers(tool, monkeypatch):
    _wire(tool, monkeypatch, wrapper=[10], primary=[11], workers=[12, 13], listeners=[11])
    assert tool._generation_ok("suyuan-web", 8000) is True

    # 端口上多出一个不认识 PID：旧世代仍在服务，必须判失败。
    _wire(tool, monkeypatch, wrapper=[10], primary=[11], workers=[12], listeners=[11, 99])
    assert tool._generation_ok("suyuan-web", 8000) is False

    # 两个 wrapper（重复注册）或两个 supervisor 都是异常。
    _wire(tool, monkeypatch, wrapper=[10, 20], primary=[11], workers=[], listeners=[11])
    assert tool._generation_ok("suyuan-web", 8000) is False
    _wire(tool, monkeypatch, wrapper=[10], primary=[11, 21], workers=[], listeners=[11])
    assert tool._generation_ok("suyuan-web", 8000) is False

    # 服务 RUNNING 但没有监听端口：还没起来，不算健康。
    _wire(tool, monkeypatch, wrapper=[10], primary=[11], workers=[], listeners=[])
    assert tool._generation_ok("suyuan-web", 8000) is False


def test_workers_that_exit_with_the_parent_are_not_killed_again(tool, monkeypatch):
    killed = []
    monkeypatch.setattr(tool, "_alive", lambda pid: False)  # 看门狗已让 worker 退出
    monkeypatch.setattr(tool, "_kill", lambda pid: killed.append(pid) or "signaled")
    monkeypatch.setattr(tool, "_wait", lambda predicate, timeout, step=0.5: True)
    monkeypatch.setattr(tool, "WATCHDOG_GRACE_SECONDS", 0)
    _wire(tool, monkeypatch, wrapper=[10], primary=[11], workers=[12, 13], listeners=[11])

    assert tool._stop_generation("suyuan-web", 8000) == 0
    # 只杀 supervisor；worker 由看门狗自行退出，不应再被强杀。
    assert killed == [11]


def test_surviving_workers_are_killed_after_the_grace_period(tool, monkeypatch):
    killed = []
    monkeypatch.setattr(tool, "_alive", lambda pid: True)
    monkeypatch.setattr(tool, "_kill", lambda pid: killed.append(pid) or "signaled")
    monkeypatch.setattr(tool, "_wait", lambda predicate, timeout, step=0.5: True)
    monkeypatch.setattr(tool, "WATCHDOG_GRACE_SECONDS", 0)
    _wire(tool, monkeypatch, wrapper=[10], primary=[11], workers=[12, 13], listeners=[11])

    assert tool._stop_generation("suyuan-web", 8000) == 0
    assert killed == [11, 12, 13]


def test_stop_without_live_python_touches_nothing(tool, monkeypatch):
    killed = []
    monkeypatch.setattr(tool, "_kill", lambda pid: killed.append(pid) or "signaled")
    _wire(tool, monkeypatch, wrapper=[10], primary=[], workers=[], listeners=[])

    assert tool._stop_generation("suyuan-web", 8000) == 0
    assert killed == []


def test_watchdog_config_is_read_from_the_service_xml(tool, monkeypatch, tmp_path):
    service_dir = tmp_path / "suyuan-web"
    service_dir.mkdir()
    xml = service_dir / "suyuan-web.xml"
    monkeypatch.setattr(tool, "_watchdog_xml_candidates", lambda service: [xml])

    xml.write_text("<service><env name=\"PYTHONPATH\" value=\"x\"/></service>", encoding="utf-8")
    assert tool.service_watchdog_configured("suyuan-web") is False

    xml.write_text('<service><env name="SUYUAN_PARENT_EXIT_WATCHDOG" value="1"/></service>', encoding="utf-8")
    assert tool.service_watchdog_configured("suyuan-web") is True

    xml.unlink()
    assert tool.service_watchdog_configured("suyuan-web") is None


def test_access_denied_on_the_wrapper_is_not_reported_as_a_kill_failure(tool, monkeypatch):
    monkeypatch.setattr(tool.k32, "OpenProcess", lambda access, inherit, pid: 0)
    monkeypatch.setattr(tool.ctypes, "get_last_error", lambda: 5)
    assert tool._kill(4242) == "open_failed(5, 拒绝访问)"
