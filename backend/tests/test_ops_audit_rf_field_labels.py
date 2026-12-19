"""RF 表单字段的中文名：标注页把原始列名显示成用户看得懂的名字。"""
import json
from pathlib import Path

from app.services.ops_audit import rf_field_labels
from app.services.ops_audit.rf_field_labels import build, field_label, form_field_labels

DATA = Path(rf_field_labels.__file__).with_name("rf_field_labels.json")


def test_table_label_then_shared_column():
    # 规则配置登记的字段名最具体。
    assert field_label("rf_w_gaseouscheck_nox", "PMTCheckValue") == "参考PMT信号"
    # 本表视图标签优先于公共列名（该表格的表单把 CREATEDATE 标为操作日期）。
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "CREATEDATE") == "操作日期"
    # 本表没有登记时用多表一致的公共列名（大小写无关）。
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "areaid") == "省市区"
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "AUDITORUSERID") == "审核人"
    assert field_label("RF_BCMONITORINSPECTION", "CREATEDATE") == "创建日期"
    # 没有登记的列不编造：返回空串，页面保留原名。
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "NOT_A_COLUMN") == ""
    assert field_label(None, "") == ""


def test_labels_shared_by_several_controls_do_not_name_a_column():
    # 映射文档里带 " / " 的视图标签是页面上同一行几个控件的标签合集（说不准对应哪一列）：
    # 不当列名，也不参与公共列名投票。
    assert field_label("RF_TW_PMFLOWCALIBRATE", "Prev_A") == ""
    assert field_label("RF_BCMONITORINSPECTION", "CAPREMARK") == ""
    assert "CAPREMARK" not in build()["columns"]
    # 视图里标签格紧邻绑定控件的列有了各自的标签（开始/结束时间不再共用一行标签）。
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "SDTTIME") == "开始时间"
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "EDTTIME") == "结束时间"
    assert build()["columns"]["EDTTIME"] == "结束时间"


def test_view_labels_shared_by_many_columns_of_a_table_are_headers():
    # 同一张表里多列共用的视图标签是表头（列标题或分节标题），说的是输入框在页面上的位置：
    # 季度气表的"零气"同时挂在流量值、设备型号、出厂编号、校准日期共 8 列上。
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "F_DeviceModel11") == ""
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "DF_QM_20") == ""
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "D_Ac2") == ""
    assert field_label("RF_TW_PMFLOWCHECK", "T_NEXTDATE") == ""
    # 只挂在一两列上的视图标签是该控件自己的标签；逐属性书写的实体注释不受影响。
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "CalculationMethod") == "加热方式"
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "REMARK") == "备注"
    assert field_label("RF_HY_O3VALUEPASS", "DELIVER1VALUE") == "传递用监测仪示值"


def test_form_labels_follow_the_key_prefix_and_keep_unregistered_keys_out():
    labels = form_field_labels({
        "RF_Q_GaseousFlowCheck.AREAID": "440200", "RF_Q_GaseousFlowCheck.CalibrateUserId": "u1",
        "maintenance_windows": ["a ~ b"], "CalculationMethod": "TE_25",
    }, "RF_Q_GASEOUSFLOWCHECK")
    assert labels == {"RF_Q_GaseousFlowCheck.AREAID": "省市区", "maintenance_windows": "维护时段",
                      "CalculationMethod": "加热方式", "RF_Q_GaseousFlowCheck.CalibrateUserId": "校准人员"}
    assert form_field_labels(None) == {}

def test_committed_dictionary_is_regenerated_from_its_sources():
    # 源文档或规则配置更新后要重新生成字典，否则线上显示名与源不一致。
    assert build() == json.loads(DATA.read_text(encoding="utf-8")), (
        "rf_field_labels.json 与来源不一致：cd backend && python -m app.services.ops_audit.rf_field_labels")
    data = json.loads(DATA.read_text(encoding="utf-8"))
    assert len(data["tables"]) > 60 and sum(len(row) for row in data["tables"].values()) > 2000
    assert data["columns"]["CREATEDATE"] == "创建日期"
    # 公共列名来自多数表一致的实体注释或单一视图标签，不带几个控件共用的标签合集。
    assert all(" / " not in label for label in data["columns"].values())
    assert all(" / " not in label for row in data["tables"].values() for label in row.values())
