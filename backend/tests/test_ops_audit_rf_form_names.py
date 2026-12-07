from app.services.ops_audit.rf_form_names import rf_form_display_name


def test_environment_humidity_form_has_chinese_display_name():
    assert rf_form_display_name("RF_HY_EnvironmentHumidity") == "环境湿度校准记录表（半年）"

# 2026-12-07：组分站报告出现"RF表单（中文名称待配置）"——证据带的是物理表名
# （SUP_RF_NH3RESPONSETIMEINSPECTION），登记名是 RULEITEMTAG（CamelCase）。
# 大小写无关索引兜住常规表；NOy 族物理表名多一个 _NOy 后缀，需单独回落。


def test_sup_physical_table_resolves_to_registered_chinese_name():
    assert rf_form_display_name("SUP_RF_NH3RESPONSETIMEINSPECTION") == "NH3 响应时间检查记录"
    assert rf_form_display_name("SUP_RF_NH3DEVICEMULTIPOINT") == "NH3 设备多点校准记录"


def test_sup_noy_table_strips_suffix_before_lookup():
    """物理表名 Sup_RF_DeviceMultipoint_NOy 的 RULEITEMTAG 是 Sup_RF_DeviceMultipoint。"""

    assert rf_form_display_name("SUP_RF_DEVICEMULTIPOINT_NOY") == "设备多点校准记录（NOy 族）"
    assert rf_form_display_name("SUP_RF_INSTRUMENTDETECTIONLIMIT_NOY") == (
        "仪器检出限记录（NOy 族）"
    )


def test_unknown_table_keeps_pending_placeholder():
    assert rf_form_display_name("SUP_RF_NOT_A_REAL_TABLE") == "RF表单（中文名称待配置）"


def test_family_tables_have_names_instead_of_placeholder():
    """族表（物理表不带周期后缀、tag 带 _Week/_Month 等）也应有兜底中文名。"""

    for table in (
        "SUP_RF_MONITORINSPECTION",
        "SUP_RF_PM1MONITORINSPECTION",
        "SUP_RF_TURBIDIMETER",
        "SUP_RF_VISIBILITYMETER",
        "SUP_RF_N2OANALYZERINSPECTION",
        "SUP_RF_NH3ANALYZERINSPECTION",
        "SUP_RF_CO2ANALYZERINSPECTION",
    ):
        assert "待配置" not in rf_form_display_name(table), table
