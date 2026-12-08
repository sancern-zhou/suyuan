# -*- coding: utf-8 -*-
"""审计运维表单类型目录的名称覆盖与来源一致性（2026-12-08 运维语义治理）。

运行时目录（app.tools.query.guangdong_ops_source_catalog.OpsSourceCatalog）的名称来自
三个来源：rf_form_names.py（人工字典）→ sup_form_profiles.display_name（表单档案）→
源库字典 RF_RULEITEM / Sup_RF_RULEITEM。本脚本复核"运行时模型能看到什么"：

  A. access_policy 白名单表都有中文名（R6 的运行时复核，防手改生成物漂移）；
  B. 在用表单类型（宽表/计划表/共用分表里行数 > 0 的 RuleItemTag）都有中文名，
     无任何来源命名 → FAIL（模型按业务词找不到这张表单）；
  C. 多来源名称冲突（人工名与源库字典名不一致）→ WARN，需业务确认。

用法:
  python audit_ops_form_catalog.py            # 打印明细
  python audit_ops_form_catalog.py --check    # 只输出结论行（dq_check 用）
退出码: 有 FAIL → 1；仅 WARN → 0。
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

SYNC_DIR = Path(__file__).resolve().parent
REPO_ROOT = SYNC_DIR.parents[2]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

import pyodbc  # noqa: E402

from app.services.ops_audit.config import load_sup_form_profiles  # noqa: E402
from app.services.ops_audit.rf_form_names import SUP_FORM_NAMES  # noqa: E402
from app.tools.query.guangdong_ops_source_catalog import OpsSourceCatalog  # noqa: E402
from app.tools.query.guangdong_ops_source_contract import build_guangdong_ops_contract  # noqa: E402

_PENDING = re.compile(r"（待业务确认）$")
_PARENTHETICAL = re.compile(r"[（(][^（）()]*[）)]")


def _normalize(name: str) -> str:
    """去掉确认标记与括注（"…记录表（优泰）" ≈ "…记录表"），比较实质名称。"""
    text = _PENDING.sub("", str(name or "").strip().rstrip("*"))
    return re.sub(r"\s+", "", _PARENTHETICAL.sub("", text))


def _load_profiles() -> tuple[dict, dict]:
    document = load_sup_form_profiles() or {}
    profiles = document.get("form_profiles") or {}
    return profiles, {str(k).lower(): str(v) for k, v in (document.get("column_labels") or {}).items()}


def _source_connection() -> pyodbc.Connection:
    """源库连接：后端设置（与运行时同源）优先，其次 sync_config.json 的 source 段。"""
    try:
        from config.settings import Settings

        conn_str = Settings().ops_sqlserver_connection_string
    except Exception:  # noqa: BLE001 — 后端配置不可用时按部署件取
        with open(SYNC_DIR / "sync_config.json", encoding="utf-8") as fh:
            src = json.load(fh)["source"]
        conn_str = (
            f"Driver={{{src['driver']}}};Server={src['server']};Database={src.get('database')};"
            f"UID={src['user']};PWD={src['password']};"
        )
    return pyodbc.connect(conn_str, timeout=30)


def run() -> int:
    contract = build_guangdong_ops_contract()
    failures: list[str] = []
    warns: list[str] = []

    # A. 白名单表中文名（R6 运行时复核）
    unnamed_tables = [
        name for name in contract.allowed_tables
        if not str(contract.table_guides.get(name.lower()) or "").strip()
    ]
    if unnamed_tables:
        failures.append(f"A 白名单表缺中文名: {', '.join(unnamed_tables)}")

    profiles, _ = _load_profiles()
    curated: dict[str, str] = {}
    for tag, raw in SUP_FORM_NAMES.items():
        curated[tag.lower()] = _normalize(raw)
    for tag, profile in profiles.items():
        if tag.lower() not in curated and isinstance(profile, dict) and profile.get("display_name"):
            curated[tag.lower()] = _normalize(profile["display_name"])

    with _source_connection() as conn:
        cursor = conn.cursor()
        catalog = OpsSourceCatalog(contract, lambda sql: _rows(cursor, sql))
        live = catalog._ensure_live()

    active: dict[str, dict] = {}
    dictionary_names: dict[str, list] = {}
    unnamed: list[str] = []
    if live is None:
        failures.append("B 源库字典/承载关系加载失败，目录不可审计（见日志 ops_source_catalog_load_failed）")
    else:
        for table, tags in {**live.carriers, **live.shared}.items():
            for low, hit in tags.items():
                if hit["rows"] > 0:
                    active.setdefault(low, {"tag": hit["tag"], "rows": 0})["rows"] += hit["rows"]
        dictionary_names = {low: sorted(item["names"]) for low, item in live.dictionary.items()}

        unnamed = [
            f"{item['tag']}({item['rows']}行)" for low, item in active.items()
            if low not in curated and not dictionary_names.get(low)
        ]
        if unnamed:
            failures.append(f"B 在用表单类型无任何中文名: {', '.join(unnamed)}")

        # C. 人工名与源库字典名实质冲突（在用且两来源都有）。表述差异（仅差括注/别名）
        # 不算冲突：人工名与字典名按字符覆盖够不上才报，避免每轮 dq 刷一屏噪音。
        from difflib import SequenceMatcher

        for low, item in sorted(active.items()):
            manual = curated.get(low)
            dictionary = dictionary_names.get(low) or []
            if not manual or not dictionary:
                continue
            normalized = [_normalize(name) for name in dictionary if _normalize(name)]
            manual_n = _normalize(manual)
            if manual_n in normalized:
                continue
            best = max(
                (sum(b.size for b in SequenceMatcher(None, manual_n, name, autojunk=False).get_matching_blocks())
                 for name in normalized),
                default=0,
            )
            if best < 0.6 * len(manual_n):
                warns.append(
                    f"C 名称冲突 {item['tag']}（{item['rows']}行）: 人工/档案='{manual}' vs 字典="
                    + "、".join(f"'{n}'" for n in dictionary[:3])
                )

    counts = {
        "active_tags": len(active) if live is not None else -1,
        "unnamed_tags": len(unnamed),
        "conflicts": len(warns),
        "unnamed_tables": len(unnamed_tables),
    }
    summary = "FAIL: " + "；".join(failures) if failures else (
        f"ops form catalog OK: {json.dumps(counts, ensure_ascii=False)}"
        + ("（含 WARN，需业务确认）" if warns else "")
    )
    for line in failures + warns[:8]:
        print(line)
    if len(warns) > 8:
        print(f"（其余 {len(warns) - 8} 条 WARN 略）")
    print(summary)
    return 1 if failures else 0


def _rows(cursor, sql: str) -> list:
    cursor.execute(sql)
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
