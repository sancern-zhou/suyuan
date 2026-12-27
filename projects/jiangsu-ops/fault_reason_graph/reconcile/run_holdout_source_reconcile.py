# -*- coding: utf-8 -*-
"""同一快照下重放留出集来源对账 SQL（只读，只输出计数）。

用法（任意目录）：

    python run_holdout_source_reconcile.py                 # 连库执行，结果 JSON 打到标准输出
    python run_holdout_source_reconcile.py --list          # 只列出语句名称，不连库、不需要数据库依赖
    python run_holdout_source_reconcile.py --out 结果.json  # 另存一份

连库执行需要解释器装了 asyncpg 与 python-dotenv（即后端 conda 环境）。连接串取自项目环境文件里的
``OPS_MART_DATABASE_URL``，默认是本仓库的 ``backend/.env.jiangsu-ops``；换部署机用 ``--env-file``
指定本项目的环境文件。

全部语句在一个 REPEATABLE READ READ ONLY 事务里执行，所以文档引用的一组数字来自同一快照。
每条语句包一层 savepoint：单条出错只记录该条，其余照常执行，但脚本最终以非零状态退出——
失败不会被当成结果。标准输出只有计数、状态码与时间，不含工单内容、连接串或凭据。
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import pathlib
import re
import sys
from urllib.parse import urlparse

HERE = pathlib.Path(__file__).resolve().parent
DEFAULT_SQL = HERE / "holdout_source_reconcile.sql"
# reconcile → fault_reason_graph → jiangsu-ops → projects → 仓库根
REPO_ROOT = HERE.parents[3]
DEFAULT_ENV = REPO_ROOT / "backend" / ".env.jiangsu-ops"
ENV_KEY = "OPS_MART_DATABASE_URL"
STATEMENT_TIMEOUT_SECONDS = 120

_MARKER = re.compile(r"^--\s*@([A-Za-z0-9_]+)\s*$")
_REQUIRED_BEGIN = "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"


def _strip_inline_comment(line: str) -> str:
    """去掉行尾的 ``-- 注释``；字符串字面量里的 ``--`` 不算注释。"""
    in_string = False
    for index, char in enumerate(line):
        if char == "'":
            in_string = not in_string  # '' 是转义引号，翻转两次仍回到字符串内
        elif char == "-" and line[index:index + 2] == "--" and not in_string:
            return line[:index].rstrip()
    return line


def parse_sql(text: str) -> list[tuple[str, str]]:
    """按 ``-- @名称`` 标记切出语句，返回 ``(名称, SQL)``，顺序与文件一致。

    文件头尾的 BEGIN / COMMIT 只服务于 psql 整体重放；这里校验它们存在
    （否则用 psql 重放就不是同一快照），执行时由本脚本自己管理事务。
    """
    statements: list[tuple[str, str]] = []
    name: str | None = None
    buffer: list[str] = []
    saw_begin = False
    saw_commit = False

    def flush() -> None:
        if name is not None:
            sql = "\n".join(buffer).strip()
            if not sql:
                raise ValueError(f"语句 {name} 为空")
            if not sql.endswith(";"):
                raise ValueError(f"语句 {name} 没有以分号结束")
            statements.append((name, sql))
        buffer.clear()

    for raw in text.splitlines():
        line = raw.strip()
        marker = _MARKER.match(line)
        if marker:
            if saw_commit:
                raise ValueError("COMMIT 之后不能再有语句")
            flush()
            name = marker.group(1)
            continue
        if line.startswith("--") or not line:
            continue
        upper = line.upper()
        if name is None:
            # 文件头尾：只允许 BEGIN / COMMIT，且事务必须是可重复读的只读事务。
            if upper.startswith("BEGIN"):
                if _REQUIRED_BEGIN not in upper:
                    raise ValueError("文件头的事务必须是 REPEATABLE READ READ ONLY")
                saw_begin = True
            elif upper.startswith("COMMIT"):
                saw_commit = True
            else:
                raise ValueError(f"第一条标记之前出现了语句：{line[:40]}")
            continue
        if upper.startswith(("COMMIT", "BEGIN")):
            raise ValueError(f"语句 {name} {'为空' if not buffer else '没有以分号结束'}")
        line = _strip_inline_comment(line)
        if not line:
            continue
        buffer.append(line)
        if line.endswith(";"):
            flush()
            name = None
    flush()
    if not statements:
        raise ValueError("没有解析到任何 `-- @名称` 语句")
    if not (saw_begin and saw_commit):
        raise ValueError("文件必须以 REPEATABLE READ READ ONLY 事务开头、以 COMMIT 结尾，psql 重放才是同一快照")
    names = [n for n, _ in statements]
    if len(set(names)) != len(names):
        raise ValueError("语句名称重复")
    return statements


def _dsn(url: str) -> str:
    """去掉 SQLAlchemy 的驱动后缀，交给 asyncpg。不打印。"""
    cleaned = url.replace("+psycopg2", "").replace("+asyncpg", "")
    parsed = urlparse(cleaned)
    return f"postgresql://{parsed.username}:{parsed.password}@{parsed.hostname}:{parsed.port or 5432}{parsed.path}"


def _plain(value):
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    return value


async def run(dsn: str, statements: list[tuple[str, str]]) -> dict:
    import asyncpg

    result: dict = {"results": {}, "failed": []}
    conn = await asyncpg.connect(dsn, timeout=20)
    try:
        await conn.execute("SET default_transaction_read_only = on")
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            await conn.execute(f"SET LOCAL statement_timeout = '{STATEMENT_TIMEOUT_SECONDS}s'")
            status = await conn.fetchrow(
                "SELECT current_setting('transaction_isolation') AS isolation, now() AS db_now"
            )
            result["snapshot"] = {
                "db_now": _plain(status["db_now"]),
                "isolation": status["isolation"],
                "read_only": True,
            }
            for name, sql in statements:
                # savepoint：单条出错只回滚这一条，外层快照事务继续。
                try:
                    async with conn.transaction():
                        rows = await conn.fetch(sql)
                        columns = list(rows[0].keys()) if rows else []
                        result["results"][name] = {
                            "columns": columns,
                            "rows": [[_plain(v) for v in row.values()] for row in rows],
                        }
                except Exception as exc:  # noqa: BLE001
                    result["results"][name] = None
                    result["failed"].append({"name": name, "error": f"{type(exc).__name__}: {str(exc)[:160]}"})
    finally:
        await conn.close()
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="同一快照下重放留出集来源对账 SQL（只读，只输出计数）")
    parser.add_argument("--sql", default=str(DEFAULT_SQL), help="对账 SQL 文件")
    parser.add_argument("--env-file", default=str(DEFAULT_ENV), help="本项目环境文件（含 OPS_MART_DATABASE_URL）")
    parser.add_argument("--out", default="", help="结果另存为 JSON 文件")
    parser.add_argument("--list", action="store_true", help="只列出语句名称，不连库")
    args = parser.parse_args(argv)

    statements = parse_sql(pathlib.Path(args.sql).read_text(encoding="utf-8"))
    if args.list:
        for name, _ in statements:
            print(name)
        return 0

    from dotenv import dotenv_values

    url = dotenv_values(args.env_file).get(ENV_KEY) or ""
    if not url:
        print(f"环境文件里没有 {ENV_KEY}：{args.env_file}", file=sys.stderr)
        return 2
    result = asyncio.run(run(_dsn(url), statements))
    result["sql_file"] = pathlib.Path(args.sql).name
    result["run_at_local"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    result["statement_count"] = len(statements)
    text = json.dumps(result, ensure_ascii=False, indent=1, default=str)
    if args.out:
        pathlib.Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 2 if result["failed"] else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
