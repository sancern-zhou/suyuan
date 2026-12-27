"""留出集来源对账 SQL：仓库里的文件必须能被同目录 runner 解析，且保持只读、同一快照。

不连库。连库重放由 runner 本身完成，文档引用的数字来自它的输出。
"""
from __future__ import annotations

import importlib.util
import pathlib
import re
import subprocess
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]
RECONCILE = REPO / "projects" / "jiangsu-ops" / "fault_reason_graph" / "reconcile"
RUNNER = RECONCILE / "run_holdout_source_reconcile.py"
SQL = RECONCILE / "holdout_source_reconcile.sql"
ODS_TABLES = {"mtc_working_order", "mtc_working_order_detail"}
WRITE_KEYWORDS = re.compile(
    r"\b(insert|update|delete|merge|drop|alter|create|truncate|grant|revoke|copy|call|do)\b", re.IGNORECASE
)


def _runner():
    spec = importlib.util.spec_from_file_location("holdout_source_reconcile", RUNNER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _statements():
    return _runner().parse_sql(SQL.read_text(encoding="utf-8"))


def test_sql_file_parses_into_unique_named_statements():
    statements = _statements()
    names = [name for name, _ in statements]
    assert len(statements) == 29
    assert len(set(names)) == len(names)
    assert all(re.fullmatch(r"q\d{2}_[a-z0-9_]+", name) for name in names)
    assert names == sorted(names, key=lambda name: name[:3])
    for _, sql in statements:
        assert sql.endswith(";")
        assert sql.upper().startswith(("SELECT", "WITH"))


def test_every_statement_is_read_only_and_touches_only_the_two_ods_tables():
    for name, sql in _statements():
        assert not WRITE_KEYWORDS.search(sql), name
        tables = set(re.findall(r'"jiangsu_ods"\."([a-z_]+)"', sql))
        assert tables <= ODS_TABLES, (name, tables)
        if name != "q25_db_now":  # 时钟查询不碰表；其余每条都要落到 ODS 表上
            assert tables, name


def test_effective_predicates_are_written_identically_wherever_the_scope_is_effective():
    """「有效」= 未作废 且 非空 且 非作废文本：用到该口径的语句子句逐字一致，避免口径漂移。"""
    for name, sql in _statements():
        if name[:3] in {"q11", "q12", "q14", "q15", "q27"}:
            assert "w.iscancel IS NOT TRUE" in sql
            assert "length(btrim(coalesce(d.submitremark, ''))) > 0" in sql
            assert "btrim(d.submitremark) <> '作废'" in sql, name


@pytest.mark.parametrize("text, fragment", [
    ("-- @q01_x\nSELECT 1;\n", "REPEATABLE READ READ ONLY"),
    ("BEGIN;\n-- @q01_x\nSELECT 1;\nCOMMIT;", "REPEATABLE READ READ ONLY"),
    ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n-- @q01_x\nSELECT 1;\n", "COMMIT"),
    ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\nSELECT 1;\n-- @q01_x\nSELECT 2;\nCOMMIT;", "第一条标记之前"),
    ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n-- @q01_x\nSELECT 1;\nCOMMIT;\n-- @q02_y\nSELECT 2;\n", "COMMIT 之后"),
    ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n-- @q01_x\nSELECT 1;\n-- @q01_x\nSELECT 2;\nCOMMIT;", "名称重复"),
    ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n-- @q01_x\n-- 只有注释\nCOMMIT;", "q01_x 为空"),
    ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n-- @q01_x\nSELECT 1\nCOMMIT;", "没有以分号结束"),
    ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n-- @q01_x\nSELECT 1\n-- @q02_y\nSELECT 2;\nCOMMIT;", "没有以分号结束"),
    ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n-- @q01_x\nSELECT 1;\n-- @q02_y\nSELECT 2;\n", "COMMIT 结尾"),
    ("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\nCOMMIT;", "没有解析到"),
])
def test_parser_rejects_files_that_would_not_replay_as_one_snapshot(text, fragment):
    with pytest.raises(ValueError, match=fragment):
        _runner().parse_sql(text)


def test_parser_skips_comments_and_keeps_statement_order():
    statements = _runner().parse_sql(
        "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;\n"
        "-- 总注释\n-- @q01_a\nSELECT 'a--b' AS s,  -- 行尾注释\n  1 AS n;  -- 行尾注释\n"
        "-- @q02_b\n-- 说明\nWITH t AS (SELECT 1)\nSELECT * FROM t;\nCOMMIT;\n"
    )
    assert [name for name, _ in statements] == ["q01_a", "q02_b"]
    assert statements[0][1] == "SELECT 'a--b' AS s,\n1 AS n;"
    assert statements[1][1] == "WITH t AS (SELECT 1)\nSELECT * FROM t;"


def test_list_mode_works_without_a_database():
    completed = subprocess.run(
        [sys.executable, str(RUNNER), "--list"], capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.split() == [name for name, _ in _statements()]
