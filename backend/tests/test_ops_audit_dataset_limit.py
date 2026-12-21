from __future__ import annotations

from contextlib import contextmanager

from app.services import ops_work_order_audit_engine as engine


class _Cursor:
    pass


class _Connection:
    def cursor(self) -> _Cursor:
        return _Cursor()

    def rollback(self) -> None:
        return None

    def __enter__(self) -> "_Connection":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None


@contextmanager
def _fake_connection():
    yield _Connection()


def test_fetch_dataset_allows_limit_3000(monkeypatch):
    queries: list[str] = []

    def fake_rows(cursor, sql, params=None):
        queries.append(sql)
        return []

    monkeypatch.setattr(engine, "connect", _fake_connection)
    monkeypatch.setattr(engine, "rows", fake_rows)

    dataset = engine.fetch_dataset(engine.WorkOrderDatasetFilter(limit=3000))

    assert dataset["query_info"]["limit"] == 3000
    assert "SELECT TOP 3000" in queries[0]


def test_fetch_dataset_caps_limit_above_3000(monkeypatch):
    queries: list[str] = []

    def fake_rows(cursor, sql, params=None):
        queries.append(sql)
        return []

    monkeypatch.setattr(engine, "connect", _fake_connection)
    monkeypatch.setattr(engine, "rows", fake_rows)

    dataset = engine.fetch_dataset(engine.WorkOrderDatasetFilter(limit=5000))

    assert dataset["query_info"]["limit"] == 3000
    assert "SELECT TOP 3000" in queries[0]


def test_weekly_preset_raises_effective_limit(monkeypatch, tmp_path):
    """周窗口覆盖一周工单量：有效上限提到 1000（硬上限 3000 不变，显式更大值不被压小）。"""
    from app.services.ops_audit import dataset_fetcher

    captured = {}

    def fake_fetch(filter_config):
        captured["limit"] = filter_config.limit
        return {"orders": [], "coverage": {"status": "complete"}, "query_info": {"limit": filter_config.limit}}

    monkeypatch.setattr(dataset_fetcher, "_fetch_dataset_with_source", fake_fetch)
    monkeypatch.setattr(dataset_fetcher, "_write_evidence_package", lambda *a, **k: None)

    result = dataset_fetcher.fetch_ops_audit_dataset(dataset_fetcher.DatasetFetchRequest(
        audit_window_preset="weekly_created", output_dir=tmp_path, persist_dataset=False))
    assert captured["limit"] == 1000
    assert result["coverage"]["order_limit_reached"] is False

    dataset_fetcher.fetch_ops_audit_dataset(dataset_fetcher.DatasetFetchRequest(
        audit_window_preset="weekly_created", limit=2000, output_dir=tmp_path, persist_dataset=False))
    assert captured["limit"] == 2000


def test_fetch_flags_when_results_reach_the_limit(monkeypatch, tmp_path):
    """结果条数触及上限时必须如实标记截断，覆盖状态不得继续报 complete 掩盖。"""
    from app.services.ops_audit import dataset_fetcher

    def fake_fetch(filter_config):
        return {
            "orders": [{"WORKINGORDERCODE": f"C{i}"} for i in range(filter_config.limit)],
            "coverage": {"status": "complete"},
            "query_info": {"limit": filter_config.limit},
        }

    monkeypatch.setattr(dataset_fetcher, "_fetch_dataset_with_source", fake_fetch)
    monkeypatch.setattr(dataset_fetcher, "_write_evidence_package", lambda *a, **k: None)

    result = dataset_fetcher.fetch_ops_audit_dataset(dataset_fetcher.DatasetFetchRequest(
        audit_window_preset="weekly_created", output_dir=tmp_path, persist_dataset=False))
    assert result["data_coverage"]["order_limit_reached"] is True
    assert "可能不完整" in result["data_coverage"]["order_limit_gap"]
    assert result["coverage"]["order_limit_reached"] is True
