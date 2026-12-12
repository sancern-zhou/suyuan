"""把旧主库（DATABASE_URL 迁移前的远端库）中的应用表回补到新主库。

用于主库迁移收尾（见同目录 README.md）：主库 DATABASE_URL 切换到本地后，把仍留在
远端库中的活跃应用表存量数据 upsert 过来。默认覆盖 TABLES 配置的表（首页快捷提示词、
对话上传元数据、智能体路由审计、培训题库）；知识库表不迁移（KNOWLEDGE_DATABASE_URL
仍指向远端，含 PG 大对象原文件），本脚本默认拒绝它们。

环境变量：
  SRC_DATABASE_URL    源库（迁移前的旧主库，如远端 weather_db），
                      形如 postgresql://user:pass@host:5432/db（必填）
  DST_DATABASE_URL    目标库（切换后的新主库）；未设置时依次读取
                      backend/.env.guangdong、backend/.env 的 DATABASE_URL

用法：
  python backfill_main_tables.py                     # 全量 upsert 默认表
  python backfill_main_tables.py --tables report_templates,report_packages
  python backfill_main_tables.py --truncate          # 先清空目标表再 COPY（精确镜像）
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

import asyncpg

HERE = Path(__file__).resolve().parent
BACKEND_DIR = HERE.parent.parent / "backend"

# key: 主键列（upsert 冲突键）；serial: True 时迁移后修正序列
# 2026-12-11 广东主库迁移盘点：其余远端有数据的表要么属知识库（保持远端），
# 要么是旧会话档案（早经 backfill_session_tables.py 本地化）或休眠/其他项目遗留，
# 均不迁移；新表名经 --tables 追加即可。
TABLES = {
    "coordinator_quick_prompts": dict(key="id", serial=True),
    "uploaded_files": dict(key="id", serial=False),
    "agent_route_decisions": dict(key="id", serial=False),
    "exam_questions": dict(key="id", serial=False),
}

# 知识库域表（含 PG Large Object 原文件），必须经 KNOWLEDGE_DATABASE_URL 体系迁移，
# 误用本脚本会造成主库/知识库数据分裂；注意对话上传元数据表 uploaded_files 不在此列，
# 它按 session_id 关联会话，属主库应用表
KB_TABLES = {"knowledge_bases", "documents", "knowledge_chunks",
             "knowledge_index_outbox"}


def _conn_kwargs(url: str, **extra):
    parsed = urlparse(url.replace("postgresql+asyncpg://", "postgresql://"))
    if not parsed.hostname:
        raise SystemExit(f"invalid database url: {url}")
    return dict(
        host=parsed.hostname,
        port=parsed.port or 5432,
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        database=(parsed.path or "/").lstrip("/"),
        **extra,
    )


def _env_database_url(path: Path) -> str:
    if not path.exists():
        return ""
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if key.strip() == "DATABASE_URL":
            return value.strip()
    return ""


def _dst_url() -> str:
    url = os.getenv("DST_DATABASE_URL", "").strip()
    if url:
        return url
    for env_file in (BACKEND_DIR / ".env.guangdong", BACKEND_DIR / ".env"):
        url = _env_database_url(env_file)
        if url:
            return url
    raise SystemExit("DST_DATABASE_URL is required (or backend/.env* DATABASE_URL)")


async def _cols(conn, table):
    rows = await conn.fetch(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name=$1 ORDER BY ordinal_position", table)
    return [r["column_name"] for r in rows]


async def _copy_table(src, dst, table, cfg, truncate: bool) -> int:
    """单表迁移：dst 列与 src 列取交集，逐行 upsert（truncate 模式则 COPY）。"""
    key = cfg["key"]
    dst_cols = await _cols(dst, table)
    src_cols = await _cols(src, table)
    if not dst_cols:
        raise SystemExit(f"table {table} missing on destination (run schema init first)")
    if not src_cols:
        raise SystemExit(f"table {table} missing on source")
    missing = set(dst_cols) - set(src_cols)
    if missing:
        print(f"{table}: warn dst-only columns skipped: {sorted(missing)}", flush=True)
    cols = [c for c in dst_cols if c in src_cols]
    if key not in cols:
        raise SystemExit(f"table {table}: key column {key} not present")
    col_list = ", ".join(cols)
    rows = await src.fetch(f"SELECT {col_list} FROM {table}")
    if truncate:
        await dst.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
        if rows:
            await dst.copy_records_to_table(table, records=rows, columns=cols)
    else:
        placeholders = ", ".join(f"${i+1}" for i in range(len(cols)))
        updates = ", ".join(f"{c}=EXCLUDED.{c}" for c in cols if c != key)
        sql = (f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) "
               f"ON CONFLICT ({key}) DO UPDATE SET {updates}")
        await dst.executemany(sql, [tuple(r) for r in rows])
    if cfg.get("serial"):
        seq = await dst.fetchval("SELECT pg_get_serial_sequence($1, $2)", table, key)
        if seq:
            await dst.execute(
                f"SELECT setval('{seq}', GREATEST(COALESCE((SELECT MAX({key}) FROM {table}), 1), 1))")
    return len(rows)


async def run(src, dst, tables, truncate: bool, retries: int = 3) -> None:
    for table in tables:
        cfg = TABLES[table]
        for attempt in range(1, retries + 1):
            try:
                count = await _copy_table(src, dst, table, cfg, truncate)
                print(f"{table}: {count} rows", flush=True)
                break
            except (asyncpg.PostgresError, OSError, ConnectionError) as exc:
                if attempt == retries:
                    raise
                print(f"{table}: attempt {attempt} failed ({type(exc).__name__}: {exc}), "
                      f"retry in 5s (unstable source)", flush=True)
                await asyncio.sleep(5)


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tables", default="", help="逗号分隔，默认全部配置表")
    parser.add_argument("--truncate", action="store_true",
                        help="先 TRUNCATE 目标表再 COPY（默认 upsert，可安全重跑）")
    parser.add_argument("--force", action="store_true",
                        help="允许知识库域表（默认拒绝，防止主库/知识库数据分裂）")
    args = parser.parse_args()

    tables = [t.strip() for t in args.tables.split(",") if t.strip()] or list(TABLES)
    unknown = [t for t in tables if t not in TABLES]
    if unknown:
        raise SystemExit(f"unknown tables: {unknown}; known: {list(TABLES)}")
    if not args.force:
        blocked = [t for t in tables if t in KB_TABLES or t.startswith("knowledge_")]
        if blocked:
            raise SystemExit(f"refusing knowledge-domain tables {blocked}: 知识库走 "
                             f"KNOWLEDGE_DATABASE_URL 体系迁移（migrate_knowledge_base_db.py），"
                             f"不经主库脚本；确需操作请加 --force")

    src = await asyncpg.connect(**_conn_kwargs(os.environ["SRC_DATABASE_URL"].strip(),
                                               statement_cache_size=0, timeout=600))
    dst = await asyncpg.connect(**_conn_kwargs(_dst_url(), statement_cache_size=0))
    try:
        await run(src, dst, tables, args.truncate)
    finally:
        await src.close()
        await dst.close()
    print("done", flush=True)


if __name__ == "__main__":
    if sys.version_info < (3, 9):
        raise SystemExit("python 3.9+ required")
    asyncio.run(main())
