"""会话恢复与画板路由的结构契约（按源码标记断言）。

2026-12 结构调整后：
- 画板接口从 session_routes 迁到 app/boards/routes.py（/api/boards/**）；
- 会话恢复不再输出 has_lazy_drawio_board 之类惰性标记，改为在服务端剥离
  惰性产物（_strip_lazy_artifacts），并按权威 board 行回填画板身份
  （_attach_drawio_board_summary）；
- 画板版本错误按结构化的 404/409 返回（BoardVersionConflict /
  BoardNotFound / BoardVersionNotFound），不再是 503 文本码。
"""

from pathlib import Path


_SESSION_API = Path(__file__).resolve().parent
_ROUTES_FILE = _SESSION_API / "session_routes.py"
_BOARDS_FILE = _SESSION_API.parent / "boards" / "routes.py"

SESSION_ROUTES = _ROUTES_FILE.read_text(encoding="utf-8")
BOARD_ROUTES = _BOARDS_FILE.read_text(encoding="utf-8")
SESSION_MANAGER_DB = (
    Path(__file__).resolve().parents[1] / "agent/session/session_manager_db.py"
).read_text(encoding="utf-8")
SESSION_REPOSITORY = (
    Path(__file__).resolve().parents[1] / "db/session_repository.py"
).read_text(encoding="utf-8")


def test_session_routes_expose_case_mark_endpoints():
    assert '@router.post("/{session_id}/case")' in SESSION_ROUTES
    assert '@router.delete("/{session_id}/case")' in SESSION_ROUTES


def test_case_marking_uses_session_metadata():
    assert '"is_case"' in SESSION_ROUTES
    assert '"case_marked_at"' in SESSION_ROUTES
    assert "save_session_metadata" in SESSION_ROUTES


def test_session_list_preserves_metadata_for_case_filtering():
    assert '"metadata": self._session_summary_metadata(s.session_metadata)' in SESSION_REPOSITORY
    assert 'metadata=summary["metadata"]' in SESSION_MANAGER_DB


def test_session_list_uses_bounded_default_limit():
    assert "SESSION_LIST_DEFAULT_LIMIT = 200" in SESSION_ROUTES
    assert "SESSION_LIST_MAX_LIMIT = 200" in SESSION_ROUTES
    assert "effective_limit = min(limit or SESSION_LIST_DEFAULT_LIMIT, SESSION_LIST_MAX_LIMIT)" in SESSION_ROUTES


def test_session_repository_list_uses_lightweight_columns():
    list_method = SESSION_REPOSITORY.split("async def list_sessions", 1)[1].split(
        "async def save_conversation_history", 1
    )[0]
    assert "select(SessionDB)" not in list_method
    assert "SessionDB.office_documents" not in list_method
    assert "result.all()" in list_method
    assert "result.scalars().all()" not in list_method


def test_session_stats_use_database_aggregate():
    assert "async def get_session_stats_summary" in SESSION_REPOSITORY
    assert "get_session_stats_summary" in SESSION_MANAGER_DB
    stats_method = SESSION_MANAGER_DB.split("async def get_session_stats", 1)[1].split(
        "async def export_session", 1
    )[0]
    assert "list_sessions(limit=10000)" not in stats_method


def test_restore_strips_lazy_artifacts_and_hydrates_board_identity():
    restore_method = SESSION_ROUTES.split('@router.post("/{session_id}/restore")', 1)[1].split(
        '@router.delete("/{session_id}")', 1
    )[0]
    # 惰性产物在服务端剥离，不依赖前端读取标记
    assert "_strip_lazy_artifacts(" in restore_method
    # 画板身份按权威 board 行回填（board_id/current_version_id/has_draft）
    assert "_attach_drawio_board_summary(" in restore_method
    hydrate = SESSION_ROUTES.split("async def _attach_drawio_board_summary", 1)[1].split(
        "def _strip_lazy_artifacts", 1
    )[0]
    assert '"artifact_kind": "drawio_board"' in hydrate
    assert '"current_version_id": board.current_version_id' in hydrate
    assert '"has_draft"' in hydrate


def test_board_versions_route_reports_structured_errors():
    # 画板接口已迁至独立 boards 路由
    assert '@router.put("/{board_id}/draft"' in BOARD_ROUTES
    assert '@router.get("/{board_id}/versions"' in BOARD_ROUTES
    assert "def _raise_version_error" in BOARD_ROUTES
    raise_error = BOARD_ROUTES.split("def _raise_version_error", 1)[1].split("async def", 1)[0]
    assert "status_code=409" in raise_error
    assert "BoardVersionConflict" in raise_error
    assert "status_code=404" in raise_error
    assert "BoardNotFound" in raise_error
