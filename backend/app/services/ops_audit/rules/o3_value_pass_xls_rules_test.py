import json
from io import BytesIO

from openpyxl import Workbook

from app.services.ops_audit.rules import o3_value_pass_xls_rules


def _xlsx(path, *, slope="0.999", intercept="-0.079", change="-0.07"):
    wb = Workbook()
    ws = wb.active
    ws["D25"] = "斜率"
    ws["F25"] = slope
    ws["D26"] = "截距(ppb)"
    ws["F26"] = intercept
    ws["F28"] = change
    wb.save(path)


def _xlsx_with_formula(path, *, slope="0.999", intercept="-0.079", change="-0.07", formula="y=1.001x-0.079"):
    wb = Workbook()
    ws = wb.active
    ws["D25"] = "斜率"
    ws["F25"] = slope
    ws["D26"] = "截距(ppb)"
    ws["F26"] = intercept
    ws["F28"] = change
    ws["D30"] = "最佳拟合线性的传递公式"
    ws["F30"] = formula
    wb.save(path)


def _xlsx_bytes(*, slope="0.999", intercept="-0.079", change="-0.07"):
    buffer = BytesIO()
    wb = Workbook()
    ws = wb.active
    ws["D25"] = "斜率"
    ws["F25"] = slope
    ws["D26"] = "截距(ppb)"
    ws["F26"] = intercept
    ws["F28"] = change
    wb.save(buffer)
    return buffer.getvalue()


def _form(**overrides):
    form = {
        "WORKINGORDERCODE": "WO-001",
        "DEVICEDELIVERMODEL": "0.999",
        "DELIVERFC": "-0.079",
        "DENSITY1VALUE": "-0.07",
    }
    form.update(overrides)
    return form


def _attachment(path):
    return {
        "REFID": "WO-001",
        "TYPECODE": "RF_HY_O3ValuePass",
        "FILENAME": path.name,
        "FILEPATH": str(path),
    }


def test_o3_value_pass_xls_matching_values_adds_no_issue(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    _xlsx(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert issues == []


def test_o3_value_pass_prefers_matching_template_over_report_xls(tmp_path):
    report_path = tmp_path / "GDEEMC-2025-42 臭氧标准传递报告.xlsx"
    report_wb = Workbook()
    report_ws = report_wb.active
    report_ws["D34"] = "相关系数"
    report_ws["F34"] = "Coefficient (Ri)"
    report_wb.save(report_path)

    template_path = tmp_path / "综合观测点臭氧标准传递20260724.xlsx"
    _xlsx(template_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [
            {**_attachment(report_path), "FILENAME": "GDEEMC-2025-42 臭氧标准传递报告.xls"},
            {**_attachment(template_path), "FILENAME": "综合观测点臭氧标准传递20260724.xls"},
        ],
        issues,
    )

    assert issues == []


def test_o3_value_pass_xls_accepts_any_xls_attachment_by_format(tmp_path):
    xls_path = tmp_path / "daily-record.xlsx"
    _xlsx(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [
            {
                "REFID": "WO-001",
                "TYPECODE": "UNRELATED_ATTACHMENT",
                "FILENAME": "daily-record.xlsx",
                "FILEPATH": str(xls_path),
            }
        ],
        [],
        issues,
    )

    assert issues == []


def test_o3_value_pass_xls_missing_attachment_adds_manual_review_issue():
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [
            {
                "REFID": "WO-001",
                "TYPECODE": "RF_HY_O3ValuePass",
                "FILENAME": "传递点100.jpg",
                "FILEPATH": "/WebFiles/NewFiles/o3/point100.jpg",
            },
            {
                "REFID": "WO-001",
                "TYPECODE": "RF_HY_O3ValuePass",
                "FILENAME": "臭氧标准传递报告.pdf",
                "FILEPATH": "/WebFiles/NewFiles/o3/report.pdf",
            },
        ],
        issues,
    )

    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_O3_VALUE_PASS_XLS_MISSING_REVIEW"]
    evidence = json.loads(issues[0].evidence)
    assert evidence["needs_manual_review"] is True


def test_o3_value_pass_xls_unavailable_local_path_is_not_reported():
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [
            {
                "REFID": "WO-001",
                "TYPECODE": "RF_HY_O3ValuePass",
                "FILENAME": "臭氧标准传递.xls",
                "FILEPATH": "/WebFiles/NewFiles/o3/missing.xls",
            }
        ],
        issues,
    )

    assert issues == []


def test_o3_value_pass_xls_missing_dependency_routes_to_diagnostic(monkeypatch, tmp_path):
    monkeypatch.setattr(
        o3_value_pass_xls_rules,
        "_read_cells",
        lambda item: {"status": "error", "error": "No module named 'xlrd'"},
    )
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(tmp_path / "臭氧标准传递.xls")],
        issues,
    )

    assert len(issues) == 1
    assert issues[0].rule_id == "ATTACHMENT_XLS_READ_FAILED_DIAGNOSTIC"
    assert "No module named" in issues[0].message
    from app.services.ops_audit.config import review_stage_for_rule

    assert review_stage_for_rule(issues[0].rule_id) == "technical_diagnostic"


def test_o3_value_pass_xls_encrypted_workbook_routes_to_manual_review(tmp_path):
    # 2026-11-18 南澳后宅：.xlsx 实为设置了打开密码的加密工作簿（OLE2 +
    # EncryptedPackage），openpyxl 报 "File is not a zip file"。附件本身有效，
    # 不能据此判定表单数值与附件不一致。
    xls_path = tmp_path / "GDC-1000A臭氧认证（南澳后宅2026-11-18）.xlsx"
    xls_path.write_bytes(
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        + b"\x00" * 512
        + "EncryptedPackage".encode("utf-16-le")
        + b"\x00" * 64
    )
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert [issue.rule_id for issue in issues] == [
        "ATTACHMENT_O3_VALUE_PASS_XLS_ENCRYPTED_REVIEW"
    ]
    assert "加密" in issues[0].message
    assert "不一致" not in issues[0].message
    evidence = json.loads(issues[0].evidence)
    assert evidence["needs_manual_review"] is True
    assert evidence["review_reason"] == "encrypted_workbook"
    from app.services.ops_audit.config import review_stage_for_rule

    assert review_stage_for_rule(issues[0].rule_id) == "manual_evidence_review"


def test_o3_value_pass_xlsx_content_with_xls_suffix_is_read(tmp_path):
    # 源库也存在 .xls 后缀实为 OOXML 的附件，按文件头选解析器而不是按扩展名。
    xls_path = tmp_path / "臭氧标准传递.xls"
    _xlsx(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert issues == []


def test_o3_value_pass_xls_parse_error_still_reported_as_issue(monkeypatch, tmp_path):
    monkeypatch.setattr(
        o3_value_pass_xls_rules,
        "_read_cells",
        lambda item: {"status": "error", "error": "文件格式损坏，无法解析"},
    )
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(tmp_path / "臭氧标准传递.xls")],
        issues,
    )

    assert len(issues) == 1
    assert issues[0].rule_id == "ATTACHMENT_O3_VALUE_PASS_XLS_VALUE_MISMATCH"
    assert "读取失败" in issues[0].message


def test_o3_value_pass_xls_mismatch_adds_issue(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    _xlsx(xls_path, slope="1.001")
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert len(issues) == 1
    assert issues[0].rule_id == "ATTACHMENT_O3_VALUE_PASS_XLS_VALUE_MISMATCH"
    assert "斜率" in issues[0].message
    assert "DEVICEDELIVERMODEL" in issues[0].message
    assert "表单值0.999" in issues[0].message
    assert "XLS F25值1.001" in issues[0].message
    evidence = json.loads(issues[0].evidence)
    assert evidence["comparisons"][0]["field"] == "DEVICEDELIVERMODEL"
    assert evidence["comparisons"][0]["cell"] == "F25"
    assert evidence["comparisons"][0]["status"] == "mismatch"


def test_o3_value_pass_xls_emits_each_field_mismatch_separately(tmp_path):
    xls_path = tmp_path / "o3-transfer-multiple-mismatches.xlsx"
    _xlsx(xls_path, slope="1.001", intercept="0.25")
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert len(issues) == 2
    assert {json.loads(issue.evidence)["comparison"]["field"] for issue in issues} == {
        "DEVICEDELIVERMODEL",
        "DELIVERFC",
    }
    assert all(len(json.loads(issue.evidence)["comparisons"]) == 1 for issue in issues)
    assert all("；" not in issue.message for issue in issues)


def test_o3_value_pass_xls_formula_text_mismatch_adds_issue(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    _xlsx_with_formula(xls_path, formula="y=1.001x-0.079")
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert len(issues) == 1
    assert "传递公式" in issues[0].message
    evidence = json.loads(issues[0].evidence)
    comparison = evidence["comparisons"][0]
    assert comparison["field"] == "TRANSFER_FORMULA"
    assert comparison["status"] == "mismatch"


def test_o3_value_pass_xls_formula_text_match_adds_no_issue(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    _xlsx_with_formula(xls_path, formula="y=0.999x-0.079")
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert issues == []


def test_o3_value_pass_certificate_pdf_alone_routes_to_missing_xls_review(tmp_path):
    # 证书/报告类 PDF 不再与表单传递结果斜率、截距比对（2026-12-21 气象局等
    # 4 站误报：总站证书光度计"内置斜率 0.975"被当作表单传递斜率的比对值，
    # 且同一行"斜率/截距"使截距错取斜率的数值）。PDF-only 工单走缺 XLS 复核。
    pdf_path = tmp_path / "0031-无锡中科光电技术有限公司-569(盖章).pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [
            {
                "REFID": "WO-001",
                "TYPECODE": "RF_HY_O3ValuePass",
                "FILENAME": pdf_path.name,
                "FILEPATH": str(pdf_path),
            }
        ],
        issues,
    )

    assert [issue.rule_id for issue in issues] == [
        "ATTACHMENT_O3_VALUE_PASS_XLS_MISSING_REVIEW"
    ]
    evidence = json.loads(issues[0].evidence)
    assert evidence["needs_manual_review"] is True


def test_o3_value_pass_certificate_pdf_is_not_compared_against_xls_values(tmp_path):
    # 工单同时携带自身计算 XLS 与上级标准证书 PDF 时，只按 XLS 比对；
    # 证书内容与传递结果是不同的量，不得再产出 PDF 来源的"不一致"。
    xls_path = tmp_path / "146i臭氧认证 （气象局2026-12-11）.xlsx"
    _xlsx(xls_path)
    pdf_path = tmp_path / "0031-无锡中科光电技术有限公司-569(盖章).pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n")
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(xls_path), {**_attachment(pdf_path), "FILENAME": pdf_path.name}],
        issues,
    )

    assert issues == []


def test_o3_value_pass_xls_missing_form_field_adds_issue(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    _xlsx(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form(DENSITY1VALUE=""))],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert len(issues) == 1
    evidence = json.loads(issues[0].evidence)
    assert evidence["comparisons"][0]["field"] == "DENSITY1VALUE"
    assert evidence["comparisons"][0]["cell"] == "F28"
    assert evidence["comparisons"][0]["status"] == "missing_form_value"


def test_o3_value_pass_xls_skips_explicit_not_applicable_change_values(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    _xlsx(xls_path, change="0.07462153783055481")

    for value in ("N.A.", "N/A"):
        issues = []
        o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
            {"WORKINGORDERCODE": "WO-001"},
            [("RF_HY_O3VALUEPASS", _form(DENSITY1VALUE=value))],
            [],
            [_attachment(xls_path)],
            issues,
        )
        assert issues == []


def test_o3_value_pass_xls_does_not_treat_formula_as_change_value(tmp_path):
    xls_path = tmp_path / "o3-transfer-formula.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["D24"], ws["F24"] = "斜率", "0.999"
    ws["D25"], ws["F25"] = "截距(ppb)", "-0.079"
    ws["D28"], ws["F28"] = "最佳拟合线性的传递公式", "Y=0.999X-0.079"
    wb.save(xls_path)

    issues = []
    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form(DENSITY1VALUE="-0.07"))],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert len(issues) == 1
    comparison = json.loads(issues[0].evidence)["comparison"]
    assert comparison["field"] == "DENSITY1VALUE"
    assert comparison["status"] == "missing_xls_value"
    assert comparison["xls_value"] is None


def test_o3_value_pass_xls_uses_file_url_when_filepath_is_unavailable(monkeypatch):
    class Response:
        content = _xlsx_bytes()

        def raise_for_status(self):
            return None

    requested_urls = []

    def fake_get(url, timeout):
        requested_urls.append((url, timeout))
        return Response()

    monkeypatch.setattr(o3_value_pass_xls_rules, "guarded_get", fake_get)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [
            {
                "REFID": "WO-001",
                "TYPECODE": "RF_HY_O3ValuePass",
                "FILENAME": "o3-transfer.xlsx",
                "FILEPATH": "/WebFiles/NewFiles/o3-transfer.xlsx",
                "file_url": "http://files.example.test/WebFiles/NewFiles/o3-transfer.xlsx",
            }
        ],
        issues,
    )

    assert issues == []
    assert requested_urls == [("http://files.example.test/WebFiles/NewFiles/o3-transfer.xlsx", 30)]


def test_o3_value_pass_xls_accepts_values_in_actual_template_cells(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["D25"] = "斜率"
    ws["F25"] = "0.999"
    ws["D26"] = "截距(ppb)"
    ws["F26"] = "-0.079"
    ws["F28"] = "-0.07"
    wb.save(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert issues == []


def test_o3_value_pass_xls_uses_d_column_labels_for_value_cells(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["D24"] = "斜率"
    ws["F24"] = "1.002"
    ws["D25"] = "截距（ppb）"
    ws["F25"] = "0.110"
    ws["F26"] = "not-the-change"
    ws["F28"] = "-0.5"
    wb.save(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [
            (
                "RF_HY_O3VALUEPASS",
                _form(
                    DEVICEDELIVERMODEL="1.002",
                    DELIVERFC="0.110",
                    DENSITY1VALUE="-0.5",
                ),
            )
        ],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert issues == []


def test_o3_value_pass_field_position_ignores_actual_template_metadata_fields():
    issues = []
    form = _form(
        DELIVER1VALUE="389",
        WORKDENSITY1VALUE="42.6",
        DELIVERFROM1VALUE="8.5",
        DELIVERTO1VALUE="291",
        DELIVER2VALUE="8.5",
        WORKDENSITY2VALUE="195",
        DELIVERFROM2VALUE="25.5",
        DELIVERTO2VALUE="8.5",
        DELIVER3VALUE="17.4",
        WORKDENSITY3VALUE="8.5",
        DELIVERFROM3VALUE="48.5",
        DELIVERTO3VALUE="13.1",
        DELIVER4VALUE="2026-6-22",
        WORKDENSITY4VALUE="2026-9-21",
        DELIVERFROM4VALUE="TE-146i",
        DELIVER5VALUE="2026-6-17",
        WORKDENSITY5VALUE="??????",
        DELIVER6VALUE="49ips",
        WORKDENSITY6VALUE="2026-3-4to6",
    )

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-ACTUAL-TEMPLATE"},
        [("RF_HY_O3VALUEPASS", form)],
        [],
        [],
        issues,
    )

    assert [issue for issue in issues if issue.rule_id == "RF_O3_VALUE_PASS_FIELD_POSITION_SUSPECT"] == []
    assert [issue.rule_id for issue in issues] == ["ATTACHMENT_O3_VALUE_PASS_XLS_MISSING_REVIEW"]


def test_o3_value_pass_xls_accepts_change_value_within_three_rows_after_intercept(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["D25"] = "斜率"
    ws["F25"] = "0.999"
    ws["D26"] = "截距(ppb)"
    ws["F26"] = "-0.079"
    ws["F27"] = "not-the-change"
    ws["F28"] = "-0.5"
    wb.save(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form(DENSITY1VALUE="-0.5"))],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert issues == []


def test_o3_value_pass_xls_accepts_slope_value_in_adjacent_column(tmp_path):
    # 2026-12-21 佛冈沿江：模板斜率数值在 G 列（D26"斜率"标签、F26 空、
    # G26=1.00123），固定取 F 列曾误报"斜率 XLS F26 为空"。F..H 扫描后应命中。
    xls_path = tmp_path / "o3-transfer.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["D26"] = "斜率"
    ws["G26"] = 1.00122689434928
    ws["D27"] = "截距（ppb）"
    ws["F27"] = 0.0479341708157474
    ws["A30"] = "相对于前一次传递的改变，%；日期："
    ws["D30"] = "2026/9/8"
    ws["F30"] = 1.2764531166526
    wb.save(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [
            (
                "RF_HY_O3VALUEPASS",
                _form(
                    DEVICEDELIVERMODEL="1.001",
                    DELIVERFC="0.048",
                    DENSITY1VALUE="1.28%",
                ),
            )
        ],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert issues == []


def test_o3_value_pass_change_rate_cites_labeled_row_not_offset_window(tmp_path):
    # 2026-12-21 南雄雄州："与真实臭氧浓度之间的偏差%"（F27）与"相对于前一次
    # 传递的改变%"（F28）相邻，固定偏移窗口曾把 F27 的 -1.0168 当改变率引用；
    # 锚定标签行后应引用 F28 的 15。
    xls_path = tmp_path / "o3-transfer.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["D25"] = "斜率"
    ws["F25"] = 0.9898320168665425
    ws["D26"] = "截距（ppb）"
    ws["F26"] = 0.235594012067736
    ws["A27"] = "与真实臭氧浓度之间的偏差，%"
    ws["F27"] = -1.0167983133457459
    ws["A28"] = "相对于前一次传递的改变，%；日期："
    ws["D28"] = "2026.9.10"
    ws["F28"] = 15
    wb.save(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [
            (
                "RF_HY_O3VALUEPASS",
                _form(
                    DEVICEDELIVERMODEL="0.990",
                    DELIVERFC="0.236",
                    DENSITY1VALUE="/",
                ),
            )
        ],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert [issue.rule_id for issue in issues] == [
        "ATTACHMENT_O3_VALUE_PASS_XLS_VALUE_MISMATCH"
    ]
    assert "DENSITY1VALUE为空" in issues[0].message
    assert "XLS F28值15" in issues[0].message
    comparison = json.loads(issues[0].evidence)["comparison"]
    assert comparison["field"] == "DENSITY1VALUE"
    assert comparison["cell"] == "F28"
    assert comparison["status"] == "missing_form_value"
    assert comparison["xls_number"] == 15


def test_o3_value_pass_xls_missing_value_routes_to_manual_review(tmp_path):
    # 附件对应单元格确无值时无法比对，属证据不足：转人工复核而非判数值不一致
    #（与加密工作簿、公式无法解析的处理一致）。
    xls_path = tmp_path / "o3-transfer.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["D25"] = "斜率"
    ws["D26"] = "截距(ppb)"
    ws["F26"] = "-0.079"
    ws["F28"] = "-0.07"
    wb.save(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert [issue.rule_id for issue in issues] == [
        "ATTACHMENT_O3_VALUE_PASS_XLS_VALUE_MISSING_REVIEW"
    ]
    issue = issues[0]
    assert issue.severity == "中"
    # "附件证据复核"经规则分类学归一化后展示为"附件质量问题"
    assert issue.category == "附件质量问题"
    assert "需人工比对" in issue.message
    assert issue.field == "attachment.RF_HY_O3VALUEPASS.DEVICEDELIVERMODEL"
    evidence = json.loads(issue.evidence)
    assert evidence["needs_manual_review"] is True
    assert evidence["review_reason"] == "xls_value_missing"
    assert evidence["comparison"]["status"] == "missing_xls_value"
    from app.services.ops_audit.config import review_stage_for_rule

    assert review_stage_for_rule(issue.rule_id) == "manual_evidence_review"


def test_missing_xls_value_review_rule_is_cataloged_manual_review_not_hard_error():
    from app.services.ops_audit.config import (
        load_rule_catalog,
        load_scoring_config,
        review_stage_for_rule,
    )

    catalog = {item["rule_id"]: item for item in load_rule_catalog()}
    scoring = load_scoring_config()

    assert catalog[o3_value_pass_xls_rules.XLS_VALUE_MISSING_REVIEW_RULE_ID]["display_status"] == "active"
    assert (
        review_stage_for_rule(o3_value_pass_xls_rules.XLS_VALUE_MISSING_REVIEW_RULE_ID)
        == "manual_evidence_review"
    )
    assert o3_value_pass_xls_rules.XLS_VALUE_MISSING_REVIEW_RULE_ID not in scoring["hard_error_rules"]
    assert o3_value_pass_xls_rules.XLS_VALUE_MISSING_REVIEW_RULE_ID not in scoring["critical_hard_error_rules"]


def test_o3_value_pass_xls_does_not_use_fixed_cells_without_d_column_labels(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["F25"] = "0.999"
    ws["F26"] = "-0.079"
    ws["F28"] = "-0.07"
    wb.save(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [("RF_HY_O3VALUEPASS", _form())],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert len(issues) == 3
    statuses = {
        json.loads(issue.evidence)["comparison"]["field"]:
        json.loads(issue.evidence)["comparison"]["status"]
        for issue in issues
    }
    assert statuses == {
        "DEVICEDELIVERMODEL": "missing_xls_value",
        "DELIVERFC": "missing_xls_value",
        "DENSITY1VALUE": "missing_xls_value",
    }


def test_o3_value_pass_xls_matches_using_form_precision_and_percent_scale(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["D24"] = "斜率"
    ws["F24"] = 0.9994584484828917
    ws["D25"] = "截距(ppb)"
    ws["F25"] = -0.11881566910229442
    ws["F27"] = -0.010978043912175658
    wb.save(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [
            (
                "RF_HY_O3VALUEPASS",
                _form(
                    DEVICEDELIVERMODEL="0.999",
                    DELIVERFC="-0.119",
                    DENSITY1VALUE="-1.10",
                ),
            )
        ],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert issues == []


def test_xlsx_scan_uses_one_bounded_sequential_iteration():
    rows = [[None] * 8 for _ in range(30)]
    rows[24][3], rows[24][5] = "斜率", "0.999"
    rows[25][3], rows[25][5] = "截距(ppb)", "-0.079"
    rows[27][5] = "-0.07"

    class Worksheet:
        max_row = 421

        def __init__(self):
            self.calls = []

        def iter_rows(self, **kwargs):
            self.calls.append(kwargs)
            return iter(tuple(row) for row in rows)

        def __getitem__(self, key):
            raise AssertionError(f"unexpected random cell access: {key}")

        def cell(self, **kwargs):
            raise AssertionError(f"unexpected random cell access: {kwargs}")

    worksheet = Worksheet()
    cells = o3_value_pass_xls_rules._worksheet_dynamic_cells(worksheet)

    assert worksheet.calls == [
        {
            "min_row": 1,
            "max_row": o3_value_pass_xls_rules.XLSX_SCAN_MAX_ROWS,
            "min_col": 1,
            "max_col": o3_value_pass_xls_rules.XLSX_SCAN_MAX_COLUMNS,
            "values_only": True,
        }
    ]
    assert cells["DEVICEDELIVERMODEL"] == [{"cell": "F25", "value": "0.999"}]
    assert cells["DELIVERFC"] == [{"cell": "F26", "value": "-0.079"}]
    assert {item["value"] for item in cells["DENSITY1VALUE"]} == {None, "-0.07"}


def test_same_attachment_is_parsed_once_across_forms_and_orders(monkeypatch, tmp_path):
    xls_path = tmp_path / "shared-o3-transfer.xlsx"
    _xlsx(xls_path)
    read_count = 0
    original_read_cells = o3_value_pass_xls_rules._read_cells

    def counted_read_cells(item):
        nonlocal read_count
        read_count += 1
        return original_read_cells(item)

    monkeypatch.setattr(o3_value_pass_xls_rules, "_read_cells", counted_read_cells)
    shared_cache = {}
    for code in ("WO-001", "WO-002"):
        issues = []
        form = _form(WORKINGORDERCODE=code)
        attachment = {**_attachment(xls_path), "REFID": code}
        o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
            {"WORKINGORDERCODE": code},
            [("RF_HY_O3VALUEPASS", form), ("RF_HY_O3VALUEPASS", dict(form))],
            [],
            [attachment],
            issues,
            attachment_read_cache=shared_cache,
        )
        assert issues == []

    assert read_count == 1


def test_o3_value_pass_missing_transfer_flow_value_is_reported():
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "CH2606151781505099937"},
        [
            (
                "RF_HY_O3VALUEPASS",
                _form(
                    DELIVER1VALUE="398",
                    DELIVER2VALUE="",
                    DELIVERFROM2VALUE="28.8%",
                    WORKDENSITY2VALUE="199",
                ),
            )
        ],
        [],
        [],
        issues,
    )

    matched = [issue for issue in issues if issue.rule_id == "RF_O3_VALUE_PASS_FLOW_VALUE_MISSING"]
    assert len(matched) == 1
    assert "第2组传递流量未填写" in matched[0].message
    evidence = json.loads(matched[0].evidence)
    assert evidence["violations"][0]["field"] == "DELIVER2VALUE"


def test_o3_value_pass_date_in_metadata_fields_is_not_reported_as_position_suspect():
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "CH2606151781505099937"},
        [
            (
                "RF_HY_O3VALUEPASS",
                _form(
                    DELIVER4VALUE="2026-06-15",
                    WORKDENSITY4VALUE="2026-09-15",
                    DELIVERFROM4VALUE="TE-146i",
                    DELIVERTO4VALUE="?????",
                ),
            )
        ],
        [],
        [],
        issues,
    )

    matched = [issue for issue in issues if issue.rule_id == "RF_O3_VALUE_PASS_FIELD_POSITION_SUSPECT"]
    assert matched == []


def test_parse_linear_formula_tolerates_real_world_format_variants():
    parse = o3_value_pass_xls_rules._parse_linear_formula

    assert parse("Y=（1.00684)X+（0.04）") == (1.00684, 0.04)
    assert parse("显示值Y=（1.00684）X+0.04(ppb)") == (1.00684, 0.04)
    assert parse("y=（1.00684）X+(0.04)") == (1.00684, 0.04)
    assert parse("显示值（49IPS)=1.00684 ×真实浓度pp+0.04") == (1.00684, 0.04)
    assert parse("y = 1.00338 (x) + 0.20") == (1.00338, 0.20)
    assert parse("Y=0.99979*X+0.21(ppb)") == (0.99979, 0.21)
    assert parse("Y=1.00261X(ppb)+0.05ppb") == (1.00261, 0.05)
    assert parse("y=1.00170x-0.390") == (1.0017, -0.39)
    # 省站传递报告模板省略变量（2026-12-21 环保大楼/佛冈沿江：表单与附件数值一致却报无法解析）
    assert parse("Y=1.00684×+0.04(ppb)") == (1.00684, 0.04)
    assert parse("Y=1.00684×+0.04") == (1.00684, 0.04)
    assert parse("Y=0.999×-0.079") == (0.999, -0.079)
    assert parse("Y=1.001×+0.048(PPB)") == (1.001, 0.048)

    assert parse("") is None
    assert parse(None) is None
    assert parse("/") is None
    assert parse("公式见证书") is None
    assert parse("待补充") is None
    # 乘号后是数字时仍是乘积，不当作线性公式
    assert parse("1.5*3+0.2") is None
    assert parse("Y=1.00684+0.04") is None
    assert parse("1.00684") is None


def _upper_standard_workbook(path, *, formula="显示值Y=（1.00684）X+0.04(ppb)"):
    wb = Workbook()
    ws = wb.active
    ws["D25"], ws["F25"] = "斜率", "0.999"
    ws["D26"], ws["F26"] = "截距(ppb)", "-0.079"
    ws["F28"] = "-0.07"
    ws["A16"] = "上级臭氧传递标准："
    ws["A17"], ws["D17"], ws["G17"] = "型号：", "传递日期：", "2026/3/11to16"
    ws["A18"], ws["D18"], ws["G18"] = "设备号：", "传递公式：", formula
    ws["A19"], ws["D19"], ws["G19"] = "序列号：", "传递有效期限：", "2027/3/16"
    wb.save(path)


def test_upper_standard_formula_format_variants_match(tmp_path):
    xls_path = tmp_path / "o3-transfer.xlsx"
    _upper_standard_workbook(xls_path)
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [
            (
                "RF_HY_O3VALUEPASS",
                _form(
                    WORKDENSITY6VALUE="2026/3/11~16",
                    DELIVERTO6VALUE="y=（1.00684）X+(0.04)",
                    BVALUE="2027/3/16",
                ),
            )
        ],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert issues == []


def test_upper_standard_formula_with_omitted_variable_matches(tmp_path):
    """省略变量的 "Y=1.00684×+0.04(ppb)" 表单与附件一致，不再报"公式无法解析"。

    2026-12-21 环保大楼、佛冈沿江：表单填 Y=1.00684×+0.04，附件 G18/G20 填
    Y=1.00684×+0.04(ppb)，数值完全相同，仅因乘号后省略变量而解析失败。
    """
    xls_path = tmp_path / "o3-transfer-omitted-variable.xlsx"
    _upper_standard_workbook(xls_path, formula="Y=1.00684×+0.04(ppb)")
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [
            (
                "RF_HY_O3VALUEPASS",
                _form(
                    WORKDENSITY6VALUE="2026/3/11to16",
                    DELIVERTO6VALUE="Y=1.00684×+0.04",
                    BVALUE="2027/3/16",
                ),
            )
        ],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert issues == []


def test_upper_standard_formula_with_omitted_variable_still_reports_real_mismatch(tmp_path):
    """省略变量写法解析后仍能识别真实数值差异，不会因修复解析而放过不一致。"""
    xls_path = tmp_path / "o3-transfer-omitted-variable-diff.xlsx"
    _upper_standard_workbook(xls_path, formula="Y=1.00601×+0.21(ppb)")
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [
            (
                "RF_HY_O3VALUEPASS",
                _form(
                    WORKDENSITY6VALUE="2026/3/11to16",
                    DELIVERTO6VALUE="Y=1.00684×+0.04",
                    BVALUE="2027/3/16",
                ),
            )
        ],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert [issue.rule_id for issue in issues] == [
        "ATTACHMENT_O3_VALUE_PASS_XLS_VALUE_MISMATCH"
    ]
    comparison = json.loads(issues[0].evidence)["comparison"]
    assert comparison["field"] == "DELIVERTO6VALUE"
    assert comparison["status"] == "mismatch"


def test_unparseable_formula_routes_to_manual_review_rule(tmp_path):
    xls_path = tmp_path / "o3-transfer-unparseable.xlsx"
    _upper_standard_workbook(xls_path, formula="公式见证书附录")
    issues = []

    o3_value_pass_xls_rules.check_o3_value_pass_xls_values(
        {"WORKINGORDERCODE": "WO-001"},
        [
            (
                "RF_HY_O3VALUEPASS",
                _form(
                    WORKDENSITY6VALUE="2026/3/11~16",
                    DELIVERTO6VALUE="Y=1.00684X+0.04(ppb)",
                    BVALUE="2027/3/16",
                ),
            )
        ],
        [],
        [_attachment(xls_path)],
        issues,
    )

    assert [issue.rule_id for issue in issues] == [
        "ATTACHMENT_O3_UPPER_FORMULA_UNPARSEABLE_REVIEW"
    ]
    issue = issues[0]
    assert issue.severity == "中"
    assert issue.category == "附件质量问题"
    assert "无法解析" in issue.message
    assert issue.field == "attachment.RF_HY_O3VALUEPASS.DELIVERTO6VALUE"
    evidence = json.loads(issue.evidence)
    assert evidence["needs_manual_review"] is True
    assert evidence["review_reason"] == "formula_unparseable"
    assert evidence["comparison"]["field"] == "DELIVERTO6VALUE"


def test_unparseable_formula_review_rule_is_cataloged_manual_review_not_hard_error():
    from app.services.ops_audit.config import (
        load_rule_catalog,
        load_scoring_config,
        review_stage_for_rule,
    )

    catalog = {item["rule_id"]: item for item in load_rule_catalog()}
    scoring = load_scoring_config()

    assert catalog[o3_value_pass_xls_rules.UNPARSEABLE_FORMULA_REVIEW_RULE_ID]["display_status"] == "active"
    assert (
        review_stage_for_rule(o3_value_pass_xls_rules.UNPARSEABLE_FORMULA_REVIEW_RULE_ID)
        == "manual_evidence_review"
    )
    assert o3_value_pass_xls_rules.UNPARSEABLE_FORMULA_REVIEW_RULE_ID not in scoring["hard_error_rules"]
    assert o3_value_pass_xls_rules.UNPARSEABLE_FORMULA_REVIEW_RULE_ID not in scoring["critical_hard_error_rules"]


def test_date_values_match_single_date_within_xls_range():
    """表单单日期落在附件认证区间内应判一致（2026-11 新湖街道 12-16 vs 12/11to16 误报修复）。"""
    from app.services.ops_audit.rules.o3_value_pass_xls_rules import (
        _date_values_match,
        _normalize_date_value,
    )

    form_date = _normalize_date_value("2025-12-16")
    xls_range = _normalize_date_value("2025/12/11to16")
    assert len(form_date) == 3 and len(xls_range) == 6
    assert _date_values_match(form_date, xls_range) is True
    assert _date_values_match(xls_range, form_date) is True
    # 区间起点命中（历史行为）保持一致
    assert _date_values_match(_normalize_date_value("2025-12-11"), xls_range) is True
    # 区间之外仍应报不一致
    assert _date_values_match(_normalize_date_value("2025-12-20"), xls_range) is False
