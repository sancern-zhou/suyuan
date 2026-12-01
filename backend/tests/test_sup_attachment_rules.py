"""组分站附件档案规则单测（审核二期）。

覆盖 SUP_ATTACHMENT_REQUIRED_MISSING / SUP_ATTACHMENT_ITEM_MATCH 的命中、
豁免与通过路径；案例背景：丰顺八乡山 BC 年检缺报告、博罗石下周质控等。
"""

import json

from app.services.ops_audit.models import Issue
from app.services.ops_audit.rules.sup_attachment_rules import (
    MISSING_RULE_ID,
    ITEM_MATCH_RULE_ID,
    check_sup_attachment_rules,
)


def _run(forms, wo_commonfiles=None, attachments=None):
    issues: list[Issue] = []
    check_sup_attachment_rules(
        {"WORKINGORDERCODE": "CH_TEST"},
        forms,
        attachments or [],
        wo_commonfiles or [],
        issues,
    )
    return issues


def _file(typecode, filename):
    return {"TYPECODE": typecode, "FILENAME": filename}


def _year_form(**overrides):
    form = {
        "WORKINGORDERCODE": "CH2609241790216699673",
        "RULEITEMTAG": "Sup_RF_PDLIYearCheck",
        "POLLUTANTTYPE": "BC",
        "CHECKDATE": "2026-09-23 00:00:00",
    }
    form.update(overrides)
    return [("SUP_RF_COMMON", form)]


# ---------------------------------------------------------------------------
# SUP_ATTACHMENT_REQUIRED_MISSING（案例：丰顺八乡山 7 张 jpg 无维护报告）
# ---------------------------------------------------------------------------


def test_missing_report_hits_when_only_process_photos():
    files = [
        _file("Sup_RF_PDLIYearCheck_BC", "气路清洁.jpg"),
        _file("Sup_RF_PDLIYearCheck_BC", "稳定性测试 (7).jpg"),
        _file("Sup_RF_PDLIYearCheck_BC", "零点测试 (5).jpg"),
    ]
    issues = _run(_year_form(), wo_commonfiles=files)

    matched = [issue for issue in issues if issue.rule_id == MISSING_RULE_ID]
    assert len(matched) == 1
    assert matched[0].severity == "高"
    assert "报告" in matched[0].message
    evidence = json.loads(matched[0].evidence)
    assert evidence["attachment_count"] == 3
    assert evidence["missing"][0]["class"] == "report"


def test_report_document_passes():
    files = [
        _file("Sup_RF_PDLIYearCheck_BC", "2026丰顺八乡山非常规仪器预防性维护报告.doc"),
        _file("Sup_RF_PDLIYearCheck_BC", "气路清洁.jpg"),
    ]
    issues = _run(_year_form(), wo_commonfiles=files)

    assert MISSING_RULE_ID not in {issue.rule_id for issue in issues}


def test_exemption_remark_skips_report_requirement():
    files = [_file("Sup_RF_PDLIYearCheck_BC", "仪器参数.jpg")]
    forms = _year_form(remark="设备运行正常，无需送检，预防性维护")
    issues = _run(forms, wo_commonfiles=files)

    assert issues == []


def test_missing_data_file_hits_for_week_qc():
    form = {
        "RULEITEMTAG": "Sup_RF_Week_NMHCQC",
        "POLLUTANTTYPE": "NMHC",
        "CHECKDATE": "2026-09-14 00:00:00",
    }
    files = [
        _file("Sup_RF_Week_NMHCQC_NMHC", "甲烷非甲烷零点核查.jpg"),
        _file("Sup_RF_Week_NMHCQC_NMHC", "甲烷非甲烷跨度核查.jpg"),
    ]
    issues = _run([("SUP_RF_COMMON", form)], wo_commonfiles=files)

    matched = [issue for issue in issues if issue.rule_id == MISSING_RULE_ID]
    assert len(matched) == 1
    assert "数据文件" in matched[0].message


def test_data_file_xlsx_passes_for_week_qc():
    form = {
        "RULEITEMTAG": "Sup_RF_Week_NMHCQC",
        "POLLUTANTTYPE": "NMHC",
        "CHECKDATE": "2026-09-14 00:00:00",
    }
    files = [
        _file("Sup_RF_Week_NMHCQC_NMHC", "2026年09月08日甲烷非甲烷分析仪质控检查.xlsx"),
        _file("Sup_RF_Week_NMHCQC_NMHC", "甲烷非甲烷零点核查.jpg"),
    ]
    issues = _run([("SUP_RF_COMMON", form)], wo_commonfiles=files)

    assert issues == []


def test_attachments_from_links_source_are_matched():
    """wo_commonfile_links 来源（refid 型附件表）同样参与匹配。"""

    form = {
        "RULEITEMTAG": "Sup_RF_WaterSolubleIonsQuality",
        "POLLUTANTTYPE": "WaterSolubleIons",
        "CHECKDATE": "2026-08-27 00:00:00",
    }
    links = [
        {"refid": "CH_TEST", "typecode": "Sup_RF_WaterSolubleIonsQuality_WaterSolubleIons",
         "filename": "气体-气溶胶水溶性离子质控记录表2026年8月27日.xlsx"},
    ]
    issues = _run([("SUP_RF_COMMON", form)], attachments=links)

    assert issues == []


# ---------------------------------------------------------------------------
# SUP_ATTACHMENT_ITEM_MATCH（附件类型码监测项目后缀与表单 pollutanttype 一致性）
# ---------------------------------------------------------------------------


def test_item_match_hits_when_all_typecodes_mismatch_pollutant():
    form = {
        "RULEITEMTAG": "Sup_RF_Week_NMHCQC",
        "POLLUTANTTYPE": "NMHC",
        "CHECKDATE": "2026-09-28 00:00:00",
    }
    files = [
        _file("Sup_RF_Week_NMHCQC_HCHO", "甲醛零点核查.jpg"),
        _file("Sup_RF_Week_NMHCQC_HCHO", "甲醛质控数据.xlsx"),
    ]
    issues = _run([("SUP_RF_COMMON", form)], wo_commonfiles=files)

    matched = [issue for issue in issues if issue.rule_id == ITEM_MATCH_RULE_ID]
    assert len(matched) == 1
    assert matched[0].severity == "高"
    assert "不一致" in matched[0].message


def test_item_match_passes_when_suffix_matches():
    form = {
        "RULEITEMTAG": "Sup_RF_Week_NMHCQC",
        "POLLUTANTTYPE": "NMHC",
        "CHECKDATE": "2026-09-28 00:00:00",
    }
    files = [
        _file("Sup_RF_Week_NMHCQC_NMHC", "甲烷非甲烷零点核查.jpg"),
        _file("Sup_RF_Week_NMHCQC_HCHO", "串门误传.jpg"),
    ]
    issues = _run([("SUP_RF_COMMON", form)], wo_commonfiles=files)

    assert ITEM_MATCH_RULE_ID not in {issue.rule_id for issue in issues}


def test_item_match_skips_without_attachments():
    form = {
        "RULEITEMTAG": "Sup_RF_Week_NMHCQC",
        "POLLUTANTTYPE": "NMHC",
        "CHECKDATE": "2026-09-28 00:00:00",
    }
    issues = _run([("SUP_RF_COMMON", form)], wo_commonfiles=[])

    # 无附件时 item_match 不判（无证据），但必需数据文件缺失仍命中。
    assert ITEM_MATCH_RULE_ID not in {issue.rule_id for issue in issues}
    assert MISSING_RULE_ID in {issue.rule_id for issue in issues}


def test_item_match_normalizes_separator_between_pollutant_and_typecode():
    """pollutanttype 含分隔符（CO2/CH4/CO/N2O）与 typecode 连续后缀
    （CO2CH4CON2O）应视为匹配——2026-11-14 全年验证发现的温室气体族
    系统性误报源（归一化未去 "/"）。"""

    form = {
        "RULEITEMTAG": "Sup_RF_HP_StationCheck",
        "POLLUTANTTYPE": "CO2/CH4/CO/N2O",
        "CHECKDATE": "2026-10-20 00:00:00",
    }
    files = [
        _file("Sup_RF_HP_StationCheck_CO2CH4CON2O", "站房周检查照片1.jpg"),
        _file("Sup_RF_HP_StationCheck_CO2CH4CON2O", "站房周检查照片2.jpg"),
    ]
    issues = _run([("SUP_RF_COMMON", form)], wo_commonfiles=files)
    assert ITEM_MATCH_RULE_ID not in {issue.rule_id for issue in issues}

    # 真正不匹配的后缀仍应命中
    files_bad = [_file("Sup_RF_HP_StationCheck_PSF", "无关项目附件.jpg")]
    issues = _run([("SUP_RF_COMMON", form)], wo_commonfiles=files_bad)
    assert ITEM_MATCH_RULE_ID in {issue.rule_id for issue in issues}


# ---------------------------------------------------------------------------
# SUP_ATTACHMENT_ITEM_MATCH 多设备工单（2026-11-30 运维反馈：西园路 PANs/NH3 双设备）
# ---------------------------------------------------------------------------


def _flow_form(pollutant, **overrides):
    form = {
        "WORKINGORDERCODE": "CH2611131794558038220",
        "RULEITEMTAG": "Sup_RF_DeviceFlowCheck",
        "POLLUTANTTYPE": pollutant,
        "CHECKDATE": "2026-11-13 00:00:00",
    }
    form.update(overrides)
    return ("SUP_RF_DEVICEFLOWCHECK", form)


def test_item_match_sibling_record_claims_attachments():
    """PANs 记录无流速要求、NH3 照片按 _NH3 正确归类：该附件归属兄弟记录，不判错挂。"""

    forms = [_flow_form("NH3"), _flow_form("PANs")]
    files = [
        _file("Sup_RF_DeviceFlowCheck_NH3", "测量流量.jpg"),
        _file("Sup_RF_DeviceFlowCheck_NH3", "显示流量.jpg"),
    ]
    issues = _run(forms, wo_commonfiles=files)

    assert ITEM_MATCH_RULE_ID not in {issue.rule_id for issue in issues}


def test_item_match_sibling_claim_requires_all_mismatched_attachments_claimed():
    """附件指向工单内不存在的监测项目（无兄弟记录认领）仍判失败。"""

    forms = [_flow_form("NH3"), _flow_form("PANs")]
    files = [_file("Sup_RF_DeviceFlowCheck_PM1", "PM1实测流量.jpg")]
    issues = _run(forms, wo_commonfiles=files)

    assert [issue for issue in issues if issue.rule_id == ITEM_MATCH_RULE_ID]


def test_item_match_partially_claimed_attachments_still_hit():
    """一半附件归属 NH3 兄弟记录、一半指向不存在的 PM1：仍应命中。"""

    forms = [_flow_form("NH3"), _flow_form("PANs")]
    files = [
        _file("Sup_RF_DeviceFlowCheck_NH3", "NH3显示流量.jpg"),
        _file("Sup_RF_DeviceFlowCheck_PM1", "PM1实测流量.jpg"),
    ]
    issues = _run(forms, wo_commonfiles=files)

    assert [issue for issue in issues if issue.rule_id == ITEM_MATCH_RULE_ID]


def test_mirrored_attachment_sources_counted_once_in_missing_evidence():
    """WO_COMMONFILE 与 wo_commonfile_links 镜像行不使"现有附件 N 个"翻倍。"""

    form = {
        "RULEITEMTAG": "Sup_RF_Week_NMHCQC",
        "POLLUTANTTYPE": "NMHC",
        "CHECKDATE": "2026-09-14 00:00:00",
    }
    links = [
        {"refid": "CH_TEST", "typecode": "Sup_RF_Week_NMHCQC_NMHC", "filename": "总管加热.jpg",
         "filepath": "/WebFiles/NewFiles/2026/09/24/SupCheck/A/1.jpg"},
        {"refid": "CH_TEST", "typecode": "Sup_RF_Week_NMHCQC_NMHC", "filename": "站房温湿度.jpg",
         "filepath": "/WebFiles/NewFiles/2026/09/24/SupCheck/A/2.jpg"},
    ]
    mirrors = [
        {"REFID": "CH_TEST", "TYPECODE": "Sup_RF_Week_NMHCQC_NMHC", "FILENAME": "总管加热.jpg",
         "FILEPATH": "/WebFiles/NewFiles/2026/09/24/SupCheck/A/1.jpg"},
        {"REFID": "CH_TEST", "TYPECODE": "Sup_RF_Week_NMHCQC_NMHC", "FILENAME": "站房温湿度.jpg",
         "FILEPATH": "/WebFiles/NewFiles/2026/09/24/SupCheck/A/2.jpg"},
    ]
    issues = _run([("SUP_RF_COMMON", form)], attachments=links, wo_commonfiles=mirrors)

    matched = [issue for issue in issues if issue.rule_id == MISSING_RULE_ID]
    assert len(matched) == 1
    evidence = json.loads(matched[0].evidence)
    assert evidence["attachment_count"] == 2
    assert len(evidence["sample_attachments"]) == 2
    assert "现有附件 2 个" in matched[0].message
