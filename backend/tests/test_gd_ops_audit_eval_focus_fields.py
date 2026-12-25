"""标注页"规则要比对的字段"：列与规则的比对分支同源，排在表单值最前且不被截掉。"""
from app.services.ops_audit.rules import attachment_ocr_rules
from app.tools.guangdong import ops_audit_eval_visual as visual

GAS_DISPLAY = visual.GAS_DISPLAY_RULE
GAS_MEASURED = visual.GAS_MEASURED_RULE


def _item(filename):
    return {"filename": filename, "source_path": f"http://example.test/{filename}", "types": ["photo"]}


def _task(table, form, filename):
    return {"task_type": "flow_visual", "order": {"WORKINGORDERCODE": "W1"},
            "forms": [(table, form)], "item": _item(filename)}


def _target(task, rule_id):
    return visual.Target(rule_id, task["forms"][0][0], "src", task["item"].get("filename"), None)


def _focus(task, rule_id):
    return visual.focus_form_fields(task, _target(task, rule_id))


def test_quarterly_gas_flow_focus_follows_the_photo_point_and_rule_role():
    form = {f"{prefix}_Valuve_{point}": "1" for prefix in ("DF", "RF") for point in visual.QUARTERLY_FLOW_POINTS}

    task = _task("RF_Q_GaseousFlowCheck", form, "8500示值.jpg")
    # 示值 = 仪器显示（DF）；说法取自规则问题里的用词，点位由规则自己的文件名解析给出。
    assert _focus(task, GAS_DISPLAY) == [("DF_Valuve_85", "示值流量 · 85% 点")]
    # 照片是示值照片，实测规则没有对应的点位：列出全部点位的实测列。
    assert _focus(task, GAS_MEASURED) == [(f"RF_Valuve_{point}", f"实测流量 · {point}% 点")
                                          for point in visual.QUARTERLY_FLOW_POINTS]

    task = _task("RF_Q_GaseousFlowCheck", form, "零气35%测值.jpg")
    assert _focus(task, GAS_MEASURED) == [("RF_Valuve_35", "实测流量 · 35% 点")]
    # 文件名里解析不出点位与角色（如压力照片）：两条规则各列出自己角色的全部点位。
    task = _task("RF_Q_GaseousFlowCheck", form, "压力.jpg")
    assert [name for name, _ in _focus(task, GAS_DISPLAY)] == [f"DF_Valuve_{point}" for point in visual.QUARTERLY_FLOW_POINTS]
    # 文件名没写角色（8500流量）：读数对示值、测值两个槽位比对，两条规则列的都是这两列。
    task = _task("RF_Q_GaseousFlowCheck", form, "8500流量.jpg")
    assert _focus(task, GAS_DISPLAY) == [("DF_Valuve_85", "示值流量 · 85% 点"), ("RF_Valuve_85", "实测流量 · 85% 点")]
    assert _focus(task, GAS_MEASURED) == [("DF_Valuve_85", "示值流量 · 85% 点"), ("RF_Valuve_85", "实测流量 · 85% 点")]
    # 角色明确、点位辨不出（实测8.5L）：与该角色的全部点位比对。
    task = _task("RF_Q_GaseousFlowCheck", form, "实测8.5L.jpg")
    assert [name for name, _ in _focus(task, GAS_MEASURED)] == [f"RF_Valuve_{point}" for point in visual.QUARTERLY_FLOW_POINTS]


def test_monthly_gas_flow_focus_follows_allowed_gases_and_filename_pollutants():
    form = {"DEVICEBRAND": "THERMO", "DISPLAYVALUECO": "683", "MEASUREDVALUECO": "650",
            "DISPLAYVALUESO2": "500", "MEASUREDVALUESO2": "480"}

    task = _task("RF_M_GASEOUSFLOWCHECK", form, "CO测.jpg")
    # 字典里已有"CO测量值"这样的实体注释名：说法留空，由显示名补上。
    assert _focus(task, GAS_MEASURED) == [("MEASUREDVALUECO", "")]
    assert _focus(task, GAS_DISPLAY) == []

    task = _task("RF_M_GASEOUSFLOWCHECK", form, "流量检查.jpg")
    # 文件名没点明污染物、品牌对四种气体都在视觉范围内：四种气体的显示值（实测值）都会比对。
    assert _focus(task, GAS_DISPLAY) == [(f"DISPLAYVALUE{gas}", "") for gas in visual.MONTHLY_FLOW_GASES]
    assert _focus(task, GAS_MEASURED) == [(f"MEASUREDVALUE{gas}", "") for gas in visual.MONTHLY_FLOW_GASES]


def test_other_value_rules_list_the_fields_they_compare():
    form = {f"{stage}_{slot}": "1" for stage in ("Prev", "Next") for slot in "SAB"}
    task = _task("RF_TW_PmFlowCalibrate", form, "实测流量.jpg")
    assert _focus(task, visual.PM_FLOW_RULE) == [
        ("Prev_S", "校准前流量 · S"), ("Prev_A", "校准前流量 · A"), ("Prev_B", "校准前流量 · B"),
        ("Next_S", "校准后流量 · S"), ("Next_A", "校准后流量 · A"), ("Next_B", "校准后流量 · B")]

    form = {"PM25CHECKTEMP1VALUE": "0.806", "PM25CHECKTEMP2VALUE": "0.804", "PM25CHECKTEMP3VALUE": "0.2"}
    assert _focus(_task("RF_Q_PM25RUNSTATUSCHECK", form, "pm2.5膜片检查.jpg"), visual.PM_MEMBRANE_RULE) == [
        ("PM25CHECKTEMP1VALUE", ""), ("PM25CHECKTEMP2VALUE", "")]

    form = {f"PM10CHECK{metric}{slot}VALUE": "1" for metric in ("TEMP", "PRES") for slot in "12"}
    assert _focus(_task("RF_Q_PMPRESSURE", form, "PM10温度压力读数.jpg"), visual.PM_TEMP_PRESSURE_RULE) == [
        ("PM10CHECKTEMP1VALUE", ""), ("PM10CHECKTEMP2VALUE", ""),
        ("PM10CHECKPRES1VALUE", ""), ("PM10CHECKPRES2VALUE", "")]

    # 水印时间规则读检查日期与运维时分窗口；只列表单里填了的列。
    form = {"CHECKDATE": "2026-12-16", "CheckSdt": "2026-12-16 15:38", "CheckEdt": "2026-12-16 15:40", "OTHER": "x"}
    watermark = attachment_ocr_rules.FLOW_PHOTO_WATERMARK_TIME_RULE_ID
    assert _focus(_task("RF_Q_GaseousFlowCheck", form, "8500示值.jpg"), watermark) == [
        ("CHECKDATE", ""), ("CheckSdt", ""), ("CheckEdt", "")]
    # 季度气表的日期与窗口列（CREATEDATE / SdtTime / EdtTime）规则在读，这里同样要列：取的是规则里的同一份清单。
    form = {"CREATEDATE": "2026-12-10 00:00:00", "SdtTime": "2026-12-10 17:20:00", "EdtTime": "2026-12-10 17:50:00"}
    assert _focus(_task("RF_Q_GaseousFlowCheck", form, "8500示值.jpg"), watermark) == [
        ("SdtTime", ""), ("EdtTime", ""), ("CREATEDATE", "")]


def test_rules_that_compare_no_form_value_have_no_focus():
    task = _task("RF_HY_O3VALUEPASS", {"INITIALDENSITY": "400"}, "19%灯强显示值.jpg")
    assert _focus(task, "ATTACHMENT_O3_TRANSFER_SIX_POINT_REVIEW") == []
    # 多点校准、两周清洗等任务不按列比对：没有要比对的列。
    task = {"task_type": "multipoint_curve_visual", "forms": [("RF_Q_GASEOUSMULTIPOINT_CO", {"PPM": "2010"})], "item": {}}
    assert _focus(task, visual.MULTIPOINT_WATERMARK_RULE) == []


def test_form_values_put_focus_first_and_never_drop_it():
    # 字母序靠后、且排在第 40 位之后的列：以前被"前 40 列"的上限截掉，规则要比对的列恰恰是它们。
    form = {f"COL{index:02d}": str(index) for index in range(60)}
    form.update({"DF_Valuve_85": "8497", "RF_Valuve_85": ""})
    task = _task("RF_Q_GaseousFlowCheck", form, "8500示值.jpg")

    values = visual.target_form_values(task, _target(task, GAS_DISPLAY))

    keys = list(values)
    assert keys[0] == "RF_Q_GaseousFlowCheck.DF_Valuve_85"
    assert values[keys[0]] == "8497"
    # 其余列仍按字母序、最多 40 列，且不重复要比对的列。
    assert keys[1:] == [f"RF_Q_GaseousFlowCheck.COL{index:02d}" for index in range(40)]
    # 要比对的列没填也列出来：空着本身就是判断依据。
    measured = visual.target_form_values(task, _target(task, GAS_MEASURED))
    assert list(measured)[:6] == [f"RF_Q_GaseousFlowCheck.RF_Valuve_{point}" for point in visual.QUARTERLY_FLOW_POINTS]
    assert measured["RF_Q_GaseousFlowCheck.RF_Valuve_85"] is None


def test_focus_covers_every_field_the_real_rules_compare(monkeypatch):
    """用真实规则函数核对：规则拿来比对的每一列都在要比对的列里（规则改了分支，这里先失败）。"""
    captured: dict[str, set[str]] = {}

    def record(issues, rule_id, message, order, rf_table, item, result, comparisons):
        captured.setdefault(rule_id, set()).update(row["field"] for row in comparisons)

    monkeypatch.setattr(attachment_ocr_rules, "_add_visual_value_issue", record)
    monkeypatch.setattr(attachment_ocr_rules, "_enabled_flow_visual_rule_ids",
                        lambda: {rule for rules in attachment_ocr_rules.FLOW_VISUAL_RULES_BY_TABLE.values() for rule in rules})
    # 读数与表单值全都对不上：每条比对都会走到 _add_visual_value_issue，从而全部被记下。
    monkeypatch.setattr(attachment_ocr_rules, "extract_attachment_json", lambda *args, **kwargs: {"status": "success", "data": {
        "is_gas_flow_panel_photo": True, "is_flow_calibration_photo": True, "is_pm_membrane_photo": True,
        "is_pm_temp_pressure_photo": True,
        "display_values": {"85": 99999, "60": 99999, "35": 99999, "80": 99999, "50": 99999, "20": 99999,
                           "CO": 99999, "SO2": 99999, "NO2": 99999, "O3": 99999},
        "measured_values": {"85": 88888, "60": 88888, "35": 88888, "80": 88888, "50": 88888, "20": 88888,
                            "CO": 88888, "SO2": 88888, "NO2": 88888, "O3": 88888},
        "before_flow": 99999, "after_flow": 88888,
        "original_value": 99999, "check_value": 88888, "visible_values": [],
        "values": {gas: {f"{metric}_{role}": 99999 for metric in ("temperature", "pressure")
                         for role in ("display", "standard")} for gas in ("PM10", "PM25")},
    }})

    scenarios = [
        ("RF_Q_GaseousFlowCheck", {f"{prefix}_Valuve_{point}": "1" for prefix in ("DF", "RF")
                                   for point in visual.QUARTERLY_FLOW_POINTS}, "8500示值.jpg"),
        ("RF_Q_GaseousFlowCheck", {f"{prefix}_Valuve_{point}": "1" for prefix in ("DF", "RF")
                                   for point in visual.QUARTERLY_FLOW_POINTS}, "零气35%测值.jpg"),
        ("RF_Q_GaseousFlowCheck", {f"{prefix}_Valuve_{point}": "1" for prefix in ("DF", "RF")
                                   for point in visual.QUARTERLY_FLOW_POINTS}, "流量检查.jpg"),
        ("RF_Q_GaseousFlowCheck", {f"{prefix}_Valuve_{point}": "1" for prefix in ("DF", "RF")
                                   for point in visual.QUARTERLY_FLOW_POINTS}, "8500流量.jpg"),
        ("RF_M_GASEOUSFLOWCHECK", {"DEVICEBRAND": "THERMO", **{f"{kind}{gas}": "1" for kind in ("DISPLAYVALUE", "MEASUREDVALUE")
                                   for gas in visual.MONTHLY_FLOW_GASES}}, "CO测.jpg"),
        ("RF_M_GASEOUSFLOWCHECK", {"DEVICEBRAND": "THERMO", **{f"{kind}{gas}": "1" for kind in ("DISPLAYVALUE", "MEASUREDVALUE")
                                   for gas in visual.MONTHLY_FLOW_GASES}}, "流量检查.jpg"),
        ("RF_TW_PmFlowCalibrate", {f"{stage}_{slot}": "1" for stage in ("Prev", "Next") for slot in "SAB"}, "实测流量.jpg"),
        ("RF_TW_PmFlowCalibrate", {f"{stage}_{slot}": "1" for stage in ("Prev", "Next") for slot in "SAB"}, "校准后.jpg"),
        ("RF_Q_PM25RUNSTATUSCHECK", {f"PM25CHECKTEMP{slot}VALUE": "1" for slot in "123"}, "pm2.5膜片检查.jpg"),
        ("RF_Q_PMPRESSURE", {f"PM10CHECK{metric}{slot}VALUE": "1" for metric in ("TEMP", "PRES") for slot in "12"},
         "PM10温度压力读数.jpg"),
    ]
    compared_rules = set()
    for table, form, filename in scenarios:
        task = _task(table, form, filename)
        captured.clear()
        attachment_ocr_rules._check_flow_visual_values(task["order"], task["forms"], task["item"], [])
        for rule_id in attachment_ocr_rules.FLOW_VISUAL_RULES_BY_TABLE[table]:
            compared = captured.get(rule_id, set())
            if compared:
                compared_rules.add(rule_id)
            assert compared <= {name for name, _ in _focus(task, rule_id)}, (table, filename, rule_id, compared)
    # 五条按列比对的规则都实际比对了列：核对不是空转。
    assert compared_rules == {GAS_DISPLAY, GAS_MEASURED, visual.PM_FLOW_RULE, visual.PM_MEMBRANE_RULE,
                              visual.PM_TEMP_PRESSURE_RULE}
