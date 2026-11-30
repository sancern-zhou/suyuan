from types import SimpleNamespace

import pytest

from app.lifecycle import startup


def _stub_common(monkeypatch, calls, *, ready_after=None):
    """Stub every startup dependency; record call order in ``calls``."""

    async def record(name, *args, **kwargs):
        calls.append(name)
        return True if name == ready_after else None

    monkeypatch.setattr(startup, "start_nacos", lambda app: record("start_nacos"))
    monkeypatch.setattr(
        startup,
        "initialize_tools_and_agents",
        lambda: record("initialize_tools_and_agents"),
    )
    monkeypatch.setattr(
        startup,
        "init_database",
        lambda: record("init_database"),
    )
    monkeypatch.setattr(
        startup,
        "init_database_and_fetchers",
        lambda: record("init_database_and_fetchers"),
    )
    monkeypatch.setattr(
        startup,
        "start_scheduled_task_service",
        lambda: record("start_scheduled_task_service"),
    )
    monkeypatch.setattr(
        startup,
        "start_social_worker_api_service",
        lambda app: record("start_social_worker_api_service"),
    )
    monkeypatch.setattr(
        startup,
        "start_knowledge_base_services",
        lambda: record("start_knowledge_base_services"),
    )
    monkeypatch.setattr(
        startup,
        "ensure_subagent_manager_only",
        lambda: record("ensure_subagent_manager_only"),
    )
    import app.api.knowledge_graph_routes as knowledge_graph_routes
    import app.scheduled_tasks as scheduled_tasks

    monkeypatch.setattr(
        knowledge_graph_routes,
        "start_graph_build_recovery",
        lambda: calls.append("start_graph_build_recovery"),
    )
    monkeypatch.setattr(
        scheduled_tasks,
        "init_service",
        lambda **kwargs: calls.append("init_service"),
    )


@pytest.mark.asyncio
async def test_web_role_does_not_start_background_services(monkeypatch):
    calls = []

    monkeypatch.setattr(startup.settings, "app_role", "web", raising=False)
    _stub_common(monkeypatch, calls, ready_after="init_database")

    await startup.run_startup(SimpleNamespace(state=SimpleNamespace()))

    assert calls == [
        "start_nacos",
        "initialize_tools_and_agents",
        "ensure_subagent_manager_only",
        "init_database",
        "start_graph_build_recovery",
        "init_service",
    ]


@pytest.mark.asyncio
async def test_all_role_keeps_legacy_single_process_startup(monkeypatch):
    calls = []

    monkeypatch.setattr(startup.settings, "app_role", "all", raising=False)
    _stub_common(monkeypatch, calls, ready_after="init_database_and_fetchers")

    await startup.run_startup(SimpleNamespace(state=SimpleNamespace()))

    assert calls == [
        "start_nacos",
        "initialize_tools_and_agents",
        "init_database_and_fetchers",
        "start_scheduled_task_service",
        "start_knowledge_base_services",
        "start_graph_build_recovery",
    ]


@pytest.mark.asyncio
async def test_worker_role_starts_internal_social_worker_api(monkeypatch):
    calls = []

    monkeypatch.setattr(startup.settings, "app_role", "worker", raising=False)
    _stub_common(monkeypatch, calls, ready_after="init_database_and_fetchers")

    await startup.run_startup(SimpleNamespace(state=SimpleNamespace()))

    assert calls == [
        "start_nacos",
        "initialize_tools_and_agents",
        "init_database_and_fetchers",
        "start_scheduled_task_service",
        "start_social_worker_api_service",
        "start_knowledge_base_services",
        "start_graph_build_recovery",
    ]
