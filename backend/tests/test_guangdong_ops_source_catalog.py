# -*- coding: utf-8 -*-
"""广东运维源库表单类型目录测试（2026-12-08 运维语义治理）。

源库事实用内存夹具模拟（不访问真实数据库）：字典表、通用宽表/计划表的 RuleItemTag 分布、
共用分表分布、带 RuleItemTag / FormType 列的表。覆盖：
  - describe_table 入参解析：物理表名归一、RuleItemTag、中文名（唯一命中直路由/多义列候选）、
    'forms'/'tables' 关键字、未知入参透传；
  - 表单路由：同名分表 / 按监测项目分表 / 通用宽表 / 周期计划 / 共用分表（RuleItemTag、FormType）；
  - 物理表 describe 增补：宽表压缩到模型侧可见、共用分表清单、同名表的计划表指引；
  - 目录加载失败显式上报且不静默降级；TTL 刷新与失败退避。
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Dict, List

import pytest

from app.tools.query.execute_sql_query.tool import OpsSQLContract
from app.tools.query.guangdong_ops_source_catalog import OpsSourceCatalog

TAG = "Sup_RF_HY_NMHCMaintenanceRecord"
TAG_FILTER = f"RuleItemTag='{TAG}'"

GUIDES: Dict[str, str] = {
    "working_orders": "运维工单主表（视图）",
    "rf_q_stationdeviceclean": "站点设备清洁记录表（季度）",
    "rf_w_gaseouscheck_co": "一氧化碳（CO）分析仪运行状况检查记录表（每周）",
    "rf_w_gaseouscheck_nox": "氮氧化物分析仪运行状况检查记录表（每周）",
    "rf_bcmonitorinspection": "BC（黑碳）监测仪巡查记录表",
    "sup_rf_common": "组分网通用表单宽表（多种表单类型按 RuleItemTag 区分）",
    "sup_rf_ruleitemtask": "组分网表单周期计划表（设备×表单类型）",
    "rf_ruleitemtask": "主网表单周期计划表（站点×表单类型）",
    "sup_rf_monitorinspection": "监测仪巡检记录（BC 族）",
    "sup_device": "组分站设备台账",
    "rf_ruleitem": "主网表单类型字典",
    "sup_rf_ruleitem": "组分网表单类型字典",
    "sys_datadictionary": "系统代码字典目录",
    "sys_datadictionaryitems": "系统代码字典项",
}
ALLOWED = [
    "working_orders", "rf_q_stationdeviceclean", "RF_W_GASEOUSCHECK_CO", "RF_W_GASEOUSCHECK_NOX",
    "RF_BCMonitorInspection", "Sup_RF_Common", "Sup_RF_RuleItemTask", "RF_RuleItemTask",
    "Sup_RF_MonitorInspection", "Sup_Device", "RF_RULEITEM", "Sup_RF_RULEITEM",
    "SYS_DATADICTIONARY", "SYS_DATADICTIONARYITEMS",
]


def _wide_columns() -> List[Dict[str, Any]]:
    """模拟共享 describe 取到的列结构：8 个表头列 + 通用题目项列。"""
    header_rows = [
        {"COLUMN_NAME": name, "DATA_TYPE": "nvarchar", "CHARACTER_MAXIMUM_LENGTH": 50, "IS_NULLABLE": "YES"}
        for name in ("Id", "WorkingOrderCode", "StationId", "DeviceId", "RuleItemTag", "PollutantType", "CheckDate", "Remark")
    ]
    item_rows = []
    for prefix, count, data_type in (("String", 150, "nvarchar"), ("Bool_", 50, "int"), ("Time", 30, "datetime"), ("Remark", 50, "nvarchar")):
        item_rows += [
            {"COLUMN_NAME": f"{prefix}{index}", "DATA_TYPE": data_type, "CHARACTER_MAXIMUM_LENGTH": 50 if data_type == "nvarchar" else None, "IS_NULLABLE": "YES"}
            for index in range(1, count + 1)
        ]
    return header_rows + item_rows


def _shared_describe_result(table: str, columns: List[Dict[str, Any]]) -> Dict[str, Any]:
    """按共享 _describe_table 的输出形态构造结果（字段列表与列一一对应）。"""
    def line(col: Dict[str, Any]) -> str:
        size = col["CHARACTER_MAXIMUM_LENGTH"]
        return f"  - {col['COLUMN_NAME']} ({col['DATA_TYPE']}{'(' + str(size) + ')' if size else ''}, 可空)"

    sample = {col["COLUMN_NAME"]: None for col in columns}
    sample.update({"Id": 310, "WorkingOrderCode": "CH2111151636941644052", "DeviceId": 109, "RuleItemTag": "Sup_RF_PANsWeekCheck"})
    return {
        "success": True,
        "data": {
            "table_name": table, "full_table_name": f"dbo.{table}", "table_schema": "dbo",
            "database": "Operation_SC_GD", "columns": columns, "sample_data": sample,
        },
        "summary": (
            f"表名: dbo.{table} (数据库: Operation_SC_GD)\n中文名: {GUIDES[table.lower()]}\n\n字段列表:\n"
            + "\n".join(line(col) for col in columns)
            + f"\n\n字段总数: {len(columns)}\n原始事实唯一事实源（本地副本已按访问策略停更）。\n\n最新数据样例:\n"
            + "\n".join(f"  {col['COLUMN_NAME']}: {sample[col['COLUMN_NAME']]}" for col in columns)
            + f"\n提示：使用 execute_ops_sql_query(sql='SELECT TOP 200 * FROM dbo.{table}', database='Operation_SC_GD') 查看更多数据"
        ),
    }


class _FakeSource:
    """内存源库：按 SQL 形状分派目录所需的几类查询，遇到未预期的查询直接失败。"""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: List[str] = []
        self.columns = _wide_columns()[:30]
        self.dictionary = {
            "RF_RULEITEM": [
                {"RULEITEMTAG": "RF_W_GaseousCheck", "RULEITEMNAME": "一氧化碳（CO）分析仪运行状况检查记录表", "POLLUTANTTYPE": "CO"},
                {"RULEITEMTAG": "RF_W_GaseousCheck", "RULEITEMNAME": "氮氧化物分析仪运行状况检查记录表", "POLLUTANTTYPE": "NOX"},
                {"RULEITEMTAG": "RF_Q_StationDeviceClean", "RULEITEMNAME": "站点设备清洁记录", "POLLUTANTTYPE": "ALL"},
                {"RULEITEMTAG": "RF_BCMonitorInspection_Week", "RULEITEMNAME": "BC监测仪周巡查记录表", "POLLUTANTTYPE": "BC"},
                {"RULEITEMTAG": "RF_LegacyForm", "RULEITEMNAME": "已停用表单记录", "POLLUTANTTYPE": "ALL"},
            ],
            "Sup_RF_RULEITEM": [
                {"RULEITEMTAG": TAG, "RULEITEMNAME": "甲烷/非甲烷总烃分析仪半年维护记录表", "POLLUTANTTYPE": "NMHC"},
                {"RULEITEMTAG": "Sup_RF_MonitorInspection_Week", "RULEITEMNAME": "分析仪周巡检记录", "POLLUTANTTYPE": "BC"},
                {"RULEITEMTAG": "Sup_RF_PDLIYearCheck", "RULEITEMNAME": "甲烷非甲烷总烃分析仪年度维护检定记录", "POLLUTANTTYPE": "NMHC"},
                {"RULEITEMTAG": "Sup_RF_PDLIYearCheck", "RULEITEMNAME": "BC监测仪年度维护检定记录", "POLLUTANTTYPE": "BC"},
            ],
        }
        # 表 -> {标签: (行数, 最近检查日期)}
        self.carriers = {
            "Sup_RF_Common": {TAG: (187, "2026-12-03 10:00:00"), "Sup_RF_PDLIYearCheck": (976, "2026-12-03 09:00:00")},
            "Sup_RF_RuleItemTask": {TAG: (186, None), "Sup_RF_MonitorInspection_Week": (6122, None)},
            "RF_RuleItemTask": {
                "RF_Q_StationDeviceClean": (4553, None), "RF_BCMonitorInspection_Week": (123, None),
                "RF_W_GaseousCheck": (226511, None),
            },
        }
        self.shared = {
            "Sup_RF_MonitorInspection": {"Sup_RF_MonitorInspection_Week": 6083, "Sup_RF_MonitorInspection_Month": 1536},
        }
        self.form_types = {"RF_BCMonitorInspection": {"Week": 151, "Month": 53}}
        self.tagged = {
            "rf_ruleitemtask", "sup_rf_common", "sup_rf_monitorinspection", "sup_rf_ruleitemtask",
            "rf_ruleitem", "sup_rf_ruleitem",
        }
        self.formtype_tables = {"rf_bcmonitorinspection", "sup_rf_monitorinspection"}

    def __call__(self, sql: str) -> List[Dict[str, Any]]:
        self.calls.append(sql)
        if self.fail:
            raise RuntimeError("源库不可达")
        if "INFORMATION_SCHEMA.COLUMNS" in sql:
            column = sql.split("COLUMN_NAME = ", 1)[1].strip().strip("'")
            tables = self.tagged if column == "RuleItemTag" else self.formtype_tables
            return [{"TABLE_NAME": name} for name in sorted(tables)]
        table = re.search(r"FROM dbo\.\[(\w+)\]", sql).group(1)
        if table in self.dictionary:
            return [dict(row) for row in self.dictionary[table]]
        if sql.startswith("SELECT FormType"):
            return [{"FormType": value, "n": rows} for value, rows in self.form_types[table].items()]
        if table in self.carriers:
            return [
                {"RuleItemTag": tag, "n": rows, "last_dt": last}
                for tag, (rows, last) in self.carriers[table].items()
            ]
        if table in self.shared:
            return [{"RuleItemTag": tag, "n": rows} for tag, rows in self.shared[table].items()]
        raise AssertionError(f"未预期的源库查询: {sql}")


class _FakeToolSource(_FakeSource):
    """同时应答共享 describe 的 INFORMATION_SCHEMA / 样例查询。"""

    def tool_query(self, sql: str, database: str = "Operation_SC_GD") -> List[Dict[str, Any]]:
        if "INFORMATION_SCHEMA.TABLES" in sql:
            return [{"TABLE_SCHEMA": "dbo"}]
        if "INFORMATION_SCHEMA.COLUMNS WHERE COLUMN_NAME" in sql:
            return self(sql)  # 目录的列探测
        if "INFORMATION_SCHEMA.COLUMNS" in sql:
            return self.columns  # describe 的列结构
        if "GROUP BY" in sql or "FROM dbo.[RF_RULEITEM]" in sql or "FROM dbo.[Sup_RF_RULEITEM]" in sql:
            return self(sql)  # 目录的分布统计与字典
        # describe 的"取最新一条样例"查询
        sample = {col["COLUMN_NAME"]: None for col in self.columns}
        sample.update({"Id": 310, "WorkingOrderCode": "CH2111151636941644052", "DeviceId": 109, "RuleItemTag": "Sup_RF_PANsWeekCheck"})
        return [sample]


def _contract() -> OpsSQLContract:
    return OpsSQLContract(
        allowed_tables=list(ALLOWED), schema_description="x", table_guides=dict(GUIDES),
        table_groups={"工单": ["working_orders"], "其他表": ALLOWED[1:]},
    )


def _catalog(fail: bool = False, **kwargs: Any):
    source = _FakeSource(fail=fail)
    return OpsSourceCatalog(_contract(), source, **kwargs), source


# ---------------------------------------------------------------- 入参解析
@pytest.mark.parametrize("raw", ["RF_W_GASEOUSCHECK_CO", "rf_w_gaseouscheck_co", "dbo.RF_W_GASEOUSCHECK_CO", "[RF_W_GASEOUSCHECK_CO]"])
def test_resolve_canonicalizes_physical_table_names(raw):
    catalog, _ = _catalog()
    assert catalog.resolve(raw) == ("table", "RF_W_GASEOUSCHECK_CO")


def test_resolve_tag_routes_to_form_without_matching_a_table():
    catalog, _ = _catalog()
    assert catalog.resolve(TAG.lower()) == ("form", (TAG, "tag"))


def test_resolve_index_keywords():
    catalog, source = _catalog()
    for keyword in ("forms", "表单", "表单类型"):
        assert catalog.resolve(keyword) == ("forms", None)
    source.calls.clear()
    assert catalog.resolve("tables") == ("passthrough", None), "全量表目录由共享层返回"
    assert source.calls == [], "'tables' 不应触发源库目录加载"
    assert catalog.resolve("") == ("passthrough", None)
    assert catalog.resolve("   ") == ("passthrough", None)


def test_resolve_unique_chinese_hit_routes_directly():
    catalog, _ = _catalog()
    # 中文名命中唯一一张表；同名标签（RF_Q_StationDeviceClean）不再作为表单类型重复出现
    assert catalog.resolve("站点设备清洁") == ("table", "rf_q_stationdeviceclean")
    assert catalog.resolve("设备台账") == ("table", "Sup_Device")
    assert catalog.resolve("工单主表") == ("table", "working_orders")


def test_resolve_tag_identifier_prefix_or_exact_routes_to_the_form():
    catalog, _ = _catalog()
    assert catalog.resolve("Sup_RF_HY_NMHCMaintenanceRec") == ("form", (TAG, "name"))
    assert catalog.resolve("Sup_RF_PDLIYearCheck") == ("form", ("Sup_RF_PDLIYearCheck", "tag"))


def test_resolve_ambiguous_input_lists_candidates_with_the_best_match_first():
    catalog, _ = _catalog()
    # "甲烷非甲烷总烃分析仪维护" 同时近似命中"半年维护记录"（人工名）与"年度维护检定记录"
    # （源库字典名）：两者都保留交给调用方选择，正确项排在前面
    kind, hits = catalog.resolve("甲烷非甲烷总烃分析仪维护")
    assert kind == "candidates"
    assert set(hits["form_types"]) == {TAG, "Sup_RF_PDLIYearCheck"}
    # 中文短语命中唯一表单时同样列候选，不替用户选
    kind, hits = catalog.resolve("已停用表单")
    assert kind == "candidates" and hits["form_types"] == ["RF_LegacyForm"]


def test_resolve_two_character_word_is_listed_not_auto_routed():
    catalog, _ = _catalog()
    # "清洁" 只命中一张表，但两字中文词常是上位词（清洗/清洁），只列候选不替用户决定
    kind, hits = catalog.resolve("清洁")
    assert kind == "candidates" and hits["tables"] == ["rf_q_stationdeviceclean"]


def test_resolve_unknown_business_word_passes_through_without_fuzzy_noise():
    catalog, _ = _catalog()
    assert catalog.resolve("管路清洗") == ("passthrough", None)
    assert catalog.resolve("完全不相关") == ("passthrough", None)
    assert catalog.close_forms("管路清洗") == []
    assert catalog.close_forms("Sup_RF_HY_NMHCMaintainnceRecord")[0].startswith(TAG + "=")


def test_candidate_result_tells_the_model_what_to_do_next():
    catalog, _ = _catalog()
    result = catalog.candidate_result("甲烷非甲烷总烃分析仪维护", catalog.resolve("甲烷非甲烷总烃分析仪维护")[1])
    assert result["success"] is False and result["mode"] == "name_candidates"
    assert f"{TAG}=甲烷/非甲烷总烃分析仪半年维护记录" in result["summary"]
    assert "describe_table='forms'" in result["summary"]
    assert "Sup_RF_RULEITEM" in result["summary"]


# ---------------------------------------------------------------- 表单路由
def test_form_route_generic_carrier_gives_filter_sql_and_plan_table():
    catalog, _ = _catalog()
    result = catalog.form_route(TAG)
    assert result["success"] is True and result["mode"] == "form_route"
    data = result["data"]
    assert [(c["table"], c["filter"]) for c in data["carriers"]] == [
        ("Sup_RF_Common", TAG_FILTER),
        ("Sup_RF_RuleItemTask", TAG_FILTER),
    ]
    assert data["carriers"][0]["rows"] == 187 and data["carriers"][0]["last_record_date"] == "2026-12-03"
    assert data["sql_examples"]["Sup_RF_Common"] == (
        f"SELECT TOP 50 * FROM dbo.[Sup_RF_Common] WHERE {TAG_FILTER} ORDER BY CheckDate DESC"
    )
    assert data["narrow_by"]["Sup_RF_RuleItemTask"] == ["DeviceId"]
    assert data["name_cn"] == "甲烷/非甲烷总烃分析仪半年维护记录"
    assert data["cycle"] == "每半年" and data["pollutant_types"] == ["NMHC"]
    assert "ruleitemtag" in data["header_column_labels"]
    for phrase in ("不是物理表", "Sup_RF_Common", "187 行", "最近 2026-12-03", "CurrentOrderCode", "PrevOrderCode", "NextDate"):
        assert phrase in result["summary"], phrase
    assert "--" not in " ".join(data["sql_examples"].values()), "校验器禁止 SQL 注释"


def test_form_route_by_chinese_name_records_how_it_matched():
    catalog, _ = _catalog()
    summary = catalog.form_route(TAG, matched_text="Sup_RF_HY_NMHCMaintenanceRec")["summary"]
    assert "（按入参『Sup_RF_HY_NMHCMaintenanceRec』匹配）" in summary


def test_form_route_lists_per_pollutant_split_tables_and_plan():
    catalog, _ = _catalog()
    result = catalog.form_route("RF_W_GaseousCheck")
    carriers = result["data"]["carriers"]
    assert [c["table"] for c in carriers] == [
        "RF_W_GASEOUSCHECK_CO", "RF_W_GASEOUSCHECK_NOX", "RF_RuleItemTask",
    ]
    assert carriers[0]["filter"] is None
    assert result["data"]["sql_examples"]["RF_W_GASEOUSCHECK_CO"] == "SELECT TOP 50 * FROM dbo.[RF_W_GASEOUSCHECK_CO]"
    assert "StringN" not in result["summary"], "分表型表单没有通用题目项列，不应套用宽表说明"
    assert "尚无人工确认的列语义" not in result["summary"]


def test_form_route_shared_table_split_by_rule_item_tag():
    catalog, _ = _catalog()
    result = catalog.form_route("Sup_RF_MonitorInspection_Week")
    data = result["data"]
    shared = [c for c in data["carriers"] if c["table"] == "Sup_RF_MonitorInspection"]
    assert shared == [{
        "table": "Sup_RF_MonitorInspection",
        "role": "数据·共用分表（多个表单类型共用，按 RuleItemTag 区分）",
        "filter": "RuleItemTag='Sup_RF_MonitorInspection_Week'", "rows": 6083,
    }]
    assert data["sql_examples"]["Sup_RF_MonitorInspection"] == (
        "SELECT TOP 50 * FROM dbo.[Sup_RF_MonitorInspection] WHERE RuleItemTag='Sup_RF_MonitorInspection_Week'"
    )
    assert "必须带 RuleItemTag 过滤" in result["summary"]
    assert "StringN" not in result["summary"]


def test_form_route_shared_table_without_tag_column_uses_form_type():
    catalog, _ = _catalog()
    result = catalog.form_route("RF_BCMonitorInspection_Week")
    data_carriers = [c for c in result["data"]["carriers"] if c["role"].startswith("数据")]
    assert data_carriers == [{
        "table": "RF_BCMonitorInspection",
        "role": "数据·共用分表（多个表单类型共用，按 FormType 区分周期）",
        "filter": "FormType='Week'", "rows": 151,
    }]
    assert result["data"]["sql_examples"]["RF_BCMonitorInspection"] == (
        "SELECT TOP 50 * FROM dbo.[RF_BCMonitorInspection] WHERE FormType='Week'"
    )
    assert "FormType" in result["summary"]


def test_form_route_without_carrier_states_what_was_checked():
    catalog, _ = _catalog()
    result = catalog.form_route("RF_LegacyForm")
    assert result["data"]["carriers"] == []
    assert "目录未发现它的数据承载表" in result["summary"]
    assert "没有它的数据行" not in result["summary"], "不能把'目录没找到'说成'没有数据'"


def test_sql_form_hint_is_a_copyable_rewrite():
    catalog, _ = _catalog()
    hint = catalog.sql_form_hint(TAG)
    assert hint.startswith(f"『{TAG}』是表单类型标签（RuleItemTag），不是物理表")
    assert f"SELECT TOP 50 * FROM dbo.[Sup_RF_Common] WHERE {TAG_FILTER} ORDER BY CheckDate DESC" in hint
    assert "Sup_RF_RuleItemTask" in hint and "请把 SQL 里的表名换成上述承载表" in hint
    assert "--" not in hint


def test_sql_form_hint_for_shared_tables():
    catalog, _ = _catalog()
    tag_hint = catalog.sql_form_hint("Sup_RF_MonitorInspection_Week")
    assert "共用分表 Sup_RF_MonitorInspection" in tag_hint and "RuleItemTag='Sup_RF_MonitorInspection_Week'" in tag_hint
    formtype_hint = catalog.sql_form_hint("RF_BCMonitorInspection_Week")
    assert "共用分表 RF_BCMonitorInspection" in formtype_hint and "FormType='Week'" in formtype_hint


# ---------------------------------------------------------------- 表单目录
def test_forms_index_lists_each_routed_type_once():
    catalog, _ = _catalog()
    result = catalog.forms_index()
    groups = result["data"]["groups"]
    titles = [group["group"] for group in groups]
    # RF_Q_StationDeviceClean 有同名物理表（不进本目录）；计划组只列宽表/共用分表没列过的标签
    assert titles == [
        "Sup_RF_Common｜数据·通用宽表（按 RuleItemTag 区分表单类型）",
        "共用分表｜多个表单类型共用一张专用表，按 RuleItemTag 区分（括号内为所在表）",
        "RF_RuleItemTask｜周期计划·站点级（StationId + RuleItemTag）",
    ]
    lines = [line for group in groups for line in group["items"].split("\n")]
    tags = [line.split("=", 1)[0] for line in lines]
    assert tags == [
        TAG, "Sup_RF_PDLIYearCheck",
        "Sup_RF_MonitorInspection_Month", "Sup_RF_MonitorInspection_Week",
        "RF_BCMonitorInspection_Week", "RF_W_GaseousCheck",
    ]
    assert len(tags) == result["data"]["total"]
    wide_line = next(line for line in lines if line.startswith(TAG))
    assert wide_line.endswith("（187 行，最近 2026-12-03）")
    shared_line = next(line for line in lines if line.startswith("Sup_RF_MonitorInspection_Month"))
    assert shared_line.endswith("（Sup_RF_MonitorInspection，1,536 行）")
    assert "describe_table='<RuleItemTag>'" in result["summary"]


def test_forms_index_blocks_stay_under_model_string_limit():
    big = _FakeSource()
    big.carriers["Sup_RF_Common"] = {f"Sup_RF_Form{index:03d}": (10, "2026-12-01 00:00:00") for index in range(200)}
    result = OpsSourceCatalog(_contract(), big).forms_index()
    assert all(len(group["items"]) <= 6000 for group in result["data"]["groups"])
    assert result["data"]["total"] == 205, "宽表 200 种 + 共用分表 2 种 + 计划表新增 3 种"


# ---------------------------------------------------------------- 物理表 describe 增补
def test_augment_wide_table_keeps_header_and_folds_item_columns():
    from app.agent.memory.session_memory import (
        MAX_FRESH_SINGLE_TOOL_RESULT_CHARS, _serialize_tool_result_json,
    )

    catalog, _ = _catalog()
    columns = _wide_columns()
    original = _shared_describe_result("Sup_RF_Common", columns)
    assert len(_serialize_tool_result_json(original)) > MAX_FRESH_SINGLE_TOOL_RESULT_CHARS, "夹具应复现原始结果超限"

    result = catalog.augment_table_describe("Sup_RF_Common", original)
    visible = _serialize_tool_result_json(result)
    assert len(visible) <= MAX_FRESH_SINGLE_TOOL_RESULT_CHARS, "宽表 describe 必须完整进入模型可见区"
    assert result["data"]["columns"] == columns[:8]
    assert [(g["prefix"], g["count"]) for g in result["data"]["item_column_groups"]] == [
        ("String", 150), ("Bool_", 50), ("Time", 30), ("Remark", 50),
    ]
    assert set(result["data"]["sample_data"]) == set(column["COLUMN_NAME"] for column in columns[:8])
    summary = result["summary"]
    assert summary.startswith("【先看这里】本表是通用宽表：按 RuleItemTag 存放 2 种表单类型")
    assert "String1..150、Bool_1..50、Time1..30、Remark1..50" in summary
    assert "字段总数: 288（表头 8 + 题目项 280）" in summary
    assert "  - String7 (nvarchar(50), 可空)" not in summary
    assert summary.count("字段总数:") == 1, "旧的字段总数行不应残留"
    assert "原始事实唯一事实源" in summary, "业务说明要保留"
    assert result["data"]["form_types"].split("\n")[0].startswith(TAG)
    assert "describe_table='forms'" in summary


def test_augment_shared_table_lists_its_form_types():
    catalog, _ = _catalog()
    original = _shared_describe_result("Sup_RF_MonitorInspection", _wide_columns()[:30])
    result = catalog.augment_table_describe("sup_rf_monitorinspection", original)
    assert result["summary"].startswith("【先看这里】本表由 2 个表单类型共用，按 RuleItemTag 区分")
    lines = result["data"]["form_types"].split("\n")
    assert [line.split("=", 1)[0] for line in lines] == ["Sup_RF_MonitorInspection_Month", "Sup_RF_MonitorInspection_Week"]
    assert lines[0].endswith("（1,536 行）") and lines[1].endswith("（6,083 行）")


def test_augment_form_type_table_explains_how_to_filter():
    catalog, _ = _catalog()
    original = _shared_describe_result("RF_BCMonitorInspection", _wide_columns()[:30])
    result = catalog.augment_table_describe("RF_BCMonitorInspection", original)
    assert result["summary"].startswith("【先看这里】本表是多个表单类型共用的分表")
    assert "FormType 列（Week 151 行、Month 53 行）" in result["summary"]
    assert result["data"]["form_type_distribution"] == {"Week": 151, "Month": 53}


def test_augment_same_name_table_points_to_plan_table():
    catalog, _ = _catalog()
    original = _shared_describe_result("rf_q_stationdeviceclean", _wide_columns()[:30])
    result = catalog.augment_table_describe("rf_q_stationdeviceclean", original)
    assert result["summary"].startswith(
        "【相关记录】周期计划见 RF_RuleItemTask（按 StationId + RuleItemTag='RF_Q_StationDeviceClean' 查）"
    )
    assert result["data"]["related_carriers"][0]["rows"] == 4553
    assert result["summary"].endswith(original["summary"])


def test_augment_split_table_points_to_base_form_and_plan(tool=None):
    catalog, _ = _catalog()
    original = _shared_describe_result("RF_W_GASEOUSCHECK_CO", _wide_columns()[:30])
    result = catalog.augment_table_describe("rf_w_gaseouscheck_co", original)
    assert result["summary"].startswith(
        "【相关记录】本表是表单类型 RF_W_GaseousCheck 按监测项目拆分的一个分表；"
        "周期计划见 RF_RuleItemTask（按 StationId + RuleItemTag='RF_W_GaseousCheck' 查）"
    )
    assert result["data"]["related_carriers"][0]["base_tag"] == "RF_W_GaseousCheck"


def test_augment_leaves_unrelated_and_failed_results_untouched():
    catalog, _ = _catalog()
    original = _shared_describe_result("working_orders", _wide_columns()[:30])
    assert catalog.augment_table_describe("working_orders", original) is original
    failed = {"success": False, "data": None, "summary": "表 'x' 不在白名单中。"}
    assert catalog.augment_table_describe("x", failed) is failed


# ---------------------------------------------------------------- 加载、失败与新鲜度
def test_live_snapshot_comes_from_source_not_from_names():
    catalog, source = _catalog()
    live = catalog._ensure_live()
    assert live.tagged and "rf_bcmonitorinspection" not in live.tagged, "主网共用分表没有 RuleItemTag 列"
    assert set(live.shared) == {"Sup_RF_MonitorInspection"}
    assert live.form_types == {"RF_BCMonitorInspection": {"Week": 151, "Month": 53}}
    for sql in (
        "SELECT RULEITEMTAG, RULEITEMNAME, POLLUTANTTYPE FROM dbo.[RF_RULEITEM]",
        "SELECT RULEITEMTAG, RULEITEMNAME, POLLUTANTTYPE FROM dbo.[Sup_RF_RULEITEM]",
        "SELECT RuleItemTag, COUNT(*) AS n, MAX(CheckDate) AS last_dt FROM dbo.[Sup_RF_Common] GROUP BY RuleItemTag",
        "SELECT RuleItemTag, COUNT(*) AS n FROM dbo.[RF_RuleItemTask] GROUP BY RuleItemTag",
        "SELECT RuleItemTag, COUNT(*) AS n FROM dbo.[Sup_RF_MonitorInspection] GROUP BY RuleItemTag",
        "SELECT FormType, COUNT(*) AS n FROM dbo.[RF_BCMonitorInspection] GROUP BY FormType",
    ):
        assert source.calls.count(sql) == 1, sql
    # 快照在 TTL 内复用，不重复访问源库
    calls = len(source.calls)
    catalog.form_route(TAG)
    assert len(source.calls) == calls


def test_load_failure_is_reported_and_not_retried_immediately():
    catalog, source = _catalog(fail=True)
    assert catalog.resolve(TAG.lower()) == ("form", (TAG, "tag")), "人工字典里的标签不依赖源库"
    result = catalog.form_route(TAG)
    assert result["data"]["catalog_status"]["loaded"] is False
    assert "源库字典/承载关系暂不可用（RuntimeError: 源库不可达）" in result["summary"]
    assert result["data"]["carriers"] == [], "加载失败时不得编造承载表"
    assert "源库字典/承载关系暂不可用" in catalog.forms_index()["summary"]
    calls = len(source.calls)
    catalog.form_route(TAG)
    assert len(source.calls) == calls, "失败后 60 秒内不重复压源库"


def test_stale_snapshot_is_kept_and_flagged_when_refresh_fails():
    catalog, source = _catalog(ttl_seconds=0)
    assert catalog.form_route(TAG)["data"]["carriers"], "首次加载成功"
    source.fail = True
    catalog._last_attempt_at = float("-inf")
    result = catalog.form_route(TAG)
    status = result["data"]["catalog_status"]
    assert status["loaded"] is True and status["stale"] is True and "源库不可达" in status["error"]
    assert [c["table"] for c in result["data"]["carriers"]] == ["Sup_RF_Common", "Sup_RF_RuleItemTask"], "保留上一份快照继续服务"
    assert "本次刷新失败、可能不完整" in result["summary"]


def test_snapshot_refreshes_after_ttl():
    catalog, source = _catalog(ttl_seconds=0)
    source.fail = True
    catalog.form_route(TAG)  # 首次加载失败
    source.fail = False
    catalog._last_attempt_at = float("-inf")  # 越过失败退避窗口
    assert [c["table"] for c in catalog.form_route(TAG)["data"]["carriers"]] == ["Sup_RF_Common", "Sup_RF_RuleItemTask"]
    assert catalog.live_status()["error"] is None


# ---------------------------------------------------------------- 工具层（GuangdongOpsSQLQueryTool）
@pytest.fixture()
def tool():
    from app.tools.query.guangdong_ops_source_contract import GuangdongOpsSQLQueryTool

    instance = GuangdongOpsSQLQueryTool(contract=_contract())
    source = _FakeToolSource()
    instance._execute_query = source.tool_query  # type: ignore[method-assign]
    instance._fake_source = source  # type: ignore[attr-defined]
    return instance


def test_tool_describe_param_advertises_every_entry(tool):
    description = tool.function_schema["parameters"]["properties"]["describe_table"]["description"]
    for phrase in ("'tables'", "RuleItemTag", "中文表单名", "'forms'", "承载表"):
        assert phrase in description, phrase


def test_tool_schema_description_comes_from_contract(tool):
    assert tool.function_schema["description"] == _contract().schema_description


def test_tool_describe_form_type_returns_route_without_describing_a_table(tool):
    result = asyncio.run(tool.execute(describe_table=TAG.lower()))
    assert result["mode"] == "form_route"
    assert [c["table"] for c in result["data"]["carriers"]] == ["Sup_RF_Common", "Sup_RF_RuleItemTask"]
    assert all("GROUP BY" not in call for call in tool._fake_source.calls if "INFORMATION_SCHEMA" in call), (
        "表单路由只读目录缓存，不再逐表统计"
    )


def test_tool_describe_forms_keyword_returns_form_index(tool):
    result = asyncio.run(tool.execute(describe_table="forms"))
    assert result["mode"] == "form_index" and result["success"] is True
    assert result["data"]["total"] == 6


def test_tool_describe_tables_keyword_returns_table_index(tool):
    result = asyncio.run(tool.execute(describe_table="tables"))
    assert result["mode"] == "table_index"
    assert result["data"]["total"] == len(ALLOWED)
    assert [group["group"] for group in result["data"]["groups"]] == ["工单", "其他表"]
    assert "rf_q_stationdeviceclean=站点设备清洁记录表（季度）" in result["data"]["groups"][1]["tables"]
    assert tool._fake_source.calls == [], "全量表目录是纯契约数据，不访问源库"


def test_tool_describe_chinese_name_resolves_then_describes_with_chinese_header(tool):
    result = asyncio.run(tool.execute(describe_table="设备台账"))
    assert result["success"] is True
    assert result["data"]["table_name"] == "Sup_Device"
    assert "表名: dbo.Sup_Device (数据库:" in result["summary"]
    assert "\n中文名: 组分站设备台账\n" in result["summary"]


def test_tool_describe_lowercase_table_is_canonicalized(tool):
    result = asyncio.run(tool.execute(describe_table="rf_w_gaseouscheck_co"))
    assert result["success"] is True and result["data"]["table_name"] == "RF_W_GASEOUSCHECK_CO"
    assert "中文名: 一氧化碳（CO）分析仪运行状况检查记录表（每周）" in result["summary"]


def test_tool_describe_wide_table_is_visible_to_the_model(tool):
    from app.agent.memory.session_memory import MAX_FRESH_SINGLE_TOOL_RESULT_CHARS, _serialize_tool_result_json

    tool._fake_source.columns = _wide_columns()
    result = asyncio.run(tool.execute(describe_table="Sup_RF_Common"))
    assert result["success"] is True
    assert len(_serialize_tool_result_json(result)) < MAX_FRESH_SINGLE_TOOL_RESULT_CHARS
    assert result["summary"].startswith("【先看这里】本表是通用宽表")
    assert len(result["data"]["columns"]) == 8 and "form_types" in result["data"]


def test_tool_sql_with_tag_as_table_name_gets_rewrite_hint(tool):
    result = asyncio.run(tool.execute(sql=f"SELECT TOP 5 * FROM dbo.[{TAG}] WHERE DeviceId = '244'"))
    assert result["success"] is False
    assert result["summary"].startswith(f"SQL验证失败: 『{TAG}』是表单类型标签（RuleItemTag），不是物理表")
    assert f"SELECT TOP 50 * FROM dbo.[Sup_RF_Common] WHERE {TAG_FILTER}" in result["summary"]
    assert "允许的表:" not in result["summary"], "不应再把整份白名单倒进报错"


def test_tool_sql_with_misspelled_tag_lists_close_forms(tool):
    result = asyncio.run(tool.execute(sql="SELECT TOP 5 * FROM Sup_RF_HY_NMHCMaintainnceRecord"))
    assert result["success"] is False
    assert f"{TAG}=甲烷/非甲烷总烃分析仪半年维护记录" in result["summary"]


def test_tool_sql_with_ordinary_unknown_table_points_to_catalog(tool):
    result = asyncio.run(tool.execute(sql="SELECT TOP 5 * FROM dbo.WorkingOrder"))
    assert "相近表名：working_orders" in result["summary"]
    assert "describe_table='tables' 返回全部 14 张表目录" in result["summary"]
    assert "SYS_DATADICTIONARY" in result["summary"]


def test_tool_sql_validation_failures_unrelated_to_tables_keep_their_message(tool):
    result = asyncio.run(tool.execute(sql="SELECT * FROM working_orders WHERE 1=1 LIMIT 99999"))
    assert result["success"] is False and "LIMIT超过最大值" in result["summary"]
    assert "不在白名单中" not in result["summary"]


def test_tool_describe_absent_table_explains_why(monkeypatch, tool):
    from app.tools.query import guangdong_ops_source_contract as module

    monkeypatch.setattr(module, "SOURCE_ABSENT_TABLES", {"base_station_sup": "组分站站点基础信息；站点档案用 BSD_STATION"})
    result = asyncio.run(tool.execute(describe_table="base_station_sup"))
    assert result["success"] is False
    assert result["summary"] == (
        "表 'base_station_sup' 已不在白名单中：源库已无此对象（组分站站点基础信息；站点档案用 BSD_STATION），不要重试这个表名。"
    )


def test_tool_describe_unknown_business_word_suggests_dictionary_search(tool):
    result = asyncio.run(tool.execute(describe_table="管路清洗"))
    assert result["success"] is False
    assert "不在白名单中" in result["summary"]
    assert "SYS_DATADICTIONARY" in result["summary"] and "describe_table='forms'" in result["summary"]


def test_tool_keeps_shared_parameter_validation(tool):
    both = asyncio.run(tool.execute(describe_table="forms", sql="SELECT 1"))
    assert both["success"] is False and "不能同时使用" in both["summary"]
    bad_database = asyncio.run(tool.execute(describe_table=TAG, database="NotADatabase"))
    assert bad_database["success"] is False and "不支持的数据库名称" in bad_database["summary"]
