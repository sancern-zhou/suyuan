"""RF 表单字段的中文名：标注页把原始列名显示成用户看得懂的名字。"""
import json
from pathlib import Path

from app.services.ops_audit import rf_field_labels
from app.services.ops_audit.rf_field_labels import build, field_label, form_field_labels

DATA = Path(rf_field_labels.__file__).with_name("rf_field_labels.json")


def test_table_label_then_shared_column_then_multi_binding_view_label():
    # 规则配置登记的字段名最具体。
    assert field_label("rf_w_gaseouscheck_nox", "PMTCheckValue") == "参考PMT信号"
    # 本表没有登记时用多表一致的公共列名（大小写无关）。
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "areaid") == "省市区"
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "AUDITORUSERID") == "审核人"
    # 同一列绑了多个控件的视图标签排在公共列名之后，但仍好于原名。
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "CREATEDATE") == "创建日期"
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "EDTTIME") == "操作日期 / 开始时间 / 结束时间"
    # 没有登记的列不编造：返回空串，页面保留原名。
    assert field_label("RF_Q_GASEOUSFLOWCHECK", "NOT_A_COLUMN") == ""
    assert field_label(None, "") == ""


def test_form_labels_follow_the_key_prefix_and_keep_unregistered_keys_out():
    labels = form_field_labels({
        "RF_Q_GaseousFlowCheck.AREAID": "440200", "RF_Q_GaseousFlowCheck.CalibrateUserId": "u1",
        "maintenance_windows": ["a ~ b"], "CalculationMethod": "TE_25",
    }, "RF_Q_GASEOUSFLOWCHECK")
    assert labels == {"RF_Q_GaseousFlowCheck.AREAID": "省市区", "maintenance_windows": "维护时段",
                      "CalculationMethod": "加热方式"}
    assert form_field_labels(None) == {}


def test_committed_dictionary_is_regenerated_from_its_sources():
    # 源文档或规则配置更新后要重新生成字典，否则线上显示名与源不一致。
    assert build() == json.loads(DATA.read_text(encoding="utf-8")), (
        "rf_field_labels.json 与来源不一致：cd backend && python -m app.services.ops_audit.rf_field_labels")
    data = json.loads(DATA.read_text(encoding="utf-8"))
    assert len(data["tables"]) > 60 and sum(len(row) for row in data["tables"].values()) > 2000
    assert data["columns"]["CREATEDATE"] == "创建日期"
