import json

from app.services.ops_audit.models import Issue
from app.services.ops_audit.rules import attachment_ocr_rules
from app.services.ops_audit.rules.attachment_ocr_rules import build_flow_visual_tasks, run_flow_visual_task


def _order():
    return {"WORKINGORDERCODE": "CH2605251779692955875"}


def test_pm_membrane_visual_tasks_include_quarterly_pm_run_status_photos():
    forms = [
        (
            "RF_Q_PM25RUNSTATUSCHECK",
            {
                "WORKINGORDERCODE": "CH2605251779692955875",
                "PM25CHECKTEMP1VALUE": "0.806",
                "PM25CHECKTEMP2VALUE": "0.804",
                "PM25CHECKTEMP3VALUE": "0.2",
            },
        )
    ]
    attachments = [
        {
            "REFID": "CH2605251779692955875",
            "TYPECODE": "RF_Q_Pm25RunStatusCheck",
            "FILENAME": "pm2.5膜片原始值.jpg",
            "FILEPATH": "/WebFiles/NewFiles/2026/5/25/Check/RF_Q_Pm25RunStatusCheck/original.jpg",
        },
        {
            "REFID": "CH2605251779692955875",
            "TYPECODE": "RF_Q_Pm25RunStatusCheck",
            "FILENAME": "pm2.5膜片检查.jpg",
            "FILEPATH": "/WebFiles/NewFiles/2026/5/25/Check/RF_Q_Pm25RunStatusCheck/check.jpg",
        },
        {
            "REFID": "CH2605251779692955875",
            "TYPECODE": "RF_HY_StationDeviceMaintain",
            "FILENAME": "pm2.5加热正常.jpg",
            "FILEPATH": "/WebFiles/NewFiles/2026/5/25/Check/RF_HY_StationDeviceMaintain/heater.jpg",
        },
    ]

    tasks = build_flow_visual_tasks(_order(), forms, [], attachments)

    filenames = {task["item"]["filename"] for task in tasks}
    assert "pm2.5膜片原始值.jpg" in filenames
    assert "pm2.5膜片检查.jpg" in filenames
    assert "pm2.5加热正常.jpg" not in filenames


def test_pm_membrane_ocr_matching_either_slot_is_consistent(monkeypatch):
    # 槽位语义已改为"任一读数与任一槽位一致即视为记录一致"：照片读数 0.810 与
    # 表单检查值 0.804 不同，但另一读数 0.806 与原始槽一致，不再整条报不一致。
    # 模型经常分不清 K 系数与 ABS 读数该进哪个槽位（实测 8 次比对错 2 次），
    # 按槽位严格比对会系统性误报；两个槽位都对不上才报（见下一条用例）。
    monkeypatch.setattr(
        attachment_ocr_rules,
        "_enabled_flow_visual_rule_ids",
        lambda: {"ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH"},
    )

    def fake_extract(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_pm_membrane_photo": True,
                "original_value": 0.806,
                "check_value": 0.810,
                "confidence": 0.94,
                "reason": "膜片检查照片读取到检查值0.810",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract)
    issues: list[Issue] = []

    run_flow_visual_task(
        {
            "order": _order(),
            "forms": [
                (
                    "RF_Q_PM25RUNSTATUSCHECK",
                    {
                        "WORKINGORDERCODE": "CH2605251779692955875",
                        "PM25CHECKTEMP1VALUE": "0.806",
                        "PM25CHECKTEMP2VALUE": "0.804",
                        "PM25CHECKTEMP3VALUE": "0.2",
                    },
                )
            ],
            "item": {
                "filename": "pm2.5膜片检查.jpg",
                "source_path": "http://example.test/pm25-check.jpg",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert issues == []


def test_pm_membrane_ocr_flags_reading_that_matches_neither_slot(monkeypatch):
    monkeypatch.setattr(
        attachment_ocr_rules,
        "_enabled_flow_visual_rule_ids",
        lambda: {"ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH"},
    )

    def fake_extract(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_pm_membrane_photo": True,
                "original_value": 0.701,
                "check_value": 0.902,
                "confidence": 0.94,
                "reason": "膜片读数与表单完全对不上",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract)
    issues: list[Issue] = []

    run_flow_visual_task(
        {
            "order": _order(),
            "forms": [
                (
                    "RF_Q_PM25RUNSTATUSCHECK",
                    {
                        "WORKINGORDERCODE": "CH2605251779692955875",
                        "PM25CHECKTEMP1VALUE": "0.806",
                        "PM25CHECKTEMP2VALUE": "0.804",
                        "PM25CHECKTEMP3VALUE": "0.2",
                    },
                )
            ],
            "item": {
                "filename": "pm2.5膜片检查.jpg",
                "source_path": "http://example.test/pm25-check.jpg",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH"]
    evidence = json.loads(issues[0].evidence)
    fields = {comparison["field"] for comparison in evidence["comparisons"]}
    assert fields == {"PM25CHECKTEMP1VALUE", "PM25CHECKTEMP2VALUE"}


def test_pm_membrane_ocr_does_not_duplicate_formula_rules(monkeypatch):
    def fake_extract(source, *, provider, task, prompt):
        return {
            "status": "success",
            "data": {
                "is_pm_membrane_photo": True,
                "original_value": 0.806,
                "check_value": 0.830,
                "confidence": 0.94,
                "reason": "膜片读数照片",
            },
        }

    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", fake_extract)
    issues: list[Issue] = []

    run_flow_visual_task(
        {
            "order": _order(),
            "forms": [
                (
                    "RF_Q_PM25RUNSTATUSCHECK",
                    {
                        "WORKINGORDERCODE": "CH2605251779692955875",
                        "PM25CHECKTEMP1VALUE": "0.806",
                        "PM25CHECKTEMP2VALUE": "0.830",
                        "PM25CHECKTEMP3VALUE": "0.2",
                    },
                )
            ],
            "item": {
                "filename": "pm2.5膜片检查.jpg",
                "source_path": "http://example.test/pm25-check.jpg",
                "types": ["photo"],
            },
        },
        issues,
    )

    assert not issues
