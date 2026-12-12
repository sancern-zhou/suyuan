"""共享工具与项目扩展的注册顺序、配置边界和错误处理。"""

from types import SimpleNamespace

import pytest

from app import tools
from app.project_config import load_project_context
from app.project_config import extensions


def test_extension_requires_a_local_package(monkeypatch):
    assert extensions.load_extension("default", "missing") is None
    with pytest.raises(ValueError):
        extensions.load_extension("default", "../outside")

    def broken_import(name):
        raise ImportError("broken dependency")

    monkeypatch.setattr(extensions, "import_module", broken_import)
    with pytest.raises(ImportError, match="broken dependency"):
        extensions.load_extension("default", "fetchers")


def test_extension_is_selected_by_registry_context(monkeypatch):
    from app.tools.query.execute_sql_query.tool import ExecuteSQLQueryTool

    seen = []
    project_sql = ExecuteSQLQueryTool(project_id="default")

    def queries(registry, active):
        registry.register(project_sql, priority=47)

    monkeypatch.setattr("app.integrations.xcai_station_sql.xcai_connection_string", lambda: "configured")
    context = load_project_context("default")

    def register(registry, active):
        assert active is context
        seen.append(tuple(registry.list_tools()))

    def load(project, package):
        assert (project, package) == ("default", "tools")
        return SimpleNamespace(REGISTRARS={"queries": queries, "audit": register, "reports": register})

    monkeypatch.setattr(tools, "load_extension", load)
    registry = tools.create_global_tool_registry(context)
    assert len(seen) == 2
    assert registry.get_tool("execute_sql_query") is project_sql
    assert "execute_postgres_sql_query" in seen[0]
    assert "ops_audit_retrospective_stats" not in seen[0]
    assert "ops_audit_retrospective_stats" in seen[1]
    assert "knowledge_graph_query" in seen[1]
    assert "knowledge_document_reader" in registry.list_tools()
