from app.services.ops_audit.rules import attachment_ocr_rules


def _task(brand):
    return {
        "task_type": "flow_visual",
        "order": {"WORKINGORDERCODE": "WO-GAS"},
        "forms": [("RF_M_GASEOUSFLOWCHECK", {
            "DEVICEBRAND": brand,
            "DISPLAYVALUECO": "0.63",
            "MEASUREDVALUECO": "0.63",
        })],
        "item": {
            "filename": "CO流量照片.jpg",
            "source_path": "/WebFiles/co.jpg",
            "typecode": "RF_M_GASEOUSFLOWCHECK",
            "types": ["photo"],
        },
    }


def test_monthly_gas_flow_api_brand_compares_raw_values(monkeypatch):
    calls = []

    def fake_ocr(*args, **kwargs):
        calls.append(True)
        return {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": 0.63},
                "measured_values": {"CO": 0.63},
                "display_units": {"CO": "L/min"},
                "measured_units": {"CO": "L/min"},
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_ocr)
    issues = []

    attachment_ocr_rules.run_flow_visual_task(_task("API"), issues)

    assert calls
    assert issues == []


def test_monthly_gas_flow_te_brand_does_not_convert_values(monkeypatch):
    monkeypatch.setattr(
        attachment_ocr_rules,
        "extract_attachment_json",
        lambda *args, **kwargs: {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": 0.63},
                "measured_values": {"CO": 0.63},
                "display_units": {"CO": "L/min"},
                "measured_units": {"CO": "L/min"},
            },
        },
    )
    issues = []
    task = _task("TE")
    task["forms"][0][1]["MEASUREDVALUECO"] = "630"

    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert {issue.rule_id for issue in issues} == {
        "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
    }


def test_monthly_gas_flow_other_brand_skips_visual_identification(monkeypatch):
    calls = []
    monkeypatch.setattr(
        attachment_ocr_rules,
        "extract_attachment_json",
        lambda *args, **kwargs: calls.append(True),
    )
    issues = []

    attachment_ocr_rules.run_flow_visual_task(_task("FPI"), issues)

    assert calls == []
    assert issues == []


def test_monthly_gas_flow_task_builder_skips_other_brand():
    forms = [("RF_M_GASEOUSFLOWCHECK", {"DEVICEBRAND": "FPI"})]
    attachments = [{
        "TYPECODE": "RF_M_GASEOUSFLOWCHECK",
        "FILENAME": "CO流量照片.jpg",
        "FILEPATH": "/WebFiles/co.jpg",
    }]

    assert attachment_ocr_rules.build_flow_visual_tasks({}, forms, attachments, []) == []


def test_monthly_brand_gate_reads_per_gas_device_model(monkeypatch):
    """表单没有品牌字段：型号按污染物记在 DEVICEMODEL<gas>（实测 316 份表单全部如此）。

    只允许热电/API 系：CO 是先河（XHS2000）不比，O3 是热电 49i 照常比对。
    """

    monkeypatch.setattr(
        attachment_ocr_rules,
        "extract_attachment_json",
        lambda *args, **kwargs: {
            "status": "success",
            "data": {
                "is_gas_flow_panel_photo": True,
                "display_values": {"CO": 0.50, "O3": 1.12},
                "measured_values": {},
                "display_units": {},
                "measured_units": {},
            },
        },
    )
    compared = []
    real_compare = attachment_ocr_rules._compare_visual_value

    def recording_compare(label, *args, **kwargs):
        compared.append(label)
        return real_compare(label, *args, **kwargs)

    monkeypatch.setattr(attachment_ocr_rules, "_compare_visual_value", recording_compare)
    form = {
        "DEVICEMODELCO": "XHS2000",
        "DEVICEMODELO3": "49i",
        "DISPLAYVALUECO": "0.50",
        "MEASUREDVALUECO": "0.50",
        "DISPLAYVALUEO3": "1.12",
        "MEASUREDVALUEO3": "1.12",
    }
    task = {
        "task_type": "flow_visual",
        "order": {"WORKINGORDERCODE": "WO-GAS"},
        "forms": [("RF_M_GASEOUSFLOWCHECK", form)],
        "item": {
            "filename": "流量照片.jpg",
            "source_path": "/WebFiles/flow.jpg",
            "typecode": "RF_M_GASEOUSFLOWCHECK",
            "types": ["photo"],
        },
    }
    issues = []
    attachment_ocr_rules.run_flow_visual_task(task, issues)

    assert "CO" not in compared  # 先河 CO 被品牌门跳过
    assert "O3" in compared      # 热电 O3 照常比对
    assert issues == []          # O3 读数与表单一致


def test_monthly_brand_gate_covers_measured_model_spellings():
    in_scope = attachment_ocr_rules._model_in_visual_flow_scope
    for value in ("43i", "TE-43i", "TE-43I", "热电43i", "48i", "THERMO", "热电", "TE", "API",
                  "T100", "T300", "API-T200", "美国 API T200"):
        assert in_scope(value), value
    for value in ("XHS2000", "LGH-210", "AQMS-500", "AF22e", "CO12e", "O342e", "AR1012", "", None):
        assert not in_scope(value), value
