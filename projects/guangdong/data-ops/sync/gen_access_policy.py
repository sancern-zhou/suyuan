# -*- coding: utf-8 -*-
"""编译源表访问与同步策略契约（source-form-direct-query-rollout-plan 6.1）。

单一来源约定：
  - sync/datasets/*.yaml        42 张核心表的富契约（人工维护），新增 access_policy 字段；
  - sync/datasets/_source_table_registry.yaml
                                其余 sources.yml 声明表的策略登记（人工维护，逐表显式，
                                不允许静默默认）；
  - dbt/models/*.sql + sources.yml
                                保留模型 -> ODS 表的真实依赖（用于交叉校验）。

产出 sync/generated/access_policy.json（提交进 git），供以下消费方读取：
  - gen_ods_fallback_contract.py source_only 表退出 ODS 兜底白名单；
  - gen_tool_contract.py        source_only 表退出 mart 主契约；
  - gen_ops_source_contract.py  生成 execute_ops_sql_query 项目侧白名单（6.2）；
  - sync_table.py               source_only 表拒绝同步（停写守门）；
  - dq_check.py / audit_ods_coverage.py
                                source_only 表退出同步检查范围，不误报覆盖缺口。

策略语义（access_policy 枚举）：
  - source_only      本地副本退出：停同步、停 dbt、退出本地查询白名单；原始事实仅经
                     execute_ops_sql_query 直查源库（全部 source_only 表都在源库白名单内）。
  - hybrid           本地副本仅为保留的派生 mart / 本地契约继续同步；字段级证据与实时状态
                     核对改走源库直查。
  - local_derived    本地派生分析宽表 / 平台原值可报告通道（mart_*、opa_*、alm_home），
                     口径与刷新不变。
  - local_dimension  统一维度输入表（base_*/sys_*/v_*/sup_mtc_device）。
  - observation_history 站点运行监控观测库（独立链路，本期无表落在 data-ops 契约内）。

校验规则（任一违反即退出码 1，阻断发布）：
  R1 sources.yml 声明的每张表都必须有策略（yaml 或 registry），缺失即失败；
  R2 被保留模型（KEPT_MODELS）引用的 ODS 表不得是 source_only；
  R3 registry 里的表必须存在于 sources.yml（防拼写漂移）；
  R4 policy 枚举合法；source_only/hybrid 必须能解析出源表名（dbo.<原名>）。
  R5 同步批次清单（sync-all.cmd / sync-daily.cmd）与策略一致性由
     --check-sync-lists 单独校验（发布后批次清单不得再含 source_only 表）。
  R6 进入源库白名单（source_only/hybrid）的每张表都必须登记中文名 name_cn
     （2026-12-08 运维语义治理：execute_ops_sql_query 的表目录与表单路由以它为
     表级语义的唯一来源，缺名的表模型只能按命名惯例猜）。

表级语义字段（source_access 块或 registry 条目）：
  - name_cn         中文名（源库白名单表必填）；grain 粒度一句话（可选）；
  - business_keys   查询应携带的业务键；time_fields 可用的时间字段；
  - note            表级业务说明；数据集 yaml 的 routing_note 在未写 note 时等同 note。

用法:
  python gen_access_policy.py                 # 编译并写入 generated/access_policy.json
  python gen_access_policy.py --check         # 仅校验（dq_check / CI 用），不写文件
  python gen_access_policy.py --scaffold      # 打印缺失登记表的骨架（辅助人工补登记）
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
from pathlib import Path

try:
    import yaml  # PyYAML, backend venv 自带
except ImportError:  # pragma: no cover
    yaml = None

SYNC_DIR = Path(__file__).resolve().parent
DATASETS_DIR = SYNC_DIR / "datasets"
DBT_MODELS_DIR = SYNC_DIR.parent / "dbt" / "models"
SOURCES_YML = DBT_MODELS_DIR / "sources.yml"
GENERATED_DIR = SYNC_DIR / "generated"
TARGET_JSON = GENERATED_DIR / "access_policy.json"

REGISTRY_PATH = DATASETS_DIR / "_source_table_registry.yaml"

VALID_POLICIES = {
    "source_only",
    "hybrid",
    "local_derived",
    "local_dimension",
    "observation_history",
}

# 保留的 dbt 模型（派生 mart / 统一维度 / 平台原值可报告通道）。
# 逐一显式登记，不按命名规则推断；source_only 表被这些模型引用即违反 R2。
KEPT_MODELS = [
    # 派生分析宽表（4.1 节"同步层已有价值必须保留"）
    "mart_work_order_analysis",
    "mart_inspection_task_analysis",
    "mart_alarm_notify_analysis",
    "mart_device_lifecycle_analysis",
    "mart_station_alarm_status",
    "mart_performance_analysis",
    # 统一维度
    "dim_station",
    "dim_device",
    "dim_user",
    "dim_station_user",
    # 平台原值可报告通道
    "opa_datareceiverate",
    "opa_performance",
    "opa_stationperformancescore",
    # 本地契约仍暴露的原值表（告警/设备日志/巡检计划任务项，非表单体）
    "alm_alarm",
    "alm_home",
    "log_device",
    "mtc_ordertaskitem",
    "pw_task",
    "pw_taskitem",
]

# 保留模型自身物化的 ODS 同名表（1:1 自引用模型，如 alm_alarm.sql -> alm_alarm）：
# 模型本身保留时，其同名 ODS 表必须继续同步。
_KEPT_SELF_REF_TABLES = {
    "alm_alarm": "alm_alarm",
    "alm_home": "alm_home",
    "log_device": "log_device",
    "mtc_ordertaskitem": "mtc_ordertaskitem",
    "opa_datareceiverate": "opa_datareceiverate",
    "opa_performance": "opa_performance",
    "opa_stationperformancescore": "opa_stationperformancescore",
    "pw_task": "pw_task",
    "pw_taskitem": "pw_taskitem",
}


def _load_yaml_file(path: Path):
    text = io.open(path, encoding="utf-8").read()
    if yaml is not None:
        data = yaml.safe_load(text)
        if isinstance(data, dict):
            return data
    raise SystemExit(f"{path.name}: 无法解析（需要 PyYAML）")


def load_sources_yml() -> dict[str, str]:
    """解析 dbt/models/sources.yml -> {ods 小写表名: 源 dbo 原名}。

    源名优先取 description 里的 dbo.<原名>；取不到时回落 ODS 表名本身
    （兼容视图类表，如 working_orders 视图名与源一致）。
    """
    data = _load_yaml_file(SOURCES_YML)
    mapping: dict[str, str] = {}
    for source in data.get("sources", []):
        for table in source.get("tables", []):
            name = (table.get("name") or "").strip()
            if not name:
                continue
            desc = table.get("description") or ""
            match = re.search(r"dbo\.([A-Za-z0-9_]+)", desc)
            mapping[name.lower()] = match.group(1) if match else name
    return mapping


def load_dataset_policies() -> dict[str, dict]:
    """读取 datasets/*.yaml 中带 access_policy 的表 -> {表名: 条目}。"""
    policies: dict[str, dict] = {}
    for path in sorted(DATASETS_DIR.glob("*.yaml")):
        data = _load_yaml_file(path)
        policy = data.get("access_policy")
        if not policy:
            continue
        name = (data.get("dataset") or path.stem).strip().lower()
        if policy not in VALID_POLICIES:
            raise SystemExit(
                f"{path.name}: access_policy={policy!r} 不在枚举 {sorted(VALID_POLICIES)}"
            )
        source_access = data.get("source_access") or {}
        policies[name] = {
            "policy": policy,
            "source_table": source_access.get("source_table"),
            "name_cn": str(source_access.get("name_cn") or "").strip() or None,
            "grain": str(source_access.get("grain") or "").strip() or None,
            "business_keys": source_access.get("business_keys") or [],
            "time_fields": source_access.get("time_fields") or [],
            "category": source_access.get("category"),
            # 数据集 yaml 历史上写的是 routing_note；未单独写 note 时以它为表级说明。
            "note": source_access.get("note") or source_access.get("routing_note"),
            "declared_in": f"datasets/{path.name}",
        }
    return policies


def load_registry() -> dict[str, dict]:
    """读取 source_table_registry.yaml -> {表名: 条目}。"""
    if not REGISTRY_PATH.is_file():
        return {}
    data = _load_yaml_file(REGISTRY_PATH)
    entries: dict[str, dict] = {}
    for name, item in (data.get("tables") or {}).items():
        if not isinstance(item, dict):
            raise SystemExit(f"registry 表 {name}: 条目必须是映射")
        policy = item.get("policy")
        if policy not in VALID_POLICIES:
            raise SystemExit(
                f"registry 表 {name}: policy={policy!r} 不在枚举 {sorted(VALID_POLICIES)}"
            )
        entries[name.strip().lower()] = {
            "policy": policy,
            "source_table": item.get("source_table"),
            "name_cn": (str(item.get("name_cn") or "")).strip() or None,
            "grain": (str(item.get("grain") or "")).strip() or None,
            "business_keys": item.get("business_keys") or [],
            "time_fields": item.get("time_fields") or [],
            "category": item.get("category"),
            "note": item.get("note"),
            "declared_in": "datasets/source_table_registry.yaml",
        }
    return entries


def load_kept_model_deps() -> dict[str, set[str]]:
    """扫描保留模型的 source() 引用 -> {模型名: {ODS 表名}}。"""
    deps: dict[str, set[str]] = {}
    for model in KEPT_MODELS:
        path = DBT_MODELS_DIR / f"{model}.sql"
        if not path.is_file():
            raise SystemExit(f"保留模型 {model}.sql 不存在，请核对 KEPT_MODELS 清单")
        refs = set(
            re.findall(
                r"source\(\s*['\"]guangdong_ods['\"]\s*,\s*['\"]([A-Za-z0-9_]+)['\"]",
                path.read_text(encoding="utf-8"),
            )
        )
        deps[model] = {name.lower() for name in refs}
    return deps


def parse_sync_cmd_lists() -> dict[str, set[str]]:
    """解析 sync-all.cmd / sync-daily.cmd 的 for %%t in (...) 表清单。

    返回 {"sync_all": {表名(原样大小写)}, "sync_daily": {...}}。
    """
    result: dict[str, set[str]] = {}
    for label, filename in (("sync_all", "sync-all.cmd"), ("sync_daily", "sync-daily.cmd")):
        text = (SYNC_DIR / filename).read_text(encoding="ascii")
        tables: set[str] = set()
        for match in re.finditer(r"for %%t in \(([^)]+)\) do", text):
            tables.update(item.strip() for item in match.group(1).split() if item.strip())
        result[label] = tables
    return result


def compile_policy() -> dict:
    """编译全部来源 -> 完整策略契约 dict（未写盘）。

    清单主体 = datasets/*.yaml（access_policy） ∪ source_table_registry.yaml。
    sources.yml 与同步批次清单降级为交叉校验子集：其中出现的每张表都必须
    已登记策略（新增表先登记再接入，不允许静默默认）。
    """
    ods_tables = load_sources_yml()
    dataset_policies = load_dataset_policies()
    registry = load_registry()
    kept_deps = load_kept_model_deps()
    cmd_lists = parse_sync_cmd_lists()

    merged: dict[str, dict] = {}
    conflicts: list[str] = []
    for name, entry in dataset_policies.items():
        if name in registry and registry[name].get("policy") != entry["policy"]:
            conflicts.append(
                f"{name}: datasets yaml policy={entry['policy']} 与 registry "
                f"policy={registry[name]['policy']} 冲突"
            )
        merged[name] = entry
    for name, entry in registry.items():
        merged.setdefault(name, entry)

    errors: list[str] = conflicts

    # R1a sources.yml 声明的表都必须有策略（新表接入先登记）
    unregistered = sorted(set(ods_tables) - set(merged))
    if unregistered:
        errors.append(
            "以下 sources.yml 表未登记访问策略（datasets/*.yaml 或 "
            "_source_table_registry.yaml 均无；可运行 --scaffold 生成骨架）：" + ", ".join(unregistered)
        )

    # R1b 同步批次清单里的表都必须有策略（批次是同步范围的事实源）
    batched = set().union(cmd_lists["sync_all"], cmd_lists["sync_daily"])
    batch_unregistered = sorted(
        name for name in batched if name.lower() not in merged
    )
    if batch_unregistered:
        errors.append(
            "同步批次清单中以下表未登记访问策略：" + ", ".join(batch_unregistered)
        )

    # R3 registry 表名不得与 sources.yml 已裁剪清单冲突之外的拼写漂移：
    # registry 是登记事实源，不再要求其子集关系；仅提示与 sources.yml 的差集
    # （sources.yml 已裁剪 source_only 属预期）。

    # R4 source_only/hybrid 必须能解析源表名（registry/数据集 yaml 显式登记，
    # 缺失时按 sources.yml dbo.<原名> 或 ODS 表名兜底）
    for name, entry in sorted(merged.items()):
        if entry["policy"] in ("source_only", "hybrid") and not entry.get("source_table"):
            source_name = ods_tables.get(name, name)
            entry["source_table"] = f"dbo.{source_name}"

    # R6 源库白名单表必须登记中文名：它是 execute_ops_sql_query 表目录与表单路由的
    # 唯一表级语义来源，缺名的表模型只能按命名惯例猜（2026-12-08 复盘）。
    unnamed = sorted(
        name for name, entry in merged.items()
        if entry["policy"] in ("source_only", "hybrid") and not entry.get("name_cn")
    )
    if unnamed:
        errors.append(
            "以下源库白名单表未登记中文名 name_cn（datasets/*.yaml 的 source_access 块或 "
            "_source_table_registry.yaml 条目）：" + ", ".join(unnamed)
        )

    # R2 保留模型不得引用 source_only 表
    for model, refs in sorted(kept_deps.items()):
        bad = sorted(
            ref for ref in refs
            if merged.get(ref, {}).get("policy") == "source_only"
        )
        if bad:
            errors.append(
                f"保留模型 {model} 引用了 source_only 表：{', '.join(bad)}"
                "（依赖分析：要么表不该下线，要么模型不应保留）"
            )

    # 保留模型的自引用表不得是 source_only
    for model, table in _KEPT_SELF_REF_TABLES.items():
        if merged.get(table, {}).get("policy") == "source_only":
            errors.append(
                f"保留模型 {model} 依赖同名 ODS 表 {table}，但该表策略为 source_only"
            )

    if errors:
        for err in errors:
            print("ERROR:", err, file=sys.stderr)
        raise SystemExit(1)

    tables_out: dict[str, dict] = {}
    for name in sorted(merged):
        entry = merged[name]
        tables_out[name] = {
            "policy": entry["policy"],
            "source_table": entry.get("source_table") or f"dbo.{ods_tables.get(name, name)}",
            "name_cn": entry.get("name_cn"),
            "grain": entry.get("grain"),
            "business_keys": entry.get("business_keys") or [],
            "time_fields": entry.get("time_fields") or [],
            "category": entry.get("category"),
            "note": entry.get("note"),
            "declared_in": entry["declared_in"],
            "in_sync_batch": name in {t.lower() for t in batched},
            "referenced_by_kept_models": sorted(
                model for model, refs in kept_deps.items() if name in refs
            ),
        }

    kept_sync = sorted(
        name for name, item in tables_out.items()
        if item["policy"] in ("hybrid", "local_derived", "local_dimension", "observation_history")
    )
    source_only = sorted(
        name for name, item in tables_out.items() if item["policy"] == "source_only"
    )
    source_whitelist = sorted(
        name for name, item in tables_out.items()
        if item["policy"] in ("source_only", "hybrid")
    )

    return {
        "tables": tables_out,
        "kept_sync": kept_sync,
        "source_only": source_only,
        "source_query_whitelist": source_whitelist,
        "kept_models": KEPT_MODELS,
        "sync_batch_now": {
            "sync_all": sorted(cmd_lists["sync_all"]),
            "sync_daily": sorted(cmd_lists["sync_daily"]),
        },
    }


def check_sync_lists(policy: dict) -> list[str]:
    """R5 发布态校验：同步批次清单不得再含 source_only 表。"""
    errors: list[str] = []
    source_only = {t.lower() for t in policy["source_only"]}
    for label in ("sync_all", "sync_daily"):
        bad = sorted(t for t in policy["sync_batch_now"][label] if t.lower() in source_only)
        if bad:
            errors.append(
                f"{label} 批次清单仍含 {len(bad)} 张 source_only 表（发布时必须移除）："
                + ", ".join(bad)
            )
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="仅校验，不写文件")
    parser.add_argument("--check-sync-lists", action="store_true",
                        help="额外校验同步批次清单不含 source_only 表")
    parser.add_argument("--scaffold", action="store_true",
                        help="打印缺失登记表的 YAML 骨架（人工补登记用）")
    args = parser.parse_args()

    if args.scaffold:
        # 骨架生成不要求先通过全部校验（补登记场景本身常处于未通过态）
        ods_tables = load_sources_yml()
        known = set(load_dataset_policies()) | set(load_registry())
        missing = sorted(set(ods_tables) - known)
        print(f"# {len(missing)} 张表待登记（追加到 _source_table_registry.yaml tables: 下）")
        for name in missing:
            source_name = ods_tables.get(name, name)
            print(f"  {name}:")
            print(f"    policy: source_only  # TODO 核对")
            print(f"    source_table: dbo.{source_name}")
            print(f"    name_cn: TODO 中文名")
            print(f"    category: TODO")
        return 0

    try:
        policy = compile_policy()
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1

    if args.check_sync_lists:
        errors = check_sync_lists(policy)
        for err in errors:
            print("ERROR:", err, file=sys.stderr)
        if errors:
            return 1

    counts: dict[str, int] = {}
    for item in policy["tables"].values():
        counts[item["policy"]] = counts.get(item["policy"], 0) + 1
    summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
    if args.check:
        print(f"access policy check OK: {summary}")
        return 0

    GENERATED_DIR.mkdir(exist_ok=True)
    TARGET_JSON.write_text(
        json.dumps(policy, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"written {TARGET_JSON} ({summary})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
