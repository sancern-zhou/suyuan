"""Configuration loading for operations work order audit."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

from app.services.ops_audit.rule_taxonomy import normalize_catalog_rule


CONFIG_DIR = Path(__file__).resolve().parent / "configs"

DEFAULT_LOW_VALUE_REMARKS = {
    "/",
    "-",
    "正常",
    "无异常",
    "已完成",
    "完成",
    "无",
    "任务检查单",
    "计划任务单",
    "创建工单",
    "清洗",
    "检查",
    "合格",
}

DEFAULT_BRAND_ALIASES = {
    "API": {"API"},
    "THERMO": {"THERMO", "TE", "热电"},
}

DEFAULT_AUDIT_HISTORY_PROFILES = {
    "history_limit": 500,
    "recent_per_device_limit": 5,
    "history_rf_tables": [
        "RF_HY_O3VALUEPASS",
        "RF_Q_GASEOUSMULTIPOINT_CO",
        "RF_Q_GASEOUSMULTIPOINT_NO2",
        "RF_Q_GASEOUSMULTIPOINT_O3",
        "RF_Q_GASEOUSMULTIPOINT_SO2",
    ],
    "history_match_fields": {
        "RF_HY_O3VALUEPASS": ["AVALUE"],
        "RF_Q_GASEOUSMULTIPOINT_CO": ["DEVICECODE"],
        "RF_Q_GASEOUSMULTIPOINT_NO2": ["DEVICECODE"],
        "RF_Q_GASEOUSMULTIPOINT_O3": ["DEVICECODE"],
        "RF_Q_GASEOUSMULTIPOINT_SO2": ["DEVICECODE"],
    },
}

DEFAULT_ATTACHMENT_REQUIREMENTS = {
    "global_keywords": {
        "report": ["报告", "记录", "检查单", "维护单", "report"],
        "certificate": ["证书", "检定", "校准证", "certificate", "cert"],
        "curve": ["曲线", "线性", "多点", "curve"],
        "photo": ["照片", "图片", "现场", "水印", "jpg", "jpeg", "png", "image", "photo"],
    },
    "photo_extensions": [".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp", ".heic"],
    "requirements": [
        {
            "id": "MONTH_FLOW_CHECK_REPORT",
            "name": "月流量检查报告",
            "enabled": True,
            "order_types": ["Check", "SupCheck"],
            "maintenance_types": ["Month"],
            "rf_tables": ["RF_M_GASEOUSFLOWCHECK", "RF_Q_GaseousFlowCheck"],
            "required_types": ["report"],
            "severity": "高",
            "suggestion": "补充月流量检查报告或可追溯记录附件。",
        },
        {
            "id": "TWOWEEK_PM_FLOW_CHECK_REPORT",
            "name": "两周颗粒物流量检查报告",
            "enabled": True,
            "order_types": ["Check", "SupCheck"],
            "maintenance_types": ["TwoWeek"],
            "rf_tables": ["RF_TW_PmFlowCheck", "RF_TW_PmFlowCalibrate"],
            "required_types": ["report"],
            "severity": "高",
            "suggestion": "补充颗粒物流量检查报告或校准记录附件。",
        },
        {
            "id": "MULTIPOINT_CALIBRATION_CURVE",
            "name": "多点校准曲线图",
            "enabled": True,
            "order_types": ["Check", "SupCheck"],
            "maintenance_types": ["Quarter", "HalfYear", "Year"],
            "rf_tables": [
                "RF_Q_GASEOUSMULTIPOINT_CO",
                "RF_Q_GASEOUSMULTIPOINT_NO2",
                "RF_Q_GASEOUSMULTIPOINT_O3",
                "RF_Q_GASEOUSMULTIPOINT_SO2",
            ],
            "required_types": ["report"],
            "severity": "高",
            "suggestion": "补充多点校准报告附件。",
        },
        {
            "id": "O3_VALUE_PASS_REPORT",
            "name": "O3动态校准仪量值传递报告",
            "enabled": True,
            "order_types": ["Check", "SupCheck"],
            "maintenance_types": ["Quarter"],
            "rf_tables": ["RF_HY_O3VALUEPASS"],
            "required_types": ["report"],
            "severity": "高",
            "suggestion": "补充动态校准仪臭氧量值传递报告（含可追溯计算数据）。",
        },
        {
            "id": "PREVENTIVE_MAINTENANCE_REPORT",
            "name": "预防性维护报告",
            "enabled": True,
            "order_types": ["Maintain", "Check", "SupCheck"],
            "maintenance_types": ["Quarter", "HalfYear", "Year"],
            "rf_tables": ["RF_Y_PreventiveMaintenance"],
            "required_types": ["report", "photo"],
            "any_of_types": ["report", "photo"],
            "severity": "中",
            "suggestion": "补充预防性维护报告或现场照片附件。",
        },
    ],
}

DEFAULT_AUDIT_WINDOW = {
    "audit_window": {
        # 业务口径：周一审核上上周完整自然周（周一至周日）创建的工单，不限完成状态
        # （Finish/Doing/Wait，不含作废单），不约束完成时间；滞后完成的工单由后续
        # 运行时点按创建窗口自然补齐覆盖。
        # merge_month_end：完整周为当月最后一个完整周、当月剩余日期不足一个完整周
        # 时，窗口扩展到月末一次审完；下一轮只承接跨月周中属于新月份的日期。
        "anchor_weekday": "Monday",
        "created_start_offset_days": 14,
        "created_end_offset_days": 7,
        "merge_month_end": True,
        "finish_start_offset_days": None,
        "finish_end_offset_days": None,
        "require_finished_in_window": False,
        "order_statuses": ["Finish", "Doing", "Wait"],
        "timezone": "Asia/Shanghai",
        "include_auto_finish_risk": True,
    }
}

DEFAULT_RF_NUMERIC_PROFILES = {
    "unit_whitelist": ["ppm", "ug/m3", "mg/m3", "ml/min", "L/min", "mmHg", "%", "HZ", "℃"],
    "formula_definitions": [
        {
            "id": "RF_Q_GASEOUSMULTIPOINT_LINEARITY",
            "name": "多点校准线性指标",
            "fields": ["XL", "JU", "XGXS"],
            "description": "斜率、截距和相关系数应完整填报。",
        }
    ],
    "brand_ranges": {},
}

DEFAULT_SCORING_CONFIG = {
    "severity_penalty": {"高": 18, "中": 8, "低": 3},
    "common_pattern_min_affected_orders": 20,
    "common_pattern_order_ratio": 0.25,
    "common_pattern_eligible_rules": [
        "RF_AUDITOR_EMPTY",
        "RF_ENV_TEMP_HUMIDITY_EMPTY",
        "RF_PERSONNEL_VEHICLE_FORMAT_LOW_VALUE",
    ],
    "hard_error_rules": [
        "RF_STATION_MISMATCH",
        "RF_TW_POLLUTANT_MISMATCH",
        "RF_Q_MULTIPOINT_METRIC_EMPTY",
        "RF_MULTIPOINT_RANGE_INVALID",
        "RF_MULTIPOINT_LINEARITY_OUT_OF_RANGE",
        "RF_MULTIPOINT_INTERCEPT_OUT_OF_RANGE",
        "RF_CALIBRATION_DATE_EXPIRED",
        "RF_CALIBRATION_DATE_SHOULD_BE_EMPTY",
        "RF_CALIBRATION_INTERVAL_TOO_LONG",
        "RF_REFERENCE_FLOWMETER_CERT_DATE_MISMATCH",
        "RF_ENUM_VALUE_INVALID",
        "RF_POLLUTANT_TYPE_MISMATCH",
        "RF_Q_PENDING_NO_REMARK",
        "RF_ABNORMAL_VALUE_NO_REMARK",
        "RF_RANGE_VALUE_MISSING",
        "RF_RANGE_BY_GAS_TYPE_MISMATCH",
        "RF_RANGE_OUT_OF_SPEC",
        "RF_Q_GASEOUS_FLOW_ENV_HUMIDITY_OUT_OF_RANGE",
        "RF_UNIT_MISMATCH",
        "RF_VALUE_FORMULA_MISMATCH",
        "RF_FIELD_POSITION_SUSPECT",
        "RF_O3_VALUE_PASS_FLOW_VALUE_MISSING",
        "RF_O3_VALUE_PASS_FIELD_POSITION_SUSPECT",
        "RF_O3_TRANSFER_RESULT_INVALID",
        "ATTACHMENT_REQUIRED_MISSING",
        "ATTACHMENT_O3_VALUE_PASS_XLS_VALUE_MISMATCH",
        "SUP_FORMULA_RECALC",
        "SUP_RANGE_OUT_OF_SPEC",
        "SUP_REQUIRED_VALUE_EMPTY",
        "SUP_DATE_REASONABLENESS",
        "SUP_ATTACHMENT_REQUIRED_MISSING",
        "SUP_ATTACHMENT_ITEM_MATCH",
    ],
    "critical_hard_error_rules": [
        "RF_STATION_MISMATCH",
        "RF_TW_POLLUTANT_MISMATCH",
        "RF_Q_MULTIPOINT_METRIC_EMPTY",
        "RF_MULTIPOINT_RANGE_INVALID",
        "RF_MULTIPOINT_LINEARITY_OUT_OF_RANGE",
        "RF_MULTIPOINT_INTERCEPT_OUT_OF_RANGE",
        "RF_CALIBRATION_DATE_EXPIRED",
        "RF_CALIBRATION_DATE_SHOULD_BE_EMPTY",
        "RF_CALIBRATION_INTERVAL_TOO_LONG",
        "RF_REFERENCE_FLOWMETER_CERT_DATE_MISMATCH",
        "RF_ENUM_VALUE_INVALID",
        "RF_POLLUTANT_TYPE_MISMATCH",
        "RF_Q_PENDING_NO_REMARK",
        "RF_ABNORMAL_VALUE_NO_REMARK",
        "RF_UNIT_MISMATCH",
        "RF_VALUE_FORMULA_MISMATCH",
        "RF_FIELD_POSITION_SUSPECT",
        "RF_Q_GASEOUS_FLOW_ENV_HUMIDITY_OUT_OF_RANGE",
        "RF_O3_VALUE_PASS_FLOW_VALUE_MISSING",
        "RF_O3_VALUE_PASS_FIELD_POSITION_SUSPECT",
        "RF_O3_TRANSFER_RESULT_INVALID",
        "RF_RANGE_BY_GAS_TYPE_MISMATCH",
        "ATTACHMENT_REQUIRED_MISSING",
        "ATTACHMENT_O3_VALUE_PASS_XLS_VALUE_MISMATCH",
        "SUP_FORMULA_RECALC",
        "SUP_REQUIRED_VALUE_EMPTY",
        "SUP_DATE_REASONABLENESS",
        "SUP_ATTACHMENT_REQUIRED_MISSING",
    ],
}

DEFAULT_RULE_CATALOG = [
    {
        "rule_id": "RF_CHECK_TIME_OUTSIDE_RANGE",
        "name": "RF 表单检查时间不在开始结束时间内",
        "category": "时间合理性",
        "default_severity": "高",
        "scope": "RF_*",
        "rationale": "检查时间应落在表单记录的开始时间与结束时间之间。",
    },
    {
        "rule_id": "RF_CALIBRATION_INTERVAL_TOO_LONG",
        "name": "RF 表单校准周期超过两年",
        "category": "时间合理性",
        "default_severity": "高",
        "scope": "RF_Q_GaseousFlowCheck/RF_TW_PmFlowCheck/RF_TW_PmFlowCalibrate/RF_Q_GASEOUSMULTIPOINT_*",
        "rationale": "同一校准对象的下次校准日期应在上次校准日期两年内，超过两年表示校准周期过长或日期填报错误。",
    },
    {
        "rule_id": "RF_CALIBRATION_DATE_SHOULD_BE_EMPTY",
        "name": "RF 表单校准有效期应为空",
        "category": "填报规范性",
        "default_severity": "高",
        "scope": "RF_Q_GASEOUSMULTIPOINT_O3",
        "rationale": "臭氧多点校准无标气瓶时，标气有效期字段应不填，不再要求备注说明臭氧传递浓度有效期。",
    },
    {
        "rule_id": "RF_Q_GASEOUS_FLOW_ENV_HUMIDITY_OUT_OF_RANGE",
        "name": "季度气体流量检查室内湿度超范围",
        "category": "表单结果合理性",
        "default_severity": "高",
        "scope": "RF_Q_GaseousFlowCheck",
        "rationale": "季度气体流量检查作业环境湿度应在0-80%范围内，超出范围会影响MFC流量检查条件。",
    },
    {
        "rule_id": "RF_O3_VALUE_PASS_FLOW_VALUE_MISSING",
        "name": "O3量值传递传递流量未填写",
        "category": "表单完整性",
        "default_severity": "高",
        "scope": "RF_HY_O3VALUEPASS",
        "rationale": "O3量值传递表中已填写同组目标/工作浓度等信息时，传递流量字段应同步填写。",
    },
    {
        "rule_id": "RF_O3_VALUE_PASS_FIELD_POSITION_SUSPECT",
        "name": "O3量值传递字段内容疑似错位",
        "category": "表单数值逻辑",
        "default_severity": "高",
        "scope": "RF_HY_O3VALUEPASS",
        "rationale": "O3量值传递流量字段出现日期、设备型号或编号等非流量内容时，说明表单字段疑似错位。",
    },
    {
        "rule_id": "RF_O3_TRANSFER_RESULT_INVALID",
        "name": "O3量值传递结果不符合要求",
        "category": "表单结果合理性",
        "default_severity": "高",
        "scope": "RF_HY_O3VALUEPASS",
        "rationale": "O3量值传递应至少形成3个有效传递点，各点相对偏差应控制在±2%以内。",
    },
    {
        "rule_id": "RF_RANGE_VALUE_MISSING",
        "name": "RF 表单应检项目检查值为空",
        "category": "表单完整性",
        "default_severity": "高",
        "scope": "RF_W_GASEOUSCHECK_CO/RF_W_GASEOUSCHECK_NOX/RF_W_GASEOUSCHECK_O3/RF_W_GASEOUSCHECK_SO2/RF_W_PMCHECK",
        "rationale": "当前品牌要求检查的项目缺少检查值，无法判断仪器运行状态。",
    },
    {
        "rule_id": "RF_RANGE_BY_GAS_TYPE_MISMATCH",
        "name": "RF 表单气体类型与量程不匹配",
        "category": "一致性",
        "default_severity": "高",
        "scope": "RF_W_GASEOUSCHECK_*",
        "rationale": "表单气体类型应与量程配置匹配，否则量程审核失真。",
    },
    {
        "rule_id": "RF_ABNORMAL_VALUE_NO_REMARK",
        "name": "RF 表单异常说明缺失或无效",
        "category": "结果合理性",
        "default_severity": "中",
        "scope": "RF_*",
        "rationale": "检查值超限或关键值漏填时，备注应与当前异常相关且不与证据矛盾；原因、措施、结果仅作为完整度参考。",
    },
    {
        "rule_id": "RF_PM_SAMPLE_TUBE_TEMP_ABNORMAL",
        "name": "颗粒物采样管温度异常",
        "category": "表单结果合理性",
        "default_severity": "高",
        "scope": "RF_W_PMCHECK",
        "rationale": "采样管温度缺失、状态异常或超出合理范围属于独立异常事实，不应与说明有效性混为一条问题。",
    },
    {
        "rule_id": "RF_ABNORMAL_RESULT_FIELD",
        "name": "RF 表单状态字段显示异常",
        "category": "表单结果合理性",
        "default_severity": "高",
        "scope": "RF_*",
        "rationale": "状态或结果字段明确显示异常时，应独立记录异常事实，再单独审核相关说明是否有效。",
    },
    {
        "rule_id": "REMARK_SEMANTIC_INCOMPLETE",
        "name": "备注与当前审核点无有效关联",
        "category": "语义复核",
        "default_severity": "高",
        "scope": "working_orders/working_order_details/RF_*",
        "rationale": "备注应与当前审核点相关且不与证据矛盾；原因、措施、结果仅用于评价完整度，不作为有效性的强制三要素。",
    },
    {
        "rule_id": "ATTACHMENT_CERT_INCOMPLETE",
        "name": "证书只附封面或不完整",
        "category": "附件内容质量",
        "default_severity": "中",
        "scope": "attachments",
        "rationale": "证书附件应能看到完整正文、编号和有效性信息。",
    },
    {
        "rule_id": "ATTACHMENT_WATERMARK_INCOMPLETE",
        "name": "照片水印时间缺日期",
        "category": "附件内容质量",
        "default_severity": "中",
        "scope": "attachments",
        "rationale": "现场照片应尽量带有包含日期的水印信息。",
    },
    {
        "rule_id": "ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH",
        "name": "颗粒物温度压力照片读数与表单值不一致",
        "category": "附件读数一致性",
        "default_severity": "高",
        "scope": "RF_Q_PMPRESSURE/温度压力校准照片",
        "rationale": "通过多模态识别读取颗粒物温度、压力校准照片中的仪器显示值和标准值，并与表单 PM10/PM25 温度、气压字段比对。",
    },
    {
        "rule_id": "ATTACHMENT_O3_VALUE_PASS_XLS_VALUE_MISMATCH",
        "name": "O3 量值传递 XLS 附件数据与表单不一致",
        "category": "附件读数一致性",
        "default_severity": "高",
        "scope": "RF_HY_O3VALUEPASS/WO_COMMONFILE",
        "rationale": "O3量值传递表的斜率、截距、改变率、传递日期、公式和有效期应与XLS附件按标签提取的值一致；上级标准型号、设备号和序列号不纳入此项比对。",
    },
    {
        "rule_id": "ATTACHMENT_O3_VALUE_PASS_XLS_MISSING_REVIEW",
        "name": "O3量值传递缺少XLS计算附件待复核",
        "category": "附件证据复核",
        "default_severity": "中",
        "scope": "RF_HY_O3VALUEPASS/WO_COMMONFILE",
        "rationale": "缺少XLS/XLSX时无法确定复核当前传递斜率和上级标准身份，只进入人工复核，不直接判定数值错误。",
    },
    {
        "rule_id": "ATTACHMENT_O3_VALUE_PASS_XLS_VALUE_MISSING_REVIEW",
        "name": "O3量值传递XLS附件缺值待复核",
        "category": "附件证据复核",
        "default_severity": "中",
        "scope": "RF_HY_O3VALUEPASS/WO_COMMONFILE",
        "rationale": "XLS附件对应单元格确无值时无法完成自动比对，只进入人工复核，不直接判定数值错误。",
    },
    {
        "rule_id": "RF_O3_UPPER_STANDARD_HISTORY_CONFLICT_REVIEW",
        "name": "O3上级标准历史身份冲突待复核",
        "category": "跨工单证据复核",
        "default_severity": "中",
        "scope": "RF_HY_O3VALUEPASS/device_history",
        "rationale": "相同序列号、传递日期、公式和有效期的上级标准出现不同型号或设备号填法时，需要结合证书人工确认，不能按历史多数值自动判错。",
    },
    {
        "rule_id": "ATTACHMENT_O3_UPPER_FORMULA_UNPARSEABLE_REVIEW",
        "name": "O3传递公式无法解析待复核",
        "category": "附件证据复核",
        "default_severity": "中",
        "scope": "RF_HY_O3VALUEPASS/WO_COMMONFILE",
        "rationale": "传递公式文本无法解析出斜率和截距时无法进行数值比对，属于证据格式问题而非数值错误，转人工比对证书，不进入硬错误清单。",
    },
    {
        "rule_id": "RF_PM_TEMP_ERROR_MISMATCH",
        "name": "颗粒物温度误差复算不一致",
        "category": "表单数值逻辑",
        "default_severity": "高",
        "scope": "RF_Q_PMPRESSURE",
        "rationale": "颗粒物温度误差字段应按仪器显示值减标准值复算得到，填报不一致说明读数或误差位置可能错误。",
    },
    {
        "rule_id": "RF_PM_PRESSURE_ERROR_OUT_OF_RANGE",
        "name": "颗粒物气压误差超出±1kPa",
        "category": "表单结果合理性",
        "default_severity": "高",
        "scope": "RF_Q_PMPRESSURE",
        "rationale": "颗粒物气压误差应小于±1kPa；表单按 hPa 填写时等价为小于±10hPa，超出范围时应复测、校准或补充异常处置说明。",
    },
    {
        "rule_id": "RF_PM_TEMP_ERROR_OUT_OF_RANGE",
        "name": "颗粒物温度误差超出±2℃",
        "category": "表单结果合理性",
        "default_severity": "高",
        "scope": "RF_Q_PMPRESSURE",
        "rationale": "颗粒物温度误差应小于±2℃，超出范围时应复测、校准或补充异常处置说明。",
    },
    {
        "rule_id": "RF_PM_TEMP_PRESSURE_ERROR_UNRECALCULABLE",
        "name": "颗粒物温度/气压误差无法复算",
        "category": "表单完整性",
        "default_severity": "中",
        "scope": "RF_Q_PMPRESSURE",
        "rationale": "仪器显示值、标准值或误差字段缺失/不可解析时，无法复核误差公式和阈值是否符合要求。",
    },
    {
        "rule_id": "REPORT_TOC_NOT_UPDATED",
        "name": "报告目录未更新",
        "category": "附件内容质量",
        "default_severity": "中",
        "scope": "attachments",
        "rationale": "报告目录应与正文页码保持一致。",
    },
    {
        "rule_id": "RF_RANGE_OUT_OF_SPEC",
        "name": "RF 表单检查值超出品牌正常范围",
        "category": "表单结果合理性",
        "default_severity": "高",
        "scope": "RF_W_GASEOUSCHECK_CO/RF_W_GASEOUSCHECK_NOX/RF_W_GASEOUSCHECK_O3/RF_W_GASEOUSCHECK_SO2/RF_W_PMCHECK",
        "rationale": "检查值超出对应品牌正常范围，需核对单位、复测或补充异常处理记录。",
    },
    {
        "rule_id": "RF_RANGE_UNIT_MISMATCH",
        "name": "RF 表单检查值单位与品牌正常范围单位不一致",
        "category": "一致性",
        "default_severity": "中",
        "scope": "RF_W_GASEOUSCHECK_CO/RF_W_GASEOUSCHECK_NOX/RF_W_GASEOUSCHECK_O3/RF_W_GASEOUSCHECK_SO2/RF_W_PMCHECK",
        "rationale": "检查值单位与配置范围单位不可换算时，不进行数值超限判断，应提示单位不一致、无法比对。",
    },
    {
        "rule_id": "RF_RANGE_UNIT_AMBIGUOUS_FLOW",
        "name": "RF 表单流量检查值单位歧义",
        "category": "一致性",
        "default_severity": "低",
        "scope": "RF_W_GASEOUSCHECK_CO/RF_W_GASEOUSCHECK_NOX/RF_W_GASEOUSCHECK_O3/RF_W_GASEOUSCHECK_SO2",
        "rationale": "无单位流量读数按档案单位越界、按另一流量单位读法在范围内时无法判定，仅作技术诊断，不计入工单问题。",
    },
    {
        "rule_id": "RF_RANGE_NUMBER_FORMAT_AMBIGUOUS",
        "name": "RF 表单检查值数值写法歧义",
        "category": "一致性",
        "default_severity": "低",
        "scope": "RF_W_GASEOUSCHECK_CO/RF_W_GASEOUSCHECK_NOX/RF_W_GASEOUSCHECK_O3/RF_W_GASEOUSCHECK_SO2/RF_W_PMCHECK",
        "rationale": "带逗号的检查值按首段数字读越界、按小数逗号或千分位读法在范围内时无法判定，仅作技术诊断，不计入工单问题。",
    },
    {
        "rule_id": "ATTACHMENT_MULTIPOINT_GRADIENT_REVIEW",
        "name": "多点校准曲线梯度与表单浓度待复核",
        "category": "附件内容质量",
        "default_severity": "中",
        "scope": "RF_Q_GASEOUSMULTIPOINT_*/多点曲线图片",
        "rationale": "多点曲线应呈现与RF表单校准浓度点一致的明显梯度；疑似不一致和资料不足均需附图人工确认。",
    },
    {
        "rule_id": "SUP_FORMULA_RECALC",
        "name": "组分站表单公式列复算不一致",
        "category": "表单数值逻辑",
        "default_severity": "高",
        "scope": "sup_rf_common（按 ruleitemtag 档案）",
        "rationale": "档案标注公式列（如 PANs 设定误差）可由输入列复算，填写值与复算值超容差说明填报错误。",
    },
    {
        "rule_id": "SUP_RANGE_OUT_OF_SPEC",
        "name": "组分站表单数值超出档案标准范围",
        "category": "表单结果合理性",
        "default_severity": "高",
        "scope": "sup_rf_common（按 ruleitemtag 档案）",
        "rationale": "档案标注阈值列（如升温程序温度偏差 ±10%）超范围且无备注判失败；有备注降级为人工复核。",
    },
    {
        "rule_id": "SUP_REQUIRED_VALUE_EMPTY",
        "name": "组分站表单必填数值列为空",
        "category": "表单完整性",
        "default_severity": "高",
        "scope": "sup_rf_common（按 ruleitemtag 档案）",
        "rationale": "档案标注必填数值列空白影响结果判定；“/”配说明备注视为合理豁免，“/”无备注降级人工复核。",
    },
    {
        "rule_id": "SUP_DATE_REASONABLENESS",
        "name": "组分站表单日期异常",
        "category": "时间合理性",
        "default_severity": "高",
        "scope": "sup_rf_common（按 ruleitemtag 档案）",
        "rationale": "档案标注日期对（配制/校准日期→有效期）应落在标准周期档位且覆盖检查日期，异常日期说明填报或维护超期。",
    },
    {
        "rule_id": "SUP_CHECKDATE_OVERWRITTEN_BY_SAVE",
        "name": "组分站表单检查日期被保存动作覆盖",
        "category": "时间合理性",
        "default_severity": "中",
        "scope": "组分站表单（checkdate 由保存写入）",
        "rationale": "检查日期等于最后保存日期且晚于全部作业日期（校准/起止）时，说明后续编辑把检查日期冲成了保存日期，作业日期才是事实；该覆盖还会让周期及时性按 0 滞后通过。",
    },
    {
        "rule_id": "SUP_CYCLE_TIMELINESS",
        "name": "组分站周期表单填写不及时（表单侧口径）",
        "category": "时间合理性",
        "default_severity": "高",
        "scope": "sup_rf_common（按 ruleitemtag 档案）",
        "rationale": "质控计划数据源接入前，按检查日期距工单创建滞后、质控数据文件日期距检查日期超周期判定填写不及时。",
    },
    {
        "rule_id": "SUP_ATTACHMENT_REQUIRED_MISSING",
        "name": "组分站表单必需附件缺失",
        "category": "附件清单",
        "default_severity": "高",
        "scope": "sup_rf_common/wo_commonfile（typecode=ruleitemtag）",
        "rationale": "年度维护检定类应附报告/证书文档、周质控类应附数据文件，仅过程照片不满足归档要求。",
    },
    {
        "rule_id": "SUP_ATTACHMENT_ITEM_MATCH",
        "name": "组分站附件与表单监测项目不一致",
        "category": "附件一致性",
        "default_severity": "高",
        "scope": "sup_rf_common/wo_commonfile（typecode=ruleitemtag_监测项目）",
        "rationale": "附件类型码监测项目后缀应与表单 pollutanttype 一致，全部不符说明附件传错。",
    },
    {
        "rule_id": "SUP_ATTACHMENT_WATERMARK_STATION",
        "name": "组分站附件照片水印与站点不一致待核验",
        "category": "附件内容质量",
        "default_severity": "中",
        "scope": "sup_rf_common/wo_commonfile（Week_NMHCQC 试点，抽检+问题触发）",
        "rationale": "附件照片水印地点/坐标/时间与工单站点及检查日期比对不一致时进入人工核验，不直接判失败（博罗石下案例路径）。",
    },
    {
        "rule_id": "FORM_DATA_MISSING",
        "name": "工单无任何RF表单数据",
        "category": "数据覆盖",
        "default_severity": "中",
        "scope": "全部工单（整单无 rf_forms 记录时触发）",
        "rationale": "整单无表单数据时表单类规则全部零命中，若不显式标记会被误读为审核通过；触发说明运维漏填报或表单数据未同步/未纳入取数，需人工核实。",
    },
]

DEFAULT_RF_FIELD_PROFILES = {
    "temperature_fields": ["INDOORTEMPERATURE", "INDOORTEMP", "ROOMTEMPERATURE", "ROOMTEMP", "TEMPERATURE", "TEMP", "WD"],
    "humidity_fields": ["INDOORHUMIDITY", "INDOORHUMID", "ROOMHUMIDITY", "ROOMHUMID", "HUMIDITY", "HUMID", "SD"],
    "check_time_fields": ["CHECKTIME", "CHECKDATETIME", "CHECKDATE", "CALIBRATIONDATE"],
    "start_time_fields": ["STARTTIME", "STARTDATETIME", "BEGINTIME", "BEGIN_TIME"],
    "end_time_fields": ["ENDTIME", "ENDDATETIME", "FINISHTIME", "END_TIME"],
}

DEFAULT_SEMANTIC_REVIEW_PROFILES = {
    "thresholds": {
        "remark_complete": 0.75,
        "attachment_complete": 0.8,
        "photo_watermark": 0.75,
        "value_consistency": 0.8,
    },
    "remark_keywords": {
        "cause": ["原因", "由于", "因", "因为", "受", "故障", "异常", "停机", "损坏", "缺失", "误差"],
        "action": ["已", "进行了", "采取", "更换", "修复", "调整", "处理", "整改", "复测", "清洗"],
        "result": ["恢复", "正常", "合格", "完成", "通过", "无异常", "达标", "有效"],
    },
    "attachment_keywords": {
        "certificate_cover": ["封面", "首页", "目录", "证书编号", "certificate"],
        "report_toc": ["目录", "contents", "目录页", "报告目录"],
        "watermark": ["水印", "拍摄时间", "时间", "日期", "现场"],
    },
    "date_patterns": [
        r"\d{4}[-/年]\d{1,2}[-/月]\d{1,2}(?:日)?",
        r"\d{4}-\d{2}-\d{2}",
        r"\d{4}/\d{2}/\d{2}",
    ],
    "value_tolerance": 0.05,
    "min_ocr_text_length": 8,
    "flow_visual_enabled_rule_ids": [
        "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
        "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
        "ATTACHMENT_MULTIPOINT_GRADIENT_REVIEW",
        "ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW",
        "ATTACHMENT_O3_TRANSFER_SIX_POINT_REVIEW",
    ],
}

DEFAULT_RULE_REVIEW_STAGES = {
    "stages": {
        "semantic_remark": [
            "REMARK_SEMANTIC_INCOMPLETE",
            "RF_TW_REMARK_LOW_VALUE",
            "RF_Q_PENDING_NO_REMARK",
            "RF_ABNORMAL_VALUE_NO_REMARK",
        ],
        # 附件图片识别规则（读数比对 5 条 + 水印/日期 3 条）统一先经 LLM 语义复核再定稿；
        # manual_visual_review 规则本身只输出"待人工复核"，不经该阶段。
        # 必须排在 flow_visual 之前（review_stage_for_rule 按首个命中阶段返回）；
        # flow_visual 保留用于视觉证据强度门槛。
        "attachment_semantic_review": [
            "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
            "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH",
            "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
            "ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH",
            "ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH",
            "ATTACHMENT_FLOW_PHOTO_WATERMARK_TIME_MISMATCH",
            "ATTACHMENT_TW_CLEANING_PHOTO_TIME_OUTSIDE_MAINTENANCE",
            "ATTACHMENT_HY_STATION_PHOTO_DATE_OUTSIDE_MAINTENANCE",
        ],
        "flow_visual": [
            "ATTACHMENT_PM_FLOW_CALIBRATION_VALUE_MISMATCH",
            "ATTACHMENT_GAS_FLOW_DISPLAY_VALUE_MISMATCH",
            "ATTACHMENT_GAS_FLOW_MEASURED_VALUE_MISMATCH",
            "ATTACHMENT_PM_MEMBRANE_VALUE_MISMATCH",
            "ATTACHMENT_PM_TEMP_PRESSURE_VALUE_MISMATCH",
            "ATTACHMENT_FLOW_PHOTO_WATERMARK_TIME_MISMATCH",
            "ATTACHMENT_TW_CLEANING_PHOTO_TIME_OUTSIDE_MAINTENANCE",
            "ATTACHMENT_HY_STATION_PHOTO_DATE_OUTSIDE_MAINTENANCE",
        ],
        "manual_visual_review": [
            "ATTACHMENT_MULTIPOINT_GRADIENT_REVIEW",
            "ATTACHMENT_MULTIPOINT_WATERMARK_REVIEW",
            "ATTACHMENT_O3_TRANSFER_SIX_POINT_REVIEW",
            "SUP_ATTACHMENT_WATERMARK_STATION",
        ],
        "manual_evidence_review": [
            "ATTACHMENT_O3_VALUE_PASS_XLS_MISSING_REVIEW",
            "ATTACHMENT_O3_VALUE_PASS_XLS_VALUE_MISSING_REVIEW",
            "RF_O3_UPPER_STANDARD_HISTORY_CONFLICT_REVIEW",
            "ATTACHMENT_O3_UPPER_FORMULA_UNPARSEABLE_REVIEW",
        ],
        "technical_diagnostic": [
            "ATTACHMENT_FLOW_VISUAL_DIAGNOSTIC",
            "ATTACHMENT_XLS_READ_FAILED_DIAGNOSTIC",
            "RF_RANGE_UNIT_MISMATCH",
            "SUP_ATTACHMENT_WATERMARK_READ_FAILED",
            "FORM_DATA_MISSING",
            "RF_RANGE_UNIT_AMBIGUOUS_FLOW",
            "RF_RANGE_NUMBER_FORMAT_AMBIGUOUS",
        ],
        "future_ocr": [
            "ATTACHMENT_CERT_INCOMPLETE",
            "ATTACHMENT_CURVE_MISSING",
            "ATTACHMENT_WATERMARK_INCOMPLETE",
            "ATTACHMENT_VALUE_MISMATCH",
            "ATTACHMENT_REPORT_MISSING",
            "REPORT_TOC_NOT_UPDATED",
        ],
        "excluded": [
            "MAIN_REQUIRED",
            "MAIN_STATUS",
            "MAIN_WORKFLOW_STATUS",
            "MAIN_TIME_ORDER",
            "MAIN_CONTENT_EMPTY",
            "MAIN_GENERIC_TITLE",
            "MAIN_DEVICE_EMPTY",
            "RF_AUDITOR_EMPTY",
            "RF_REVIEW_EMPTY",
        ],
    },
    "default_stage": "deterministic",
}


def load_yaml_config(name: str, default: Any) -> Any:
    path = CONFIG_DIR / name
    if not path.exists():
        return deepcopy(default)
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if loaded is None:
        return deepcopy(default)
    return loaded


def _as_set_map(values: dict[str, list[str] | set[str]]) -> dict[str, set[str]]:
    return {str(key): {str(item) for item in items} for key, items in values.items()}


def load_low_value_remarks() -> set[str]:
    return {str(item) for item in load_yaml_config("business_calibration.yaml", {}).get("low_value_remarks", DEFAULT_LOW_VALUE_REMARKS)}


DEFAULT_NO_DEVICE_CLEAR_SITUATION_EXACT = (
    "无", "暂无", "不适用", "无设备", "无此设备", "无该设备", "无对应设备", "无此项设备",
    "无此仪器", "未配置", "未安装", "无能见度", "无能见度设备", "无能见度仪", "无能见度仪器",
)
DEFAULT_NO_DEVICE_CLEAR_SITUATION_CONTAINS = ("无", "没有", "无需", "未配备", "未安装", "未配置", "未设")
DEFAULT_NO_DEVICE_FAULT_MARKERS = (
    "故障", "异常", "失败", "损坏", "遗留", "报修", "维修", "更换", "待处理", "无法",
)


def load_no_device_clear_situations() -> tuple[set[str], tuple[str, ...], tuple[str, ...]]:
    """「其他设备」检查项说明字段的"明确无此设备"口径。

    exact：整句等价"无此设备"；contains：包含即按无设备理解，但句子同时含
    fault_markers 时不适用（如"故障，历史交接遗留"是真问题，交语义复核）。
    """
    loaded = load_yaml_config("business_calibration.yaml", {})
    exact = {str(item).strip() for item in loaded.get("no_device_clear_situation_exact", DEFAULT_NO_DEVICE_CLEAR_SITUATION_EXACT) if str(item).strip()}
    contains = tuple(str(item).strip() for item in loaded.get("no_device_clear_situation_contains", DEFAULT_NO_DEVICE_CLEAR_SITUATION_CONTAINS) if str(item).strip())
    fault = tuple(str(item).strip() for item in loaded.get("no_device_fault_markers", DEFAULT_NO_DEVICE_FAULT_MARKERS) if str(item).strip())
    return exact, contains, fault


DEFAULT_PM_TUBE_TEMP_EXCLUDED_MODEL_PATTERNS = ("1020",)


def load_pm_sample_tube_temp_excluded_model_patterns() -> tuple[str, ...]:
    """PM 采样管温度检查按 DEVICEMODEL 归一化包含匹配排除的型号片段。"""
    loaded = load_yaml_config("business_calibration.yaml", {})
    patterns = loaded.get("pm_sample_tube_temp_excluded_model_patterns", DEFAULT_PM_TUBE_TEMP_EXCLUDED_MODEL_PATTERNS)
    return tuple(str(item).strip().lower() for item in patterns if str(item).strip())


def load_brand_aliases() -> dict[str, set[str]]:
    loaded = load_yaml_config("audit_history_profiles.yaml", {}).get("brand_aliases", DEFAULT_BRAND_ALIASES)
    return _as_set_map(loaded)


def load_audit_history_profiles() -> dict[str, Any]:
    loaded = load_yaml_config("audit_history_profiles.yaml", {})
    profiles = deepcopy(DEFAULT_AUDIT_HISTORY_PROFILES)
    profiles.update(loaded.get("audit_history", {}))
    return profiles


def load_attachment_requirements() -> dict[str, Any]:
    loaded = load_yaml_config("attachment_requirements.yaml", {})
    requirements = deepcopy(DEFAULT_ATTACHMENT_REQUIREMENTS)
    requirements.update(loaded or {})
    return requirements


def load_audit_window_config() -> dict[str, Any]:
    loaded = load_yaml_config("audit_window.yaml", DEFAULT_AUDIT_WINDOW)
    merged = deepcopy(DEFAULT_AUDIT_WINDOW)
    merged.update(loaded or {})
    return merged


def load_rule_catalog() -> list[dict[str, Any]]:
    loaded = load_yaml_config("rule_catalog.yaml", {"rules": DEFAULT_RULE_CATALOG})
    return [normalize_catalog_rule(rule) for rule in list(loaded.get("rules", DEFAULT_RULE_CATALOG))]


def load_scoring_config() -> dict[str, Any]:
    loaded = load_yaml_config("business_calibration.yaml", {})
    scoring = deepcopy(DEFAULT_SCORING_CONFIG)
    scoring.update(loaded.get("scoring", {}))
    return scoring


def load_rf_field_profiles() -> dict[str, Any]:
    loaded = load_yaml_config("rf_field_profiles.yaml", DEFAULT_RF_FIELD_PROFILES)
    return loaded or deepcopy(DEFAULT_RF_FIELD_PROFILES)


def load_rf_range_profiles() -> dict[str, Any]:
    """Load RF range check profiles for value validation."""
    return load_yaml_config("rf_range_profiles.yaml", {})


def load_rf_numeric_profiles() -> dict[str, Any]:
    """Load numeric range and formula profiles for RF checks."""
    loaded = load_yaml_config("rf_numeric_profiles.yaml", DEFAULT_RF_NUMERIC_PROFILES)
    merged = deepcopy(DEFAULT_RF_NUMERIC_PROFILES)
    merged.update(loaded or {})
    return merged


def load_rf_enum_profiles() -> dict[str, Any]:
    """Load RF enum and boolean value profiles."""
    return load_yaml_config("rf_enum_profiles.yaml", {"profiles": []})


SUP_FORM_PROFILES_DEFAULTS = {
    "defaults": {
        "attachment_exemption_keywords": ["无需送检", "无需检定", "不适用", "无此项", "未配置", "停运"],
        "attachment_classes": {
            "report": {
                "extensions": [".pdf", ".doc", ".docx", ".rtf"],
                "filename_keywords": ["报告", "检定证书", "校准证书", "证书", "report"],
            },
            "data_file": {
                "extensions": [".xls", ".xlsx", ".csv", ".doc", ".docx", ".pdf"],
                "filename_keywords": ["质控", "数据", "记录表"],
            },
        },
    },
    "form_profiles": {},
}


def load_sup_form_profiles() -> dict[str, Any]:
    """Load per-ruleitemtag profiles for sup_rf_common form audits (phase 2)."""

    loaded = load_yaml_config("sup_form_profiles.yaml", SUP_FORM_PROFILES_DEFAULTS)
    merged = deepcopy(SUP_FORM_PROFILES_DEFAULTS)
    merged.update(loaded or {})
    return merged


def load_semantic_review_profiles() -> dict[str, Any]:
    """Load semantic and visual review configuration."""
    loaded = load_yaml_config("semantic_review.yaml", DEFAULT_SEMANTIC_REVIEW_PROFILES)
    merged = deepcopy(DEFAULT_SEMANTIC_REVIEW_PROFILES)
    merged.update(loaded or {})
    return merged


def load_semantic_review_config() -> dict[str, Any]:
    """Load semantic review configuration.

    Kept as a compatibility alias for callers that import the config-level name.
    """
    return load_semantic_review_profiles()


def load_rule_review_stages() -> dict[str, Any]:
    """Load rule-to-review-stage configuration."""
    loaded = load_yaml_config("rule_review_stages.yaml", DEFAULT_RULE_REVIEW_STAGES)
    merged = deepcopy(DEFAULT_RULE_REVIEW_STAGES)
    merged.update(loaded or {})
    stages = deepcopy(DEFAULT_RULE_REVIEW_STAGES["stages"])
    stages.update((loaded or {}).get("stages", {}))
    merged["stages"] = stages
    return merged


def rules_for_review_stage(stage: str) -> set[str]:
    """Return rules assigned to a review stage."""
    stages = load_rule_review_stages().get("stages", {})
    return {str(rule_id) for rule_id in stages.get(stage, [])}


def review_stage_for_rule(rule_id: str | None) -> str:
    """Return the configured review stage for a rule."""
    rule = str(rule_id or "")
    config = load_rule_review_stages()
    for stage, rules in config.get("stages", {}).items():
        if rule in {str(item) for item in rules}:
            return str(stage)
    return str(config.get("default_stage") or "deterministic")
