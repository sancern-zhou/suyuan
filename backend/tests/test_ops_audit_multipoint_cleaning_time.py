import json

import pytest

from app.services.ops_audit.rules import attachment_ocr_rules
from app.services.ops_audit.rules.rf_time_rules import check_rf_time_ranges
from app.services.ops_work_order_audit_engine import audit_dataset


MULTIPOINT_RULE = "RF_MULTIPOINT_DURATION_TOO_SHORT"
CLEANING_RULE = "ATTACHMENT_TW_CLEANING_PHOTO_TIME_OUTSIDE_MAINTENANCE"


@pytest.mark.parametrize(
    ("end_time", "expected_issue"),
    [
        ("2026-09-20 10:06:59", True),
        ("2026-09-20 10:07:00", False),
        ("2026-09-20 10:08:00", False),
        (None, False),
    ],
)
def test_multipoint_each_point_requires_at_least_seven_minutes(end_time, expected_issue):
    issues = []
    form = {"LINGDIANSDTDATE": "2026-09-20 10:00:00", "LINGDIANEDTDATE": end_time}

    check_rf_time_ranges({"WORKINGORDERCODE": "WO-1"}, [("RF_Q_GASEOUSMULTIPOINT_CO", form)], issues)

    matched = [issue for issue in issues if issue.rule_id == MULTIPOINT_RULE]
    assert bool(matched) is expected_issue
    if matched:
        assert json.loads(matched[0].evidence)["point"] == "零点"


def test_multipoint_checks_each_concentration_without_other_tables():
    issues = []
    form = {
        "MCLSDTDATE40": "2026-09-20 10:00:00",
        "MCLEDTDATE40": "2026-09-20 10:06:00",
        "MCLSDTDATE80": "2026-09-20 10:07:00",
        "MCLEDTDATE80": "2026-09-20 10:14:00",
    }

    check_rf_time_ranges({}, [("RF_Q_GASEOUSMULTIPOINT_O3", form), ("RF_HY_O3VALUEPASS", form)], issues)

    matched = [issue for issue in issues if issue.rule_id == MULTIPOINT_RULE]
    assert len(matched) == 1
    assert json.loads(matched[0].evidence)["point"] == "40%"


def _form(code="WO-CLEAN", pollutant="PM10", checkdate="2026-09-20 10:52:00", **extra):
    """清洗表单行：检查日期每行都填、带时刻，PM10 与 PM2.5 各一行（历史 642 行全部如此）。"""

    return {"WORKINGORDERCODE": code, "PollutantType": pollutant, "CHECKDATE": checkdate, **extra}


def _photo(filename, *, typecode="RF_TW_CleanCuttingHeadPM10", path=None):
    return {"TYPECODE": typecode, "FILENAME": filename, "FILEPATH": path or f"/WebFiles/{filename}"}


def _cleaning_task():
    order = {"WORKINGORDERCODE": "WO-CLEAN", "DDWORKINGORDERTYPE": "Check", "MAINTENANCETYPE": "TwoWeek"}
    forms = [
        ("RF_TW_CleanCuttingHead", _form()),
        ("RF_TW_CleanCuttingHead", _form(pollutant="PM2.5", checkdate="2026-09-21 09:30:00")),
    ]
    # 两张照片文件名相同、来源不同（线上文件名是各自唯一的编号），不能被附件去重合并。
    photos = [
        _photo("切割头清洗后.jpg", path="/WebFiles/pm10.jpg"),
        _photo("切割头清洗后.jpg", typecode="RF_TW_CleanCuttingHeadPM25", path="/WebFiles/pm25.jpg"),
    ]
    return order, forms, photos


def _cleaning_issues(monkeypatch, task, data):
    monkeypatch.setattr(
        attachment_ocr_rules,
        "extract_attachment_json",
        lambda *args, **kwargs: {"status": "success", "data": data},
    )
    issues = []
    attachment_ocr_rules.run_flow_visual_task(task, issues)
    return [issue for issue in issues if issue.rule_id == CLEANING_RULE]


def test_cleaning_photo_tasks_take_the_check_date_of_the_matching_form_row():
    order, forms, photos = _cleaning_task()

    tasks = attachment_ocr_rules.build_two_week_cleaning_photo_tasks(order, forms, [], photos)

    assert [(task["pollutant"], task["check_dates"], task["form_check_datetimes"]) for task in tasks] == [
        ("PM10", ["2026-09-20"], ["2026-09-20 10:52:00"]),
        ("PM2.5", ["2026-09-21"], ["2026-09-21 09:30:00"]),
    ]


def test_cleaning_photo_tasks_need_form_check_date_order_type_and_photo():
    order, forms, photos = _cleaning_task()

    assert not attachment_ocr_rules.build_two_week_cleaning_photo_tasks(
        {**order, "MAINTENANCETYPE": "Month"}, forms, [], photos
    )
    without_check_date = [("RF_TW_CleanCuttingHead", {"WORKINGORDERCODE": "WO-CLEAN"})]
    assert not attachment_ocr_rules.build_two_week_cleaning_photo_tasks(order, without_check_date, [], photos)
    assert not attachment_ocr_rules.build_two_week_cleaning_photo_tasks(order, forms, [], [])


def test_cleaning_photo_with_unrecognized_pollutant_uses_every_check_date():
    order, forms, _photos = _cleaning_task()

    tasks = attachment_ocr_rules.build_two_week_cleaning_photo_tasks(
        order, forms, [], [_photo("清洗.jpg", typecode="RF_TW_CleanCuttingHead")]
    )

    assert tasks[0]["pollutant"] is None
    assert tasks[0]["check_dates"] == ["2026-09-20", "2026-09-21"]


def test_cleaning_photo_pollutant_without_form_row_falls_back_to_every_check_date():
    order, _forms, _photos = _cleaning_task()

    tasks = attachment_ocr_rules.build_two_week_cleaning_photo_tasks(
        order, [("RF_TW_CleanCuttingHead", _form())], [], [_photo("清洗.jpg", typecode="RF_TW_CleanCuttingHeadPM25")]
    )

    assert tasks[0]["pollutant"] is None
    assert tasks[0]["check_dates"] == ["2026-09-20"]


def test_cleaning_form_rows_joined_twice_yield_one_check_date():
    order, _forms, _photos = _cleaning_task()
    row = _form(RFTWCLEANCUTTINGHEADID=7)
    forms = [("RF_TW_CleanCuttingHead", dict(row)), ("RF_TW_CleanCuttingHead", dict(row))]

    tasks = attachment_ocr_rules.build_two_week_cleaning_photo_tasks(order, forms, [], [_photo("清洗.jpg")])

    assert tasks[0]["check_dates"] == ["2026-09-20"]
    assert tasks[0]["form_check_datetimes"] == ["2026-09-20 10:52:00"]


@pytest.mark.parametrize(
    ("captured_at", "confidence", "expected_issue"),
    [
        # 只比日期、不设时刻容差：同一天不论早晚都通过。
        ("2026-09-20 00:01:00", 0.95, False),
        ("2026-09-20 06:30:00", 0.95, False),
        ("2026-09-20 23:59:00", 0.95, False),
        # 不是检查当天：前一天、后一天。
        ("2026-09-19 18:00:00", 0.95, True),
        ("2026-09-21 09:00:00", 0.95, True),
        ("2026-09-19 18:00:00", 0.80, False),
        (None, 0.95, False),
    ],
)
def test_cleaning_photo_capture_date_must_match_form_check_date(monkeypatch, captured_at, confidence, expected_issue):
    """PM10 照片只认 PM10 那一行的检查日期：2026-09-21 是 PM2.5 的检查日，对 PM10 照片仍是越界。"""

    order, forms, photos = _cleaning_task()
    task = attachment_ocr_rules.build_two_week_cleaning_photo_tasks(order, forms, [], photos)[0]

    issues = _cleaning_issues(monkeypatch, task, {"watermark_datetime": captured_at, "watermark_confidence": confidence})

    assert bool(issues) is expected_issue


def test_cleaning_photo_other_day_is_reported_against_the_form_check_date(monkeypatch):
    order, forms, photos = _cleaning_task()
    task = attachment_ocr_rules.build_two_week_cleaning_photo_tasks(order, forms, [], photos)[0]

    issues = _cleaning_issues(
        monkeypatch, task, {"watermark_datetime": "2026-09-18 12:58:00", "watermark_confidence": 0.95}
    )

    assert len(issues) == 1
    assert issues[0].message == "两周清洗照片打卡日期 2026-09-18 与表单填写的检查日期 2026-09-20 不在同一天"
    evidence = json.loads(issues[0].evidence)
    assert evidence["captured_at"] == "2026-09-18 12:58:00"
    assert evidence["pollutant"] == "PM10"
    assert evidence["check_dates"] == ["2026-09-20"]
    assert evidence["form_check_datetimes"] == ["2026-09-20 10:52:00"]
    assert evidence["date_only_watermark"] is False
    assert "needs_manual_review" not in evidence


def test_cleaning_photo_date_only_watermark_is_judged_by_date(monkeypatch):
    order, forms, photos = _cleaning_task()
    task = attachment_ocr_rules.build_two_week_cleaning_photo_tasks(order, forms, [], photos)[0]

    assert _cleaning_issues(monkeypatch, task, {"watermark_date": "2026-09-20", "watermark_confidence": 0.95}) == []

    issues = _cleaning_issues(monkeypatch, task, {"watermark_date": "2026-09-25", "watermark_confidence": 0.95})

    assert len(issues) == 1
    assert json.loads(issues[0].evidence)["date_only_watermark"] is True
    assert "打卡日期 2026-09-25" in issues[0].message


def test_cleaning_photo_check_ignores_the_process_window(monkeypatch):
    """流程时段从建单时间起算，不代表现场作业时间：同日早于时段的照片不再判越界。

    2026-12-25 核对：历史 146 单的检查步骤起点全部等于建单时间，新口径曾把 7 条命中放大到 182 条。
    """

    order, forms, photos = _cleaning_task()
    dataset = {
        "orders": [order],
        "details": [{
            "WORKINGORDERCODE": "WO-CLEAN", "PROCESSSTEP": "CheckOrder",
            "PROCESSSTARTDATETIME": "2026-09-20 10:00:00", "PROCESSENDDATETIME": "2026-09-20 11:00:00",
        }],
        "rf_forms": {"RF_TW_CleanCuttingHead": [form for _table, form in forms]},
        "attachments": [],
        "wo_commonfile": [
            {"REFID": "WO-CLEAN", "FILENAME": photo["FILENAME"], "FILEPATH": photo["FILEPATH"],
             "TYPECODE": photo["TYPECODE"], "file_url": photo["FILEPATH"]}
            for photo in photos
        ],
        "devices": [],
    }
    # 规则层已替换识别调用；引擎的链路预检针对真实模型，这里同样替换为通过。
    monkeypatch.setattr(
        "app.services.ops_work_order_audit_engine.preflight_vision_target", lambda **kwargs: {"status": "ok"}
    )

    def run(pm10_captured_at):
        # 只让 PM10 照片的打卡时间变化；PM2.5 照片固定在自己的检查日，不干扰判断。
        watermark = {"/WebFiles/pm10.jpg": pm10_captured_at, "/WebFiles/pm25.jpg": "2026-09-21 08:00:00"}

        def recognized(source, *args, **kwargs):
            return {"status": "success",
                    "data": {"watermark_datetime": watermark[str(source)], "watermark_confidence": 0.95}}

        monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", recognized)
        audit = audit_dataset(dataset, enable_visual=True)
        return [issue for issue in audit["records"][0]["issues"] if issue["rule_id"] == CLEANING_RULE]

    assert run("2026-09-20 07:30:00") == []
    assert run("2026-09-19 16:20:00") != []
    assert run("2026-09-21 08:00:00") != []  # 2026-09-21 是 PM2.5 的检查日，对 PM10 照片仍是越界


def test_cleaning_photo_date_issue_reaches_audit_results(monkeypatch):
    order, forms, photos = _cleaning_task()
    monkeypatch.setattr(
        attachment_ocr_rules,
        "extract_attachment_json",
        lambda *args, **kwargs: {
            "status": "success",
            "data": {"watermark_datetime": "2026-09-19 16:20:00", "watermark_confidence": 0.95},
        },
    )
    monkeypatch.setattr(
        "app.services.ops_work_order_audit_engine.preflight_vision_target",
        lambda **kwargs: {"status": "ok"},
    )
    dataset = {
        "orders": [order],
        "details": [],
        "rf_forms": {"RF_TW_CleanCuttingHead": [form for _table, form in forms]},
        "attachments": [],
        "wo_commonfile": [{"REFID": "WO-CLEAN", **photo} for photo in photos],
        "devices": [],
    }

    audit = audit_dataset(dataset, enable_visual=True)

    assert CLEANING_RULE in {issue["rule_id"] for issue in audit["records"][0]["candidate_issues"]}


def test_multipoint_short_duration_reaches_deterministic_audit_results():
    order = {"WORKINGORDERCODE": "WO-1", "DDWORKINGORDERTYPE": "Check", "MAINTENANCETYPE": "Quarter"}
    dataset = {
        "orders": [order],
        "details": [],
        "rf_forms": {"RF_Q_GASEOUSMULTIPOINT_SO2": [{
            "WORKINGORDERCODE": "WO-1",
            "MCLSDTDATE20": "2026-09-20 10:00:00",
            "MCLEDTDATE20": "2026-09-20 10:06:00",
        }]},
        "attachments": [],
        "wo_commonfile": [],
        "devices": [],
    }

    audit = audit_dataset(dataset, enable_visual=False)

    assert MULTIPOINT_RULE in {issue["rule_id"] for issue in audit["records"][0]["deterministic_issues"]}
