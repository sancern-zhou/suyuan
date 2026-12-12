import json

from app.services import ops_work_order_audit


def test_deterministic_audit_config_supports_visual_only_mode(monkeypatch, tmp_path):
    dataset_path = tmp_path / "dataset.json"
    dataset_path.write_text(json.dumps({"orders": []}), encoding="utf-8")
    captured = {}

    def fake_run_rule_engine(dataset, **kwargs):
        captured["dataset"] = dataset
        captured.update(kwargs)
        return {}

    monkeypatch.setattr(
        ops_work_order_audit,
        "modular_run_rule_engine",
        fake_run_rule_engine,
    )

    result = ops_work_order_audit.run_ops_work_order_deterministic_audit(
        ops_work_order_audit.OpsWorkOrderAuditConfig(
            input_dataset_path=dataset_path,
            output_dir=tmp_path,
            enable_visual=True,
            enable_non_visual=False,
            persist_outputs=False,
        )
    )

    assert captured["enable_visual"] is True
    assert captured["enable_non_visual"] is False
    assert result["coverage"]["has_orders"] is False
    assert "audit_window" not in result
    assert "report_input" not in result["paths"]


def test_fetched_dataset_preserves_window_coverage_and_report_path(monkeypatch, tmp_path):
    dataset = tmp_path / "orders.json"
    dataset.write_text('{"orders": []}', encoding="utf-8")
    fetched = {
        "dataset_path": str(dataset),
        "coverage": {"station_count": 10},
        "audit_window": {"week": 12},
    }
    monkeypatch.setattr(ops_work_order_audit, "fetch_ops_audit_dataset", lambda config: fetched)
    monkeypatch.setattr(
        ops_work_order_audit, "modular_run_rule_engine",
        lambda data, **kwargs: {"report_input_path": "report.json"},
    )

    result = ops_work_order_audit.run_ops_work_order_deterministic_audit(
        ops_work_order_audit.OpsWorkOrderAuditConfig(output_dir=tmp_path)
    )

    assert result["coverage"] == fetched["coverage"]
    assert result["audit_window"] == fetched["audit_window"]
    assert result["paths"]["report_input"] == "report.json"
    assert result["paths"]["dataset"] == str(dataset)
