# -*- coding: utf-8 -*-
"""Repository-only access-policy tests; no production DB/API connections."""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SYNC_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SYNC_DIR))

import gen_access_policy
import gen_ods_fallback_contract
import gen_source_readonly_grant
import sync_table
import access_policy_loader
from access_policy_loader import load_access_policy, require_sync_allowed


class AccessPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.policy = load_access_policy()
        cls.tables = cls.policy["tables"]

    def test_complete_273_object_universe(self):
        # 250 runtime SQL Server entries + 1 door API ODS input + 22 local dbt
        # datasets = 273.  No runtime/local name overlap is allowed.
        runtime_count = self.policy["runtime_evidence"]["logical_table_count"]
        local = set(self.policy["local_datasets"])
        self.assertEqual(runtime_count, 250)
        self.assertEqual(len(local), 22)
        self.assertIn("acs_door_records", self.tables)
        self.assertFalse(local & {name for name, e in self.tables.items() if e["origin"] == "sql_server"})
        self.assertEqual(len(self.tables), runtime_count + 1 + len(local))
        self.assertEqual(len(self.tables), 273)

    def test_counts_and_explicit_source_only_set(self):
        self.assertEqual(self.policy["counts"], {
            "source_only": 7,
            "hybrid": 25,
            "local_derived": 18,
            "local_dimension": 21,
            "observation_history": 202,
        })
        self.assertEqual(set(self.policy["source_only"]), {
            "bsd_supply", "mtc_dataentry", "mtc_dataentry_data", "mtc_fault",
            "opa_qcqa_deduction", "qc_historymonthresultoverview", "vdo_alarm",
        })

    def test_source_only_has_no_retained_consumer(self):
        for name in self.policy["source_only"]:
            entry = self.tables[name]
            self.assertFalse(entry["local_dataset"], name)
            self.assertFalse(entry["referenced_by_models"], name)
            self.assertFalse(entry["referenced_by_snapshots"], name)
            self.assertFalse(entry["referenced_by_cube"], name)
            self.assertFalse(entry["local_consumers"], name)
            self.assertFalse(entry["sync_batches"], name)

    def test_nonshard_original_facts_have_source_route(self):
        required = {
            "mot_alarm", "qc_his_result_2026", "qc_his_task_status_result_2026",
            "qc_his_run_log_result_2026", "qc_his_air_data_result_2026",
            "pw_task", "qc_task", "qa_standardmaterialstorage",
            "rf_ruleitem", "wfl_workflowtask",
        }
        direct = set(self.policy["source_query_whitelist"])
        self.assertTrue(required <= direct)
        self.assertEqual(len(direct), 32)
        for name in direct:
            entry = self.tables[name]
            self.assertIn(entry["policy"], {"source_only", "hybrid"})
            self.assertEqual(entry["origin"], "sql_server")
            self.assertFalse(entry["is_shard"], name)
            self.assertTrue(entry["source_db"] and entry["source_table"], name)
            self.assertTrue(entry["business_keys"], name)

    def test_observation_history_is_shards_and_door_only(self):
        observation = {
            name for name, entry in self.tables.items()
            if entry["policy"] == "observation_history"
        }
        shards = {name for name, entry in self.tables.items() if entry["is_shard"]}
        self.assertEqual(len(shards), 201)
        self.assertEqual(observation, shards | {"acs_door_records"})
        self.assertTrue(observation.isdisjoint(self.policy["source_query_whitelist"]))

    def test_every_retained_sync_has_batch_and_dbt_source(self):
        kept = set(self.policy["kept_sync"])
        self.assertEqual(len(kept), 244)  # 251 ODS inputs minus 7 source_only
        for name in kept:
            self.assertTrue(self.tables[name]["sync_batches"], name)
        for batch, members in self.policy["sync_batch_now"].items():
            self.assertFalse(set(members) & set(self.policy["source_only"]), batch)
        errors = gen_access_policy.validate_sync_artifacts(self.policy)
        self.assertEqual(errors, [])

    def test_fallback_and_grant_manifest_are_consistent(self):
        plan = gen_ods_fallback_contract.build_plan()
        self.assertEqual(len(plan["fallback"]), 11)
        self.assertEqual(len(plan["source_direct"]), 32)
        self.assertEqual(plan["local_gap"], [])
        self.assertEqual(plan["source_direct_gap"], [])
        self.assertFalse(set(plan["fallback"]) & set(plan["source_direct"]))
        self.assertNotIn("acs_door_records", plan["fallback"])
        self.assertFalse(any(self.tables[name]["is_shard"] for name in plan["fallback"]))
        manifest_path = SYNC_DIR / "generated" / "ods_fallback_grants.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["tables"], plan["fallback"])
        self.assertEqual(manifest["policy_revision"], self.policy["policy_revision"])

    def test_alarm_rule_zone_dimension_stays_a_local_fallback_table(self):
        # alm_rule.stationid holds applied zone codes; the zone→station map must
        # stay a synced local dimension so rule coverage can be joined locally.
        name = "bsd_regiondistrict_station"
        entry = self.tables[name]
        self.assertEqual(entry["policy"], "local_dimension")
        self.assertEqual(entry["source_db"], "air_province_bsd")
        self.assertEqual(entry["access_routes"], ["local_ods_fallback"])
        self.assertEqual(
            entry["sync_batches"], ["sync_daily_check", "sync_daily_full"]
        )
        self.assertIn(name, self.policy["kept_sync"])
        self.assertIn(name, self.policy["kept_snapshots"])
        self.assertIn(name, gen_ods_fallback_contract.build_plan()["fallback"])
        self.assertIn("alm_rule", gen_ods_fallback_contract.build_plan()["fallback"])

    def test_source_reader_grant_is_minimal_and_dry_run(self):
        _policy, groups = gen_source_readonly_grant.selected_objects()
        self.assertEqual(sum(map(len, groups.values())), 32)
        self.assertEqual(set(groups), {
            "opa_product_data", "air_province_data", "air_province_bsd",
        })
        content = gen_source_readonly_grant.render()
        self.assertIn(':setvar DryRun "true"', content)
        self.assertEqual(content.count("GRANT SELECT ON OBJECT::"), 32)
        executable = [line for line in content.splitlines() if not line.lstrip().startswith("--")]
        self.assertFalse(any("db_datareader" in line for line in executable))
        self.assertFalse(any("alarmlog_" in line or "integrated_h_" in line for line in executable))

    def test_runtime_layout_check_works_without_backend_tree(self):
        # Deployed runtime copy (E:\Tools\suyuan-jiangsu\sync) has no backend
        # tree and is shallower than the repo; --check/--grant must still work
        # because sync-daily.cmd and dq_check.py invoke it from there.
        tmp = Path(tempfile.mkdtemp(prefix="odsrt_"))
        try:
            rt_sync = tmp / "rt" / "sync"
            (rt_sync / "generated").mkdir(parents=True)
            shutil.copy2(SYNC_DIR / "gen_ods_fallback_contract.py", rt_sync)
            shutil.copy2(SYNC_DIR / "access_policy_loader.py", rt_sync)
            for name in (
                "access_policy.json", "ods_fallback_contract.txt", "ods_fallback_grants.json"
            ):
                shutil.copy2(SYNC_DIR / "generated" / name, rt_sync / "generated" / name)
            shutil.copytree(
                SYNC_DIR / "datasets", rt_sync / "datasets",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            shutil.copytree(
                SYNC_DIR.parent / "dbt" / "models", tmp / "rt" / "dbt" / "models",
                ignore=shutil.ignore_patterns("__pycache__"),
            )
            script = str(rt_sync / "gen_ods_fallback_contract.py")
            proc = subprocess.run(
                [sys.executable, script, "--check"], cwd=str(rt_sync),
                capture_output=True, timeout=60,
            )
            output = (proc.stdout + proc.stderr).decode("utf-8", errors="replace")
            self.assertEqual(proc.returncode, 0, output)
            self.assertIn("ODS fallback OK", output)
            refuse = subprocess.run(
                [sys.executable, script], cwd=str(rt_sync),
                capture_output=True, timeout=60,
            )
            self.assertEqual(refuse.returncode, 2)
            self.assertIn("requires the repository sync directory",
                          refuse.stderr.decode("utf-8", errors="replace"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_sync_gate_fails_closed(self):
        with patch.object(access_policy_loader, "POLICY_PATH", SYNC_DIR / "generated" / "does_not_exist.json"):
            with self.assertRaises(SystemExit):
                access_policy_loader.load_access_policy()
        with self.assertRaises(SystemExit):
            require_sync_allowed("brand_new_unregistered_table", self.policy)
        with self.assertRaises(SystemExit):
            require_sync_allowed("bsd_supply", self.policy)
        self.assertEqual(
            require_sync_allowed("mtc_working_order", self.policy)["policy"], "hybrid"
        )

    def test_sync_engine_rejects_before_loading_runtime_config(self):
        with patch.object(sync_table, "load_config") as load_config:
            with self.assertRaises(SystemExit):
                asyncio.run(sync_table.run_sync("brand_new_unregistered_table", False))
            with self.assertRaises(SystemExit):
                asyncio.run(sync_table.run_sync("bsd_supply", False))
            load_config.assert_not_called()

    def test_policy_contains_no_credentials_or_sql_predicates(self):
        text = json.dumps(self.policy, ensure_ascii=False).lower()
        for marker in ("postgresql://", "pwd=", "password=", "secret=", " where ", "initial_where_tpl"):
            self.assertNotIn(marker, text)
        forbidden_keys = {"password", "dsn", "server", "user", "token", "secret", "columns", "where"}
        for entry in self.tables.values():
            self.assertFalse(forbidden_keys & set(entry))

    def test_maintenance_commands_default_to_no_connection_dry_run(self):
        script = SYNC_DIR / "maintenance" / "source_only_maintenance.py"
        for operation in ("cleanup", "rollback"):
            proc = subprocess.run(
                [sys.executable, str(script), operation],
                check=False, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn("DRY-RUN", proc.stdout)
            self.assertIn("no database/API connection", proc.stdout)

    def test_confirmation_examples_cover_all_source_only_tables(self):
        for filename in ("cleanup_confirmation.example.json", "rollback_confirmation.example.json"):
            path = SYNC_DIR / "maintenance" / filename
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual({item["name"] for item in data["tables"]}, set(self.policy["source_only"]))
            self.assertTrue(all("window_start" in item and "window_end" in item for item in data["tables"]))
            self.assertTrue(all("approved_source_deletions" in item for item in data["tables"]))


if __name__ == "__main__":
    unittest.main()
