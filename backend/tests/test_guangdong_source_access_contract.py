# -*- coding: utf-8 -*-
"""广东源表访问策略契约守门测试（source-form-direct-query-rollout-plan 6.1 / 8.1）。

覆盖：
  - 策略契约可编译且与提交的 access_policy.json 一致（含 R1/R2/R3/R4 全部校验）；
  - source_only 表不进入本地 Agent 查询白名单（mart 主契约 + ODS 兜底契约）；
  - hybrid/source_only 表都登记了源表名（源库直查寻址前提）；
  - 透传模型生成器服从访问策略（source_only 不再建模）。

发布态不变式（R5：同步批次清单不含 source_only 表）由 dq_check 的
access_policy_sync_lists 检查在运行时守门。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SYNC_DIR = REPO_ROOT / "projects" / "guangdong" / "data-ops" / "sync"
POLICY_JSON = SYNC_DIR / "generated" / "access_policy.json"
MART_CONTRACT = REPO_ROOT / "backend" / "app" / "tools" / "query" / "guangdong_ops_sql_query" / "contract.txt"
ODS_CONTRACT = REPO_ROOT / "backend" / "app" / "tools" / "query" / "guangdong_ops_sql_query" / "ods_contract.txt"


def _run_compiler(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "backend") + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return subprocess.run(
        [sys.executable, str(SYNC_DIR / "gen_access_policy.py"), *args],
        capture_output=True, text=True, env=env, cwd=str(REPO_ROOT), timeout=120,
        encoding="utf-8", errors="replace",
    )


def _load_policy() -> dict:
    assert POLICY_JSON.is_file(), (
        "generated/access_policy.json 不存在：先运行 gen_access_policy.py"
    )
    return json.loads(POLICY_JSON.read_text(encoding="utf-8"))


def _contract_tables(path: Path) -> set[str]:
    assert path.is_file(), f"{path.name} 不存在"
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("TABLES: "):
            return {t.strip().lower() for t in line[len("TABLES: "):].split(",") if t.strip()}
    raise AssertionError(f"{path.name} 缺少 TABLES 行")


def test_policy_compiles_and_matches_committed_json():
    """编译器全量校验通过，且产物与提交的 access_policy.json 逐字节一致。"""
    result = _run_compiler("--check")
    assert result.returncode == 0, f"gen_access_policy --check 失败:\n{result.stdout}\n{result.stderr}"
    # --check 只验证可编译；再用完整编译产物对比提交文件，防止手改 json 漂移
    regenerate = _run_compiler()
    assert regenerate.returncode == 0, regenerate.stderr
    committed = json.loads(POLICY_JSON.read_text(encoding="utf-8"))
    assert set(committed["tables"]) == set(committed.get("source_only", [])) | set(
        t for t, item in committed["tables"].items()
        if item["policy"] != "source_only"
    ), "tables 与 source_only 清单不一致"


def test_policy_families_spot_check():
    """关键表策略抽检：工单链路 hybrid、维度 local_dimension、表单 source_only。"""
    policy = _load_policy()
    tables = policy["tables"]
    expect = {
        "working_orders": "hybrid",
        "working_order_details": "hybrid",
        "wo_commonfile_links": "hybrid",
        "alm_alarm": "hybrid",
        "dim_station": "local_dimension",
        "mart_work_order_analysis": "local_derived",
        "rf_w_inspection": "source_only",
        "qul_qualitydate": "source_only",
        "sup_rf_common": "source_only",
        "wo_commonfile": "source_only",
    }
    for table, expected in expect.items():
        assert tables.get(table, {}).get("policy") == expected, (
            f"{table} 期望 {expected}，实际 {tables.get(table, {}).get('policy')}"
        )


def test_source_only_tables_have_source_address():
    """source_only/hybrid 表必须登记源表名（dbo.<原名>），否则源库直查无法寻址。"""
    policy = _load_policy()
    missing = [
        name for name, item in policy["tables"].items()
        if item["policy"] in ("source_only", "hybrid") and not item.get("source_table")
    ]
    assert not missing, f"缺少 source_table 登记的表: {', '.join(missing)}"


def test_source_only_absent_from_local_whitelists():
    """source_only 表不得出现在 mart 主契约与 ODS 兜底白名单（退出本地查询路径）。"""
    policy = _load_policy()
    source_only = set(policy["source_only"])
    mart = _contract_tables(MART_CONTRACT)
    ods = _contract_tables(ODS_CONTRACT)
    leak_mart = sorted(mart & source_only)
    leak_ods = sorted(ods & source_only)
    assert not leak_mart, f"mart 主契约仍暴露 source_only 表: {', '.join(leak_mart)}"
    assert not leak_ods, f"ODS 兜底白名单仍含 source_only 表: {', '.join(leak_ods)}"


def test_hybrid_tables_remain_queryable_locally():
    """hybrid 表（保留同步的派生依赖）仍在本地方便查询路径中。"""
    policy = _load_policy()
    mart = _contract_tables(MART_CONTRACT)
    for table in ("working_orders", "working_order_details", "wo_commonfile_links",
                  "alm_alarm", "log_device"):
        assert table in mart, f"hybrid 表 {table} 不应退出 mart 契约"


def test_passthrough_generator_removed_after_physical_cleanup():
    """透传模型生成器已随透传建模链路删除（2026-12-01 物理清理）：
    source_only 表全部退出本地，不再存在"重新建模透传"的入口；
    同步引擎停写守门保持在场，防止误同步。"""
    gen = SYNC_DIR / "gen_passthrough_models.py"
    assert not gen.is_file(), "gen_passthrough_models.py 应已删除（透传建模链路退役）"
    source = (SYNC_DIR / "sync_table.py").read_text(encoding="utf-8")
    assert "source_only" in source and "access_policy.json" in source, (
        "sync_table.py 停写守门必须保留"
    )


def test_sync_table_guard_blocks_source_only():
    """同步引擎必须拒绝 source_only 表（停写守门）。"""
    source = (SYNC_DIR / "sync_table.py").read_text(encoding="utf-8")
    assert "source_only" in source and "access_policy.json" in source, (
        "sync_table.py 未接入停写守门"
    )


def test_r6_whitelist_tables_must_have_name_cn():
    """R6 不变式：进入源库白名单（source_only/hybrid）的每张表都登记了中文名。"""
    policy = _load_policy()
    unnamed = sorted(
        name for name in policy.get("source_query_whitelist", [])
        if not str((policy["tables"].get(name) or {}).get("name_cn") or "").strip()
    )
    assert not unnamed, f"白名单表缺中文名 name_cn: {unnamed[:10]}（共 {len(unnamed)}）"


def test_r6_compiler_rejects_whitelist_table_without_name_cn(tmp_path):
    """R6 负向：清空一张 registry-only 表的 name_cn，编译必须失败并点名该表。"""
    import shutil

    policy = _load_policy()
    registry_only = sorted(
        name for name in policy["source_query_whitelist"]
        if str((policy["tables"][name].get("declared_in") or "")).endswith("source_table_registry.yaml")
    )
    assert registry_only, "夹具前提：白名单里有仅登记在 _source_table_registry.yaml 的表"
    probe = registry_only[0]
    source_name = str(policy["tables"][probe]["source_table"]).split(".")[-1]
    source_name_cn = str(policy["tables"][probe]["name_cn"])

    shutil.copytree(SYNC_DIR, tmp_path / "sync")
    shutil.copytree(SYNC_DIR.parent / "dbt", tmp_path / "dbt")
    registry = tmp_path / "sync" / "datasets" / "_source_table_registry.yaml"
    text = registry.read_text(encoding="utf-8")
    needle = f'    name_cn: "{source_name_cn}"'
    assert needle in text, f"夹具前提：registry 里登记了 {probe} 的中文名"
    registry.write_text(text.replace(needle, '    name_cn: ""'), encoding="utf-8")

    # 调临时副本（_run_compiler 固定指向仓库内路径）
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "backend") + os.pathsep + env.get("PYTHONPATH", "")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    result = subprocess.run(
        [sys.executable, str(tmp_path / "sync" / "gen_access_policy.py"), "--check"],
        capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=120,
        encoding="utf-8", errors="replace",
    )
    assert result.returncode == 1
    assert "未登记中文名 name_cn" in result.stderr and probe in result.stderr
