# -*- coding: utf-8 -*-
"""诊断图谱阶段 B 离线重放：对库里的真实事件跑一遍影子预检索，只产出记录，不碰线上任何状态。

与线上派发钩子调用同一个预检索函数、同一份映射表与知识资产，区别只是输入来自历史事件、
输出写到指定目录而不是 data registry。用来在打开线上影子开关之前回答：现在的知识资产和
映射表对真实线索能覆盖多少、缺口在哪、耗时与长度是否在预算内。

用法（仓库根或任意目录）：

    python shadow_replay.py --since 2026-11-01 --until 2026-12-28 --out <空目录> [--asset 文件名] [--allow-unreleased]

- 只读：事件在 REPEATABLE READ READ ONLY 事务里一次取出；不写库、不写 registry、不发任何请求。
- 输出目录只有计数型汇总与逐事件记录（事件号、线索 ID、现象/原因 ID、命中关系 ID、摘要文本），
  不含站点名称、人员或告警正文。
- 知识资产未发布（草稿或合成样例）时必须显式加 ``--allow-unreleased``，每条记录都会带 ``asset.released=false``。
  这是离线开发测量，不是线上影子，不能当作已发布知识的效果。

独立进程里要先 ``import app.tools``，否则服务模块会导入成环。
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import hashlib
import json
import pathlib
import sys
from urllib.parse import urlparse

HERE = pathlib.Path(__file__).resolve().parent
BACKEND = HERE.parents[3] / "backend"
sys.path.insert(0, str(BACKEND))
sys.stdout.reconfigure(encoding="utf-8")


def _load_env(path: pathlib.Path) -> dict:
    from dotenv import dotenv_values

    return dotenv_values(str(path))


def _dsn(url: str) -> str:
    p = urlparse(url.replace("+psycopg2", "").replace("+asyncpg", ""))
    return f"postgresql://{p.username}:{p.password}@{p.hostname}:{p.port or 5432}{p.path}"


async def _fetch_events(dsn: str, since: dt.datetime, until: dt.datetime) -> list[dict]:
    import asyncpg

    conn = await asyncpg.connect(dsn, timeout=20)
    try:
        # 事件文档列是 json 或 jsonb（随部署而异），两种都登记解码器，取出来直接是字典。
        for type_name in ("json", "jsonb"):
            try:
                await conn.set_type_codec(type_name, encoder=json.dumps, decoder=json.loads, schema="public")
            except ValueError:
                pass
        await conn.execute("SET default_transaction_read_only = on")
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            rows = await conn.fetch(
                "SELECT data, evidence, created_at FROM smart_events "
                "WHERE created_at >= $1::timestamp AND created_at < $2::timestamp ORDER BY created_at",
                since, until)
    finally:
        await conn.close()
    def document(value):
        if isinstance(value, str):
            return json.loads(value)
        return value

    return [{**document(row["data"]), **({"evidence": document(row["evidence"])} if row["evidence"] is not None else {}),
             "_created_at": row["created_at"].isoformat()} for row in rows]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="诊断图谱阶段 B 离线重放（只读，只产出记录）")
    parser.add_argument("--since", required=True, help="事件创建时间下界（本地时间，ISO）")
    parser.add_argument("--until", required=True, help="事件创建时间上界（不含，ISO）")
    parser.add_argument("--out", required=True, help="记录输出目录（须不存在或为空）")
    parser.add_argument("--asset", default="synthetic_pm_high.json", help="知识资产文件名（项目知识目录内）")
    parser.add_argument("--allow-unreleased", action="store_true", help="允许对未发布的草稿或合成样例做离线测量")
    parser.add_argument("--env-file", default=str(BACKEND / ".env.jiangsu-ops"))
    parser.add_argument("--replay-id", default="", help="写进每条记录的批次标识（可用提交号或时间）")
    args = parser.parse_args(argv)

    out = pathlib.Path(args.out)
    if out.exists() and any(out.iterdir()):
        print("输出目录须为空：", out, file=sys.stderr)
        return 2
    since, until = dt.datetime.fromisoformat(args.since), dt.datetime.fromisoformat(args.until)

    import contextlib
    with contextlib.redirect_stdout(sys.stderr):    # 工具注册日志走 stderr，stdout 只留结果 JSON
        import app.tools  # noqa: F401 - 先注册工具，避免服务模块导入成环
        from app.fetchers.jiangsu_smart_event_evidence import _target_pollutants
        from app.services.jiangsu_fault_reason_graph import shadow as sh

    env = _load_env(pathlib.Path(args.env_file))
    url = env.get("DATABASE_URL") or ""
    if not url:
        print("环境文件里没有 DATABASE_URL", file=sys.stderr)
        return 2
    events = asyncio.run(_fetch_events(_dsn(url), since, until))

    batch = args.replay_id or dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    records = []
    for event in events:
        card = {
            "task_id": f"replay:{batch}",
            "dispatch_token": "replay-" + hashlib.sha256(str(event.get("event_id")).encode("utf-8")).hexdigest()[:16],
            "dispatched_at": event.get("_created_at"),
            "automatic_attempts": 1,
        }
        record = sh.run_shadow_sync(
            sh.ShadowSettings(enabled=True, asset=args.asset, allow_unreleased=args.allow_unreleased),
            event, card, None, out,
            lambda tag: _target_pollutants({"clue_tags": [tag]}, default_all=False),
            pathlib.Path(sh.PROJECT_ROOT))
        records.append(record)
    report = sh.summarize(records)
    report["replay"] = {"id": batch, "since": args.since, "until": args.until, "asset": args.asset,
                        "allow_unreleased": args.allow_unreleased, "mode": "offline_replay"}
    (out / "_summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("records", "status", "coverage", "replay")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
