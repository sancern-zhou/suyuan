"""ops_audit_fetch_dataset 工具必须把同步源库取数调度到线程。

源库取数为同步 pyodbc，单次可达数十秒（带站点过滤实测 65.8s）；若在
async def 内直接调用会冻结 web/worker 事件循环（2026-12-07 常规站周审核
观测 event_loop_lag 25.4s / 27.2s），违反 AGENTS.md 后台任务与事件循环
隔离规范。与 ops_audit_run_rules 工具的 to_thread 写法保持一致。
"""

import asyncio
import threading

from app.tools.analysis.ops_work_order_audit import tool as audit_tool


def test_fetch_tool_runs_sync_fetch_off_loop_thread(monkeypatch):
    captured = {}

    def fake_fetch(config):
        captured["thread"] = threading.current_thread()
        captured["limit"] = config.limit
        return {"summary": {}, "query_info": {}, "audit_window": None}

    monkeypatch.setattr(audit_tool, "fetch_ops_audit_dataset", fake_fetch)

    async def _invoke():
        captured["loop_thread"] = threading.current_thread()
        return await audit_tool.OpsAuditFetchDatasetTool().execute(
            limit=1, order_types=["SupCheck"])

    result = asyncio.run(_invoke())

    assert result.get("success") is True
    assert captured["limit"] == 1
    assert captured["thread"] is not captured["loop_thread"]
    assert captured["thread"] is not threading.main_thread()
