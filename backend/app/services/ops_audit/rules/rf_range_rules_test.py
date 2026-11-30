from app.services.ops_audit.rules import rf_range_rules
from app.services.ops_audit.rules.rf_range_rules import check_rf_range_values


def test_pm_weekly_main_flow_blank_is_optional_without_semantic_issue():
    issues = []
    order = {"WORKINGORDERCODE": "CH2606051780669608369"}
    form = {
        "WORKINGORDERCODE": "CH2606051780669608369",
        "DEVICEBRAND": "Thermo",
        "POLLUTANTTYPE": "PM10",
        "MAINFLOWVALUE": "",
        "AIRTEMPVALUE": "35.2",
        "REMARK": "",
    }

    check_rf_range_values(order, [("RF_W_PMCHECK", form)], issues)

    assert [issue.rule_id for issue in issues] == []


def test_nox_thermo_ozone_flow_greater_than_threshold_text_is_in_spec():
    issues = []
    order = {"WORKINGORDERCODE": "CH2605191779151736054"}
    form = {
        "WORKINGORDERCODE": "CH2605191779151736054",
        "DEVICEBRAND": "Thermo",
        "POLLUTANTTYPE": "NOX",
        "CYLLIANGCHECKVALUE": "＞50",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

    assert [issue.rule_id for issue in issues] == []


def test_nox_thermo_ozone_flow_converts_l_per_min_to_ml_per_min():
    for order_code, raw_value in [
        ("CH2606011780295532943", ">0.05l/min"),
        ("CH2606011780297365656", ">0.050L/min"),
    ]:
        issues = []
        form = {
            "WORKINGORDERCODE": order_code,
            "DEVICEBRAND": "THERMO",
            "POLLUTANTTYPE": "NOX",
            "CYLLIANGCHECKVALUE": raw_value,
        }

        check_rf_range_values({"WORKINGORDERCODE": order_code}, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

        assert [issue.rule_id for issue in issues] == []


def test_o3_signal_converts_volts_to_millivolts_before_range_check():
    issues = []
    order = {"WORKINGORDERCODE": "CH2606011780276955877"}
    form = {
        "WORKINGORDERCODE": "CH2606011780276955877",
        "DEVICEBRAND": "天虹",
        "POLLUTANTTYPE": "O3",
        "GYCHECKVALUE": "2.333V",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_O3", form)], issues)

    assert [issue.rule_id for issue in issues] == []


def test_nox_esa_reaction_temperature_is_not_range_audited():
    issues = []
    order = {"WORKINGORDERCODE": "CH2606061780721914673"}
    form = {
        "WORKINGORDERCODE": "CH2606061780721914673",
        "DEVICEBRAND": "ESA",
        "POLLUTANTTYPE": "NOX",
        "FYCHECKVALUE": "59.9℃",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

    assert [issue.rule_id for issue in issues if issue.rule_id != "RF_RANGE_BRAND_PROFILE_UNCOVERED"] == []
    assert [issue.rule_id for issue in issues] == ["RF_RANGE_BRAND_PROFILE_UNCOVERED"]


def test_nox_xh_reaction_pressure_uses_api_inhg_range():
    """XH 为 API 贴牌机，反应室压力按 In-Hg-A 口径 <10 判定（2026-11-16 档案校正）。"""

    for raw_value, expected_out_of_spec in [
        ("5.825", False),
        ("9.700", False),
        ("10.5", True),
        ("20 kPa", False),  # 20 kPa ≈ 5.9 In-Hg-A，单位换算后仍在 <10 内
    ]:
        issues = []
        order = {"WORKINGORDERCODE": "CH2606041780562726996"}
        form = {
            "WORKINGORDERCODE": "CH2606041780562726996",
            "DEVICEBRAND": "XH",
            "POLLUTANTTYPE": "NOX",
            "FYSHICHECKVALUE": raw_value,
        }

        check_rf_range_values(order, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

        has_range_issue = any(issue.rule_id == "RF_RANGE_OUT_OF_SPEC" for issue in issues)
        assert has_range_issue is expected_out_of_spec, (raw_value, issues)


def test_nox_thermo_reaction_pressure_is_not_range_audited():
    issues = []
    order = {"WORKINGORDERCODE": "CH2606031780491579385"}
    form = {
        "WORKINGORDERCODE": "CH2606031780491579385",
        "DEVICEBRAND": "THERMO",
        "POLLUTANTTYPE": "NOX",
        "FYSHICHECKVALUE": "5.825",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

    assert [issue.rule_id for issue in issues if issue.rule_id != "RF_RANGE_BRAND_PROFILE_UNCOVERED"] == []


def test_nox_xh_reaction_temperature_uses_source_range():
    for raw_value, expected_out_of_spec in [("59.9℃", True), ("50", False), ("49", False), ("51", False)]:
        issues = []
        order = {"WORKINGORDERCODE": "CH2606041780562726996"}
        form = {
            "WORKINGORDERCODE": "CH2606041780562726996",
            "DEVICEBRAND": "XH",
            "POLLUTANTTYPE": "NOX",
            "FYCHECKVALUE": raw_value,
        }

        check_rf_range_values(order, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

        has_range_issue = any(issue.rule_id == "RF_RANGE_OUT_OF_SPEC" for issue in issues)
        assert has_range_issue is expected_out_of_spec, (raw_value, issues)


def test_o3_th_brand_with_thermo_model_uses_thermo_signal_ranges():
    issues = []
    order = {"WORKINGORDERCODE": "CH2606061780704863545"}
    form = {
        "WORKINGORDERCODE": "CH2606061780704863545",
        "DEVICEBRAND": "TH",
        "DEVICEMODEL": "49i",
        "POLLUTANTTYPE": "O3",
        "GYCHECKVALUE": "45866.333HZ",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_O3", form)], issues)

    assert [issue.rule_id for issue in issues] == []


def test_o3_th_brand_with_tianhong_model_uses_tianhong_signal_ranges():
    issues = []
    order = {"WORKINGORDERCODE": "WO-TH-2001H"}
    form = {
        "WORKINGORDERCODE": "WO-TH-2001H",
        "DEVICEBRAND": "TH",
        "DEVICEMODEL": "TH-2001H",
        "POLLUTANTTYPE": "O3",
        "GYCHECKVALUE": "45866.333HZ",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_O3", form)], issues)

    matched = [issue for issue in issues if issue.rule_id == "RF_RANGE_OUT_OF_SPEC"]
    assert len(matched) == 1
    assert "超出TH品牌正常范围" in matched[0].message


def test_weekly_gaseous_profiles_classify_th_abbreviation_by_model():
    profiles = {
        **rf_range_rules.RANGE_PROFILES.get("o3_weekly_check_profiles", {}),
        **rf_range_rules.RANGE_PROFILES.get("nox_weekly_check_profiles", {}),
        **rf_range_rules.RANGE_PROFILES.get("so2_weekly_check_profiles", {}),
    }

    assert profiles
    for _profile in profiles.values():
        aliases = rf_range_rules.COMMON_BRAND_ALIASES
        assert rf_range_rules._normalize_profile_brand("TH", aliases, "2001H") == "TH"
        assert rf_range_rules._normalize_profile_brand("TH", aliases, "2004H") == "TH"
        assert rf_range_rules._normalize_profile_brand("TH", aliases, "49i") == "THERMO"
        assert rf_range_rules._normalize_profile_brand("TH", aliases, "") == "THERMO"
        assert rf_range_rules._normalize_profile_brand("天虹", aliases) == "TH"


def test_nox_reference_pmt_out_of_spec_carries_abnormal_handling_for_semantic_review():
    issues = []
    order = {"WORKINGORDERCODE": "WO-NOX-PMT"}
    form = {
        "WORKINGORDERCODE": "WO-NOX-PMT",
        "DEVICEBRAND": "FPI",
        "POLLUTANTTYPE": "NOX",
        "PMTCHECKVALUE": "-0.002",
        "EXCEPTIONHANDLINGRECORD": "检查发现参考PMT偏低，已清洁光室并复测恢复正常。",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

    matched = [issue for issue in issues if issue.rule_id == "RF_RANGE_OUT_OF_SPEC"]
    assert len(matched) == 1
    evidence = __import__("json").loads(matched[0].evidence)
    assert evidence["needs_semantic_review"] is True
    assert evidence["handling_record_candidates"] == {
        "EXCEPTIONHANDLINGRECORD": "检查发现参考PMT偏低，已清洁光室并复测恢复正常。"
    }
    assert evidence["out_of_spec_values"][0]["field"] == "PMTCHECKVALUE"
    assert evidence["out_of_spec_values"][0]["label"] == "参考PMT信号"


def test_nox_reference_pmt_out_of_spec_carries_field_row_explanation():
    issues = []
    order = {"WORKINGORDERCODE": "CH2606051780652736334"}
    form = {
        "WORKINGORDERCODE": "CH2606051780652736334",
        "DEVICEBRAND": "FPI",
        "POLLUTANTTYPE": "NOX",
        "PMTCHECKVALUE": "-0.002",
        "PMTCHECKROW": "表格范围有误",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

    matched = [issue for issue in issues if issue.rule_id == "RF_RANGE_OUT_OF_SPEC"]
    assert len(matched) == 1
    evidence = __import__("json").loads(matched[0].evidence)
    assert evidence["handling_record_candidates"]["PMTCHECKROW"] == "表格范围有误"


def test_nox_reference_pmt_uses_inline_factory_range_before_brand_default():
    issues = []
    order = {"WORKINGORDERCODE": "CH2606051780659850956"}
    form = {
        "WORKINGORDERCODE": "CH2606051780659850956",
        "DEVICEBRAND": "FPI",
        "POLLUTANTTYPE": "NOX",
        "PMTCHECKVALUE": "0.018",
        "PMTCHECKROW": "厂家文件范围：0～4.096 v",
        "REMARK": "",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

    assert [issue.rule_id for issue in issues] == []


def test_nox_xh_sample_pressure_converts_inhg_to_kpa_before_range_check():
    issues = []
    order = {"WORKINGORDERCODE": "CH2606021780386015769"}
    form = {
        "WORKINGORDERCODE": "CH2606021780386015769",
        "DEVICEBRAND": "XH",
        "POLLUTANTTYPE": "NOX",
        "CYYLCHECKVALUE": "25.6 In-Hg-A",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

    assert [issue.rule_id for issue in issues] == []


def test_nox_esa_sample_pressure_with_hpa_does_not_report_unit_mismatch():
    issues = []
    order = {"WORKINGORDERCODE": "CH2606011780302457542"}
    form = {
        "WORKINGORDERCODE": "CH2606011780302457542",
        "DEVICEBRAND": "ESA",
        "POLLUTANTTYPE": "NOX",
        "CYYLCHECKVALUE": "978 hPa",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

    assert [
        issue.rule_id
        for issue in issues
        if issue.rule_id in {"RF_RANGE_OUT_OF_SPEC", "RF_RANGE_UNIT_MISMATCH"}
    ] == []


def test_fpi_ranges_follow_source_view():
    cases = [
        # O3 采样流量 A：视图 720～880 SCCM
        ("RF_W_GASEOUSCHECK_O3", {"DEVICEBRAND": "聚光", "POLLUTANTTYPE": "O3", "CYLLCHECKVALUE": "800"}, False),
        ("RF_W_GASEOUSCHECK_O3", {"DEVICEBRAND": "聚光", "POLLUTANTTYPE": "O3", "CYLLCHECKVALUE": "900"}, True),
        # CO 截距：视图 -200～500（未标单位，暂按数值区间审）
        ("RF_W_GASEOUSCHECK_CO", {"DEVICEBRAND": "聚光", "POLLUTANTTYPE": "CO", "JGCHECKVALUE": "100"}, False),
        ("RF_W_GASEOUSCHECK_CO", {"DEVICEBRAND": "聚光", "POLLUTANTTYPE": "CO", "JGCHECKVALUE": "600"}, True),
        # CO 采样流量：视图 720～880 SCCM
        ("RF_W_GASEOUSCHECK_CO", {"DEVICEBRAND": "聚光", "POLLUTANTTYPE": "CO", "CYLLCHECKVALUE": "800"}, False),
        ("RF_W_GASEOUSCHECK_CO", {"DEVICEBRAND": "聚光", "POLLUTANTTYPE": "CO", "CYLLCHECKVALUE": "1000"}, True),
        # PM 流量：视图 15.87～17.54 L/min，不区分品牌
        ("RF_W_PMCHECK", {"DEVICEBRAND": "聚光", "POLLUTANTTYPE": "PM10", "MAINFLOWVALUE": "16.0"}, False),
        ("RF_W_PMCHECK", {"DEVICEBRAND": "聚光", "POLLUTANTTYPE": "PM10", "MAINFLOWVALUE": "18.0"}, True),
    ]
    for table, form, expected_issue in cases:
        issues = []
        check_rf_range_values({"WORKINGORDERCODE": "WO-FPI-SHEET"}, [(table, form)], issues)
        has_range_issue = any(issue.rule_id == "RF_RANGE_OUT_OF_SPEC" for issue in issues)
        assert has_range_issue is expected_issue, (table, form, issues)


def test_o3_api_sample_pressure_upper_bound_is_32_in_hg_a():
    cases = [
        ("31", False),
        ("32", False),
        ("32.5", True),
        ("33", True),
    ]
    for raw_value, expected_issue in cases:
        issues = []
        form = {
            "WORKINGORDERCODE": "WO-O3-API-PRESSURE",
            "DEVICEBRAND": "API",
            "POLLUTANTTYPE": "O3",
            "CYYLCHECKVALUE": raw_value,
        }
        check_rf_range_values({"WORKINGORDERCODE": "WO-O3-API-PRESSURE"}, [("RF_W_GASEOUSCHECK_O3", form)], issues)
        has_range_issue = any(issue.rule_id == "RF_RANGE_OUT_OF_SPEC" for issue in issues)
        assert has_range_issue is expected_issue, (raw_value, issues)


def test_co_48i_flow_panel_ml_per_min_reading_is_unit_ambiguous_not_issue():
    """48i 面板 mL/min 读数（400=0.4L/min 在范围内）不判超标，出单位歧义技术诊断（2026-11 海丰牛黄山反馈）。"""
    issues = []
    order = {"WORKINGORDERCODE": "CH2611031793708931700"}
    form = {
        "WORKINGORDERCODE": "CH2611031793708931700",
        "DEVICEBRAND": "TE",
        "DEVICEMODEL": "48i",
        "POLLUTANTTYPE": "CO",
        "CYLLCHECKVALUE": "400.0000",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_CO", form)], issues)

    assert [i.rule_id for i in issues if i.rule_id == "RF_RANGE_OUT_OF_SPEC"] == []
    ambiguous = [i for i in issues if i.rule_id == "RF_RANGE_UNIT_AMBIGUOUS_FLOW"]
    assert len(ambiguous) == 1
    assert "单位歧义" in ambiguous[0].message


def test_co_48i_flow_filled_in_l_per_min_stays_in_range():
    """同型号 48i 也有站点按 L/min 填报（新丰丰城 0.996），直接在范围内，零输出。"""
    issues = []
    order = {"WORKINGORDERCODE": "CH2611051793889633176"}
    form = {
        "WORKINGORDERCODE": "CH2611051793889633176",
        "DEVICEBRAND": "TE",
        "DEVICEMODEL": "48i",
        "POLLUTANTTYPE": "CO",
        "CYLLCHECKVALUE": "0.996",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_CO", form)], issues)

    assert [issue.rule_id for issue in issues] == []


def test_co_48i_flow_out_of_range_under_both_unit_readings_still_flags():
    """两种单位读法都越界（真故障 4000）仍判超标，救援只放过恰好一种读法命中的歧义值。"""
    issues = []
    order = {"WORKINGORDERCODE": "CHTEST48001"}
    form = {
        "WORKINGORDERCODE": "CHTEST48001",
        "DEVICEBRAND": "THERMO",
        "DEVICEMODEL": "48i",
        "POLLUTANTTYPE": "CO",
        "CYLLCHECKVALUE": "4000.0000",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_CO", form)], issues)

    out_of_spec = [i for i in issues if i.rule_id == "RF_RANGE_OUT_OF_SPEC"]
    assert len(out_of_spec) == 1
    assert "4000.0000" in out_of_spec[0].message
    import json
    evidence = json.loads(out_of_spec[0].evidence)
    assert evidence["observed_value"]["unit_conversion_applied"] is False


def test_co_aqms_400_wheel_temperature_is_not_range_audited():
    """AQMS-400 相关轮实测 ~58℃，FPI 66-70 阈值不适用，按型号未覆盖处理（2026-11 普宁城东反馈）。"""
    issues = []
    order = {"WORKINGORDERCODE": "CH2611021793625567131"}
    form = {
        "WORKINGORDERCODE": "CH2611021793625567131",
        "DEVICEBRAND": "FPI",
        "DEVICEMODEL": "AQMS-400",
        "POLLUTANTTYPE": "CO",
        "GFCCHECKVALUE": "58.02",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_CO", form)], issues)

    assert [issue.rule_id for issue in issues if issue.rule_id != "RF_RANGE_BRAND_PROFILE_UNCOVERED"] == []
    uncovered = [i for i in issues if i.rule_id == "RF_RANGE_BRAND_PROFILE_UNCOVERED"]
    assert len(uncovered) == 1
    assert "型号AQMS-400" in uncovered[0].message


def test_nox_ac32e_sample_pressure_is_not_range_audited():
    """AC32e 采样压力填报口径与 ESA 408-610mV 档案不符，按型号未覆盖处理（2026-11 惠来惠城反馈）。"""
    issues = []
    order = {"WORKINGORDERCODE": "CH2611061793974360504"}
    form = {
        "WORKINGORDERCODE": "CH2611061793974360504",
        "DEVICEBRAND": "ESA",
        "DEVICEMODEL": "AC32e",
        "POLLUTANTTYPE": "NOX",
        "CYYLCHECKVALUE": "192.2531",
    }

    check_rf_range_values(order, [("RF_W_GASEOUSCHECK_NOX", form)], issues)

    assert [issue.rule_id for issue in issues if issue.rule_id != "RF_RANGE_BRAND_PROFILE_UNCOVERED"] == []
    uncovered = [i for i in issues if i.rule_id == "RF_RANGE_BRAND_PROFILE_UNCOVERED"]
    assert len(uncovered) == 1
    assert "AC32e" in uncovered[0].message
