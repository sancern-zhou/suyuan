"""RF 表单字段的中文名：标注页把原始列名（AREAID、DF_Qm_20…）显示成用户看得懂的名字。

名字只取自仓库里已有的材料，不按缩写推断补名：

1. 规则配置 ``rf_range_profiles.yaml`` 按表、按字段登记的 ``label``（复核过的口径）；
2. ``projects/guangdong/docs/rf-main-net-field-mappings.md``：从广东运维平台源码
   （实体注释与单一视图标签）提取的列名→含义映射；
3. 同一列在多数表里含义一致时的公共名（如 CREATEDATE=创建日期、AUDITORUSERID=审核人）。

映射文档里的视图标签有两种不是列名、不当列名用：

- 带 " / " 的是页面上同一行（或同一块）几个控件的标签合集（如 ``校准人员 / 室内温度 / 室内湿度``
  同时挂在 TEMPERATURE 和 HUMIDITY 上），说不准对应哪一列；
- 同一张表里 3 列以上共用的是表头（列标题或分节标题，如季度气表的 ``零气`` 挂在 8 列上，
  其中 ``F_DeviceModel11`` 填的是型号），它说的是输入框在页面上的位置，不是这一列的内容。

没有登记的列保持原名显示。

数据在 ``rf_field_labels.json``，源文件更新后重新生成：

    cd backend && python -m app.services.ops_audit.rf_field_labels
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .field_labels import remark_field_display_name

_DATA_FILE = Path(__file__).with_name("rf_field_labels.json")
_DOC = Path(__file__).resolve().parents[4] / "projects" / "guangdong" / "docs" / "rf-main-net-field-mappings.md"
_RANGE_PROFILES = Path(__file__).with_name("configs") / "rf_range_profiles.yaml"

# 图片识别证据里由评测自己构造的键（不对应任何表单列）。
VISUAL_FIELD_LABELS = {
    "maintenance_windows": "维护时段", "check_step": "检查步骤", "pollutant": "污染物",
    "check_dates": "表单检查日期",
    "unit": "单位", "form_concentrations": "表单浓度点",
}
# 公共列名：至少这么多张表的实体注释一致，且占该列全部注释的这个比例以上。
_COLUMN_MIN_TABLES, _COLUMN_MIN_SHARE = 3, 0.75
# 同一张表里至少这么多列共用同一个视图标签时，它是表头（列标题或分节标题），不是列名。
_SHARED_VIEW_LABEL_MIN = 3


def _data() -> dict[str, Any]:
    return json.loads(_DATA_FILE.read_text(encoding="utf-8"))


_data_cache: dict[str, Any] | None = None


def _loaded() -> dict[str, Any]:
    """首次使用时读取字典：这样 ``python -m`` 可以在字典文件还不存在时生成它。"""
    global _data_cache
    if _data_cache is None:
        _data_cache = _data()
    return _data_cache


def field_label(table: Any, field: Any) -> str:
    """列的中文名；没有登记时返回空串（调用方保留原名）。表级登记优先于公共列名。"""
    name = str(field or "").strip()
    if not name:
        return ""
    upper = name.upper()
    tables = str(table or "").strip().upper()
    data = _loaded()
    # 本表的实体注释、单一视图标签或规则配置登记 → 多表一致的公共列名。
    return ((data.get("tables") or {}).get(tables, {}).get(upper)
            or (data.get("columns") or {}).get(upper) or "")


def form_field_labels(form_values: Any, table: Any = None) -> dict[str, str]:
    """表单值各键的中文名：``{原始键: 中文名}``，只含有名字的键。

    键带表前缀（``RF_Q_GaseousFlowCheck.AREAID``）时按那张表查，否则按传入的表查；
    图片识别证据自己构造的键按 ``VISUAL_FIELD_LABELS``。
    """
    labels: dict[str, str] = {}
    for key in form_values or {}:
        label = VISUAL_FIELD_LABELS.get(key)
        if not label:
            prefix, dot, name = str(key).partition(".")
            label = field_label(prefix if dot else table, name if dot else key)
        if label:
            labels[key] = label
    return labels


def remark_label(table: Any, field: Any) -> str:
    """备注类字段的中文名：先查字典，再沿用备注字段的既有推断规则。"""
    return field_label(table, field) or remark_field_display_name(field)


# ---- 生成 rf_field_labels.json ----

_SECTION = re.compile(r"^## (.+)$")
_ROW = re.compile(r"^\|\s*`([^`]+)`\s*\|\s*(.*?)\s*\|\s*(.*?)\s*\|\s*$")


def _doc_labels() -> tuple[dict[str, dict[str, str]], dict[str, Counter]]:
    """映射文档 → （表级列名, 各列在多少张表里叫什么）。

    列名取实体注释，没有注释时取只挂在一两列上的视图标签。两种视图标签不成名、也不参与公共列名投票：
    带 " / " 的（几个控件共用的标签合集，说不准对应哪一列）和同一张表里多列共用的表头。
    """
    rows: dict[str, list[tuple[str, str, str]]] = {}    # 表 → [(列, 实体注释, 视图标签)]
    section = None
    for line in _DOC.read_text(encoding="utf-8").splitlines():
        head = _SECTION.match(line)
        if head:
            section = head.group(1).strip().upper()
            continue
        row = _ROW.match(line)
        if row and section:
            column, meaning, view = (part.strip() for part in row.groups())
            if meaning or view:
                rows.setdefault(section, []).append((column.upper(), meaning, view))

    tables: dict[str, dict[str, str]] = {}
    votes: dict[str, Counter] = {}
    for table, columns in rows.items():
        view_labels = {column: view for column, meaning, view in columns
                       if not meaning and view and " / " not in view}
        headers = {label for label, count in Counter(view_labels.values()).items()
                   if count >= _SHARED_VIEW_LABEL_MIN}
        for column, meaning, view in columns:
            label = meaning or ("" if view_labels.get(column) in headers else view_labels.get(column, ""))
            if label:
                tables.setdefault(table, {})[column] = label
                votes.setdefault(column, Counter())[label] += 1
    return tables, votes


def _profile_labels() -> dict[str, dict[str, str]]:
    import yaml

    labels: dict[str, dict[str, str]] = {}
    profiles = yaml.safe_load(_RANGE_PROFILES.read_text(encoding="utf-8")) or {}
    for section in profiles.values():
        if not isinstance(section, dict):
            continue
        for table, profile in section.items():
            if not isinstance(profile, dict):
                continue
            for entry in profile.get("fields") or []:
                if isinstance(entry, dict) and entry.get("field") and entry.get("label"):
                    labels.setdefault(str(table).upper(), {})[str(entry["field"]).upper()] = str(entry["label"])
    return labels


def build() -> dict[str, Any]:
    tables, votes = _doc_labels()
    columns = {}
    for column, counter in votes.items():
        label, count = counter.most_common(1)[0]
        if count >= _COLUMN_MIN_TABLES and count / sum(counter.values()) >= _COLUMN_MIN_SHARE:
            columns[column] = label
    # 规则配置登记的字段名最具体，覆盖映射文档里的同名列。
    for table, fields in _profile_labels().items():
        tables.setdefault(table, {}).update(fields)
    return {
        "source": "rf_range_profiles.yaml 的字段 label；rf-main-net-field-mappings.md（广东运维平台源码的实体注释与只挂在一两列上的视图标签）；"
                  "多表一致的公共列名。几个控件共用的视图标签（带 \" / \"）和同一张表里多列共用的表头不成名；未登记的列保持原名。",
        "tables": dict(sorted(tables.items())),
        "columns": dict(sorted(columns.items())),
    }


if __name__ == "__main__":
    data = build()
    _DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"tables {len(data['tables'])}, table columns {sum(len(row) for row in data['tables'].values())}, "
          f"shared columns {len(data['columns'])} -> {_DATA_FILE}")
