"""ESA 新旧版周巡检参数（型号级阈值）测试。

数据来源：《ESA新旧版周巡检工单参数范围汇总表》（2026-12 业务提供）。
- 旧版 m 型号（O342m/AC32m/AF22m/CO12m）为 mV 信号口径，与平台视图文本一致；
- 新版 e 型号（O342e/AC32e/AF22e/CO12e）为说明书物理量口径（hPa/L/h/mA/℃），
  其中 AC32e 说明书无明确范围，只做技术诊断不做阈值比对。

型号识别走 DEVICEMODEL 等字段，阈值由 rf_range_profiles.yaml 的
`model_ranges` 在品牌阈值之上按型号覆盖。
"""

import json

import pytest

from app.services.ops_audit.rules.rf_range_rules import check_rf_range_values


def _check(table, pollutant, field, value, model="", brand="ESA"):
    form = {
        "WORKINGORDERCODE": "WO-ESA-MODEL",
        "DEVICEBRAND": brand,
        "POLLUTANTTYPE": pollutant,
    }
    if model:
        form["DEVICEMODEL"] = model
    if field:
        form[field] = value
    issues = []
    check_rf_range_values({"WORKINGORDERCODE": "WO-ESA-MODEL"}, [(table, form)], issues)
    return issues


def _rule_ids(issues):
    return [issue.rule_id for issue in issues]


@pytest.mark.parametrize(
    "table,pollutant,field,value,model,expected_out_of_spec",
    [
        # O3 O342e：测量/参比信号 500～3000 mV（旧版 O342m 500～4800 mV）
        ("RF_W_GASEOUSCHECK_O3", "O3", "GYCHECKVALUE", "500", "O342e", False),
        ("RF_W_GASEOUSCHECK_O3", "O3", "GYCHECKVALUE", "3000", "O342e", False),
        ("RF_W_GASEOUSCHECK_O3", "O3", "GYCHECKVALUE", "499", "O342e", True),
        ("RF_W_GASEOUSCHECK_O3", "O3", "GYBCHECKVALUE", "3001", "O342e", True),
        ("RF_W_GASEOUSCHECK_O3", "O3", "ZWDCHECKVALUE", "2800", "O342e", False),
        ("RF_W_GASEOUSCHECK_O3", "O3", "ZWDBCHECKVALUE", "3200", "O342e", True),
        # 旧版 m 型号保留原视图口径（3500 mV 在新版外、旧版内）
        ("RF_W_GASEOUSCHECK_O3", "O3", "GYCHECKVALUE", "3500", "O342m", False),
        ("RF_W_GASEOUSCHECK_O3", "O3", "GYCHECKVALUE", "3500", "", False),
        # O3 O342e：样气压力 300～1200 hPa
        ("RF_W_GASEOUSCHECK_O3", "O3", "CYYLCHECKVALUE", "300", "O342e", False),
        ("RF_W_GASEOUSCHECK_O3", "O3", "CYYLCHECKVALUE", "1200", "O342e", False),
        ("RF_W_GASEOUSCHECK_O3", "O3", "CYYLCHECKVALUE", "250", "O342e", True),
        ("RF_W_GASEOUSCHECK_O3", "O3", "CYYLCHECKVALUE", "1300", "O342e", True),
        # O3 O342e：采样流量 30～90 L/h（含单位换算：1 L/min = 60 L/h）
        ("RF_W_GASEOUSCHECK_O3", "O3", "CYLLCHECKVALUE", "30", "O342e", False),
        ("RF_W_GASEOUSCHECK_O3", "O3", "CYLLCHECKVALUE", "90", "O342e", False),
        ("RF_W_GASEOUSCHECK_O3", "O3", "CYLLCHECKVALUE", "1 L/min", "O342e", False),
        ("RF_W_GASEOUSCHECK_O3", "O3", "CYLLCHECKVALUE", "100", "O342e", True),
        ("RF_W_GASEOUSCHECK_O3", "O3", "CYLLBCHECKVALUE", "0.4 L/min", "O342e", True),
        # O3 O342e：样品温度 5～45 ℃
        ("RF_W_GASEOUSCHECK_O3", "O3", "FYCHECKVALUE", "5", "O342e", False),
        ("RF_W_GASEOUSCHECK_O3", "O3", "FYCHECKVALUE", "45℃", "O342e", False),
        ("RF_W_GASEOUSCHECK_O3", "O3", "FYCHECKVALUE", "46℃", "O342e", True),
        # CO CO12e：测量/参比信号 50～1200 mA
        ("RF_W_GASEOUSCHECK_CO", "CO", "GYCHECKVALUE", "800", "CO12e", False),
        ("RF_W_GASEOUSCHECK_CO", "CO", "GYCHECKVALUE", "50", "CO12e", False),
        ("RF_W_GASEOUSCHECK_CO", "CO", "GYCHECKVALUE", "40", "CO12e", True),
        ("RF_W_GASEOUSCHECK_CO", "CO", "PMTCHECKVALUE", "1300", "CO12e", True),
        # CO CO12e：采样压力 800～1200 hPa / 采样流量 5～90 L/h
        ("RF_W_GASEOUSCHECK_CO", "CO", "CYYLCHECKVALUE", "1000", "CO12e", False),
        ("RF_W_GASEOUSCHECK_CO", "CO", "CYYLCHECKVALUE", "700", "CO12e", True),
        ("RF_W_GASEOUSCHECK_CO", "CO", "CYLLCHECKVALUE", "60", "CO12e", False),
        ("RF_W_GASEOUSCHECK_CO", "CO", "CYLLCHECKVALUE", "100 L/h", "CO12e", True),
        # CO CO12e：光室温度/相关轮温度 44～48 ℃
        ("RF_W_GASEOUSCHECK_CO", "CO", "GSWDCHECKVALUE", "46", "CO12e", False),
        ("RF_W_GASEOUSCHECK_CO", "CO", "GSWDCHECKVALUE", "50", "CO12e", True),
        ("RF_W_GASEOUSCHECK_CO", "CO", "GFCCHECKVALUE", "46", "CO12e", False),
        ("RF_W_GASEOUSCHECK_CO", "CO", "GFCCHECKVALUE", "40", "CO12e", True),
        # 旧版 CO12m 光室温度保留 380～500 mV 口径
        ("RF_W_GASEOUSCHECK_CO", "CO", "GSWDCHECKVALUE", "400", "CO12m", False),
        ("RF_W_GASEOUSCHECK_CO", "CO", "GSWDCHECKVALUE", "350", "CO12m", True),
        # SO2 AF22e：采样压力 800～1200 hPa / 采样流量 5～90 L/h
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "CYYLCHECKVALUE", "1000", "AF22e", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "CYYLCHECKVALUE", "1300", "AF22e", True),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "CYLLCHECKVALUE", "60", "AF22e", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "CYLLCHECKVALUE", "3", "AF22e", True),
        # SO2 AF22e：紫外灯光强 ≥130 mV（汇总表未标单位，站点 mV 口径读数佐证量纲）
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "150", "AF22e", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "130", "AF22e", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "120", "AF22e", True),
        # 带单位读数：131 mV 合格、120 mV 越界、5 V=5000 mV 合格、0.05 V=50 mV 越界
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "131mv", "AF22e", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "130.7mv", "AF22e", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "120mv", "AF22e", True),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "129.7mv", "AF22e", True),
        # 无单位读数按 V 面板口径读（<10 V）：站点 1444/1445/1520 长期填 2.6/2.7
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "2.7", "AF22e", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "2.6", "AF22e", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "2.7V", "AF22e", False),
        # 旧版 AF22m 紫外灯光强保留 2.0～9.0 V 口径
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "5 V", "AF22m", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "5 V", "AF22e", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "ZWDCHECKVALUE", "0.05 V", "AF22e", True),
        # SO2 AF22e：高压电源 1600～4000 mV / 反应室温度 48～52 ℃
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "GYCHECKVALUE", "2000", "AF22e", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "GYCHECKVALUE", "1500", "AF22e", True),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "FYCHECKVALUE", "50", "AF22e", False),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "FYCHECKVALUE", "55", "AF22e", True),
    ],
)
def test_esa_e_model_ranges_follow_new_version_table(
    table, pollutant, field, value, model, expected_out_of_spec
):
    issues = _check(table, pollutant, field, value, model=model)
    has_out_of_spec = "RF_RANGE_OUT_OF_SPEC" in _rule_ids(issues)
    assert has_out_of_spec is expected_out_of_spec, (table, field, value, model, issues)


@pytest.mark.parametrize(
    "field,value",
    [
        ("CYLLCHECKVALUE", "3000"),  # 采样流量，旧版视图无 ESA 阈值
        ("PMTCHECKVALUE", "30000"),  # 参考 PMT，旧版 0～9999 mV
        ("GYCHECKVALUE", "3000"),  # 高压电源，旧版 500～950 V
        ("FYSHICHECKVALUE", "500"),  # 反应室压力，旧版 133～433 mV
        ("CYYLCHECKVALUE", "978 hPa"),
    ],
)
def test_ac32e_has_no_explicit_manual_range_and_is_not_range_audited(field, value):
    """AC32e 说明书无明确范围：只出技术诊断，不计工单问题。"""

    issues = _check("RF_W_GASEOUSCHECK_NOX", "NOX", field, value, model="AC32e")
    assert "RF_RANGE_OUT_OF_SPEC" not in _rule_ids(issues)
    uncovered = [issue for issue in issues if issue.rule_id == "RF_RANGE_BRAND_PROFILE_UNCOVERED"]
    assert len(uncovered) == 1
    assert "AC32e" in uncovered[0].message


def test_ac32m_still_uses_old_esa_signal_ranges():
    """同品牌旧型号保留平台视图口径，型号级阈值不误伤存量设备。"""

    issues = _check("RF_W_GASEOUSCHECK_NOX", "NOX", "GYCHECKVALUE", "3000", model="AC32m")
    assert "RF_RANGE_OUT_OF_SPEC" in _rule_ids(issues)
    out_of_spec = next(issue for issue in issues if issue.rule_id == "RF_RANGE_OUT_OF_SPEC")
    evidence = json.loads(out_of_spec.evidence)
    assert evidence["expected_range"]["text"] == "500-950 V"


def test_esa_new_flow_range_treats_unitless_reading_as_unit_ambiguity():
    """O342e 采样流量无单位读数按 L/min 读法在 30～90 L/h 内：单位歧义不判问题。"""

    issues = _check("RF_W_GASEOUSCHECK_O3", "O3", "CYLLCHECKVALUE", "0.8", model="O342e")
    assert "RF_RANGE_OUT_OF_SPEC" not in _rule_ids(issues)
    assert "RF_RANGE_UNIT_AMBIGUOUS_FLOW" in _rule_ids(issues)
    ambiguous = next(issue for issue in issues if issue.rule_id == "RF_RANGE_UNIT_AMBIGUOUS_FLOW")
    evidence = json.loads(ambiguous.evidence)
    readings = evidence["fields"][0]["readings"]
    assert readings["alternative_unit"] == "l/min"
    assert readings["alternative_value"] == pytest.approx(48.0)


@pytest.mark.parametrize(
    "table,pollutant,field,value,model",
    [
        # CO12e 站点 1557 实测 579.619 / 608.740 是 mL/min 面板读数（=34.8/36.5 L/h）
        ("RF_W_GASEOUSCHECK_CO", "CO", "CYLLCHECKVALUE", "579.619", "CO12e"),
        ("RF_W_GASEOUSCHECK_CO", "CO", "CYLLCHECKVALUE", "608.740", "CO12e"),
        ("RF_W_GASEOUSCHECK_SO2", "SO2", "CYLLCHECKVALUE", "766.67", "AF22e"),
    ],
)
def test_esa_new_flow_range_also_rescues_ml_per_min_reading(table, pollutant, field, value, model):
    """L/h 规格下无单位读数还有 mL/min 读法：落到 5～90 L/h 的同样只出单位歧义诊断。"""

    issues = _check(table, pollutant, field, value, model=model)
    assert "RF_RANGE_OUT_OF_SPEC" not in _rule_ids(issues)
    ambiguous = next(issue for issue in issues if issue.rule_id == "RF_RANGE_UNIT_AMBIGUOUS_FLOW")
    evidence = json.loads(ambiguous.evidence)
    readings = evidence["fields"][0]["readings"]
    assert readings["alternative_unit"] == "ml/min"
    assert readings["alternative_value"] == pytest.approx(float(value) / 1000.0 * 60.0, rel=1e-3)


def test_esa_new_flow_range_with_explicit_unit_is_not_rescued():
    """带单位的 222.9 L/h 是明确越界，不能被单位歧义救援吞掉。"""

    issues = _check("RF_W_GASEOUSCHECK_CO", "CO", "CYLLCHECKVALUE", "222.9l/h", model="CO12e")
    assert "RF_RANGE_OUT_OF_SPEC" in _rule_ids(issues)
    assert "RF_RANGE_UNIT_AMBIGUOUS_FLOW" not in _rule_ids(issues)
