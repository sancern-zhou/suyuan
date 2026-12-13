"""通用工作台视图工具与同轮回执机制（共享层）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.agent.runtime.view_receipts import (
    InMemoryViewReceiptStore,
    PendingViewRequest,
    ViewReceiptRegistry,
)
from app.tools.workbench.view_tool import WorkbenchViewTool, prepare_view_command


def _context(**metadata):
    return SimpleNamespace(
        session_id="session-1",
        iteration=2,
        runtime_metadata={
            "run_id": "run-1",
            "authenticated_user_id": "alice",
            "work_item": {
                "workbench_id": "wb",
                "subject_id": "WO-1",
                "review_id": "review-1",
                "view": {
                    "instance": "a" * 32,
                    "revision": 3,
                    "version": "review-1:2:awaiting_review",
                    "following": True,
                    "nodes": ["N1 | 1700000000000 | 开始", "N2 | 1700003600000 | 恢复"],
                },
            },
            **metadata,
        },
    )


@pytest.fixture
def registry(monkeypatch):
    store = InMemoryViewReceiptStore()
    registry = ViewReceiptRegistry(store=store)
    import app.tools.workbench.view_tool as view_tool

    monkeypatch.setattr(view_tool, "view_receipt_registry", registry)
    return registry


@pytest.mark.asyncio
async def test_tool_returns_command_and_registers_pending_receipt(registry):
    result = await WorkbenchViewTool().execute(
        context=_context(), nodes=["N1"], note="核对这段", window=None
    )

    assert result["success"] is True
    command = result["ui_command"]
    assert command["type"] == "workbench_view"
    assert command["subject"] == "WO-1"
    assert command["nodes"] == ["N1"]
    assert len(command["request"]) == 32
    pending = await registry.pending_for_run("run-1", max_iteration=2)
    assert [item.request_id for item in pending] == [command["request"]]
    assert pending[0].user_id == "alice"
    assert pending[0].subject_id == "WO-1"
    assert "等待页面回执" in result["summary"]


@pytest.mark.asyncio
async def test_tool_never_applies_before_receipt(registry):
    result = await prepare_view_command(_context(), nodes=["N1"], note="", window=None)
    assert result["data"]["receipt_expected"] is True
    assert "已应用" not in result["summary"]


@pytest.mark.asyncio
async def test_tool_rejects_stop_following_wrong_node_and_unknown_node(registry):
    stopped = _context()
    stopped.runtime_metadata["work_item"]["view"]["following"] = False
    assert (await WorkbenchViewTool().execute(context=stopped, nodes=["N1"]))["success"] is False

    result = await WorkbenchViewTool().execute(context=_context(), nodes=["N9"])
    assert result["success"] is False
    assert "work_item.view.nodes" in result["summary"]

    too_many = await WorkbenchViewTool().execute(
        context=_context(), nodes=["N1", "N2", "N1"]
    )
    assert too_many["success"] is False


@pytest.mark.asyncio
async def test_tool_requires_trusted_work_item_and_identity(registry):
    empty = SimpleNamespace(session_id="s", iteration=1, runtime_metadata={})
    result = await WorkbenchViewTool().execute(context=empty, nodes=["N1"])
    assert result["success"] is False

    no_identity = _context(authenticated_user_id="")
    result = await WorkbenchViewTool().execute(context=no_identity, nodes=["N1"])
    assert result["success"] is True
    assert result["data"]["receipt_expected"] is False
    assert "无法确认" in result["summary"]


@pytest.mark.asyncio
async def test_second_command_waits_for_previous_receipt(registry):
    first = await WorkbenchViewTool().execute(context=_context(), nodes=["N1"])
    second = await WorkbenchViewTool().execute(context=_context(), nodes=["N2"])
    assert first["success"] is True
    assert second["success"] is False
    assert "尚未收到页面回执" in second["summary"]


@pytest.mark.asyncio
async def test_registry_resolves_once_and_waits_for_receipt():
    registry = ViewReceiptRegistry()
    request = PendingViewRequest(
        request_id="a" * 32,
        session_id="s",
        run_id="r",
        user_id="u",
        workbench_id="wb",
        subject_id="WO-1",
        iteration=1,
    )
    assert await registry.register(request) is True

    async def resolve_soon():
        await asyncio.sleep(0.05)
        await registry.resolve(
            request.request_id, outcome="applied", receipt={"nodes": ["N1"]}
        )

    task = asyncio.create_task(resolve_soon())
    resolved, pending = await registry.wait_for_run("r", max_iteration=1, timeout_seconds=1)
    await task
    assert not pending
    assert [item.outcome for item in resolved] == ["applied"]
    assert (await registry.take_receipts("r", max_iteration=1)) == []


@pytest.mark.asyncio
async def test_registry_timeout_does_not_consume_pending_as_receipt():
    registry = ViewReceiptRegistry()
    await registry.register(
        PendingViewRequest(
            request_id="b" * 32,
            session_id="s",
            run_id="r",
            user_id="u",
            workbench_id="wb",
            subject_id="WO-1",
            iteration=1,
        )
    )
    resolved, pending = await registry.wait_for_run("r", max_iteration=1, timeout_seconds=0.05)
    assert resolved == []
    assert [item.request_id for item in pending] == ["b" * 32]


@pytest.mark.asyncio
async def test_receipts_are_bound_to_iteration_and_run():
    registry = ViewReceiptRegistry()
    await registry.register(
        PendingViewRequest(
            request_id="c" * 32,
            session_id="s",
            run_id="r",
            user_id="u",
            workbench_id="wb",
            subject_id="WO-1",
            iteration=5,
        )
    )
    assert await registry.take_receipts("r", max_iteration=4) == []
    await registry.unregister_run("r")
    assert await registry.pending_for_run("r", max_iteration=10) == []


@pytest.mark.asyncio
async def test_receipt_endpoint_rejects_another_owner_before_consuming(monkeypatch):
    from app.agent.runtime.view_receipts import (
        InMemoryViewReceiptStore,
        ViewReceiptRegistry,
        view_receipt_registry,
    )
    from app.api import agent as routes
    from app.auth.models import CurrentUser

    registry = ViewReceiptRegistry(store=InMemoryViewReceiptStore())
    import app.agent.runtime.view_receipts as receipts_module

    monkeypatch.setattr(receipts_module, "view_receipt_registry", registry)
    await registry.register(
        PendingViewRequest(
            request_id="e" * 32,
            session_id="session-1",
            run_id="run-1",
            user_id="alice",
            workbench_id="wb",
            subject_id="WO-1",
        )
    )

    catalog = SimpleNamespace(require_write=lambda *args: asyncio.sleep(0))
    alice = CurrentUser(id="alice", username="alice", display_name="Alice")
    bob = CurrentUser(id="bob", username="bob", display_name="Bob")
    request = routes.WorkbenchViewReceiptRequest(
        request_id="e" * 32, status="applied", nodes=["N1"], note_shown=True
    )

    with pytest.raises(routes.HTTPException) as denied:
        await routes.submit_workbench_view_receipt("session-1", request, bob, catalog)
    assert denied.value.status_code == 403
    # 越权尝试不能消耗请求。
    assert (await registry.get("e" * 32)).status == "pending"

    result = await routes.submit_workbench_view_receipt("session-1", request, alice, catalog)
    assert result["success"] is True
    assert result["business_object"] == "WO-1"
    assert (await registry.get("e" * 32)).status == "resolved"

    with pytest.raises(routes.HTTPException) as again:
        await routes.submit_workbench_view_receipt("session-1", request, alice, catalog)
    assert again.value.status_code == 409


def test_receipt_request_rejects_client_identity_and_bad_window():
    from app.api import agent as routes
    from pydantic import ValidationError

    for payload in (
        {"request_id": "e" * 32, "status": "applied", "user_id": "mallory"},
        {"request_id": "no", "status": "applied"},
        {"request_id": "e" * 32, "status": "ok"},
        {"request_id": "e" * 32, "status": "applied", "window": [1]},
    ):
        with pytest.raises(ValidationError):
            routes.WorkbenchViewReceiptRequest(**payload)
