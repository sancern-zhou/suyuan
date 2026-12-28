"""Database-primary persistence for smart events.

Events and task cards live in PostgreSQL as JSONB documents with a small set
of promoted, indexed columns for filtering and sorting. Evidence packages stay
on the filesystem: the heavy ``sources`` payload is written to an immutable
content-addressed file and the database keeps only a lightweight stub.
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import datetime

from sqlalchemy import delete, func, literal_column, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.utils.path_config import get_data_registry

ADVISORY_LOCK_KEY = "jiangsu_smart_event_store"
_STORE_KEYS = {"events", "tasks", "schema_version"}


def smart_event_db_enabled() -> bool:
    configured = os.getenv("SMART_EVENT_STORAGE")
    if configured:
        return configured.strip().lower() != "file"
    return bool(os.getenv("DATABASE_URL"))


def _packages():
    from app.services.jiangsu_smart_event_store import JiangsuEventPackages

    return JiangsuEventPackages(get_data_registry() / "jiangsu_smart_events" / "store.json")


def _parse_db_datetime(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value))
        except (ValueError, TypeError):
            return None
    if parsed.tzinfo is not None:
        # 智能事件库时间列均为 timestamp without time zone，asyncpg 拒绝带时区值，
        # 落库前统一折算为本地裸时间（与 task_review._parse_db_datetime 保持一致）。
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def _event_row_values(event: dict, *, include_evidence: bool) -> dict:
    package = event.get("evidence_package") if isinstance(event.get("evidence_package"), dict) else {}
    document = dict(event)
    document.pop("_evidence_lazy", None)
    if include_evidence:
        document.pop("evidence", None)
    values = {
        "event_id": str(event.get("event_id", "")),
        "data": document,
        "event_status": event.get("event_status"),
        "event_type": event.get("event_type"),
        "ai_event_type": event.get("ai_event_type"),
        "ai_suggested_level": event.get("ai_suggested_level"),
        "site_id": event.get("site_id"),
        "site_name": event.get("site_name"),
        "event_name": event.get("event_name"),
        "initial_event_name": event.get("initial_event_name"),
        "primary_clue_tag": event.get("primary_clue_tag"),
        "source_alarm_rule_type": event.get("source_alarm_rule_type"),
        "latest_occurrence_time": _parse_db_datetime(event.get("latest_occurrence_time")),
        "event_start_time": _parse_db_datetime(event.get("event_start_time")),
        "created_at": _parse_db_datetime(event.get("created_at")),
        "updated_at": _parse_db_datetime(event.get("updated_at")),
        "archived": bool(event.get("archived", False)),
        "evidence_package_path": package.get("persisted_path"),
    }
    if include_evidence:
        values["evidence"] = event.get("evidence")
    return values


def _task_row_values(task: dict) -> dict:
    return {
        "task_id": str(task.get("task_id", "")),
        "data": task,
        "event_id": str(task.get("event_id", "")),
        "status": task.get("status"),
        "scheduled_task_id": task.get("scheduled_task_id"),
        "created_at": _parse_db_datetime(task.get("created_at")),
        "updated_at": _parse_db_datetime(task.get("updated_at")),
    }


async def case_index_async(symptom: str) -> list[dict]:
    """只读同类线索和有效归档状态，不加载全库任务、研判正文或证据。"""
    from sqlalchemy import or_
    from app.db.models.jiangsu_smart_event_db import SmartEventDB as E
    from app.db.models.jiangsu_task_review_db import TaskReviewDB as R
    from app.db.sync_bridge import bridge_session

    archived = or_(E.archived, E.event_status == "已归档", R.status == "archived")
    feedback = E.data["has_field_result"].astext == "true"
    stmt = select(
        E.event_id, E.site_id, E.primary_clue_tag,
        E.data["event_start_time"].astext.label("event_start_time"),
        E.data["clue_tags"].label("clue_tags"),
        E.data["merged_alarm_ids"].label("merged_alarm_ids"),
        archived.label("archived"), feedback.label("has_field_result"),
    ).outerjoin(R, E.data["review_id"].astext == R.review_id).where(
        E.primary_clue_tag == symptom, or_(archived, feedback))
    async with bridge_session() as session:
        return [dict(row) for row in (await session.execute(stmt)).mappings()]


async def claimed_event_ids_async(task_id: str) -> set[str]:
    """工作卡上写着本任务的事件，只作归属初筛；是否真属本任务还要看事件上的研判结果。"""
    from app.db.models.jiangsu_smart_event_db import SmartEventTaskDB as T
    from app.db.sync_bridge import bridge_session

    async with bridge_session() as session:
        rows = await session.execute(select(T.event_id).where(
            T.data["task_type"].astext == "ai_judgment", T.scheduled_task_id == task_id))
        return {str(row[0]) for row in rows.all() if row[0]}


async def load_store_async(event_ids=None) -> dict:
    from app.db.models.jiangsu_smart_event_db import SmartEventDB, SmartEventStateDB, SmartEventTaskDB
    from app.db.sync_bridge import bridge_session
    from app.services.jiangsu_smart_event_store import SCHEMA, StoreSnapshot

    async with bridge_session() as session:
        if event_ids is None:
            event_stmt = select(SmartEventDB.data, SmartEventDB.event_id).order_by(
                SmartEventDB.updated_at.desc().nullslast())
            events = [{**row[0], "_evidence_lazy": True} for row in (await session.execute(event_stmt)).all()]
        else:
            event_stmt = select(SmartEventDB.data, SmartEventDB.evidence).where(
                SmartEventDB.event_id.in_(event_ids)).order_by(SmartEventDB.updated_at.desc().nullslast())
            events = [{**row[0], **({"evidence": row[1]} if row[1] is not None else {})}
                      for row in (await session.execute(event_stmt)).all()]
        task_stmt = select(SmartEventTaskDB).order_by(SmartEventTaskDB.created_at.desc().nullslast())
        if event_ids is not None:
            task_stmt = task_stmt.where(SmartEventTaskDB.event_id.in_(event_ids))
        tasks = [row.data for row in (await session.execute(task_stmt)).scalars()]
        state = {row.key: row.value for row in (await session.execute(select(SmartEventStateDB))).scalars()}
    value = {**state, "schema_version": SCHEMA, "events": events, "tasks": tasks}
    return StoreSnapshot(value, deepcopy(value))


async def load_state_value_async(key: str):
    """只读单个状态键（如 alarm_push_state），避免为一张详情卡整库加载。"""
    from app.db.models.jiangsu_smart_event_db import SmartEventStateDB
    from app.db.sync_bridge import bridge_session

    async with bridge_session() as session:
        row = (await session.execute(
            select(SmartEventStateDB).where(SmartEventStateDB.key == key)
        )).scalars().first()
        return row.value if row is not None else {}


async def save_store_async(store) -> dict:
    from app.db.models.jiangsu_smart_event_db import SmartEventDB, SmartEventStateDB, SmartEventTaskDB
    from app.db.sync_bridge import bridge_session
    from app.services.jiangsu_smart_event_store import EventStoreConflict

    packages = _packages()
    events = [item for item in store.get("events", []) if isinstance(item, dict) and item.get("event_id")]
    tasks = [item for item in store.get("tasks", []) if isinstance(item, dict) and item.get("task_id")]
    for event in events:
        packages.write_evidence_only(event)
    base = getattr(store, "base", None)
    base_events = {str(item.get("event_id")): item for item in (base or {}).get("events", [])
                   if isinstance(item, dict)}
    base_tasks = {str(item.get("task_id")): item for item in (base or {}).get("tasks", [])
                  if isinstance(item, dict)}
    # 事件与卡片同语义：只写与加载快照不同的事件。基线是调用方加载时拿到的值（库模式在
    # _load_store 里做过加载期归一化后拷贝），这里比对出的差异只来自调用方的改动。
    pending_events = events if base is None else [
        item for item in events if base_events.get(str(item["event_id"])) != item]

    async with bridge_session() as session:
        async with session.begin():
            await session.execute(
                text(f"SELECT pg_advisory_xact_lock(hashtext('{ADVISORY_LOCK_KEY}'))"))
            if base is not None:
                proposed_ids = {str(item["event_id"]) for item in events}
                # 本次改动过的既有事件：库里的 updated_at 已不是加载时的值，说明别的写入方更新过。
                check_ids = [str(item["event_id"]) for item in pending_events
                             if str(item["event_id"]) in base_events]
                if check_ids:
                    current = {row[0]: row[1] for row in (await session.execute(
                        select(SmartEventDB.event_id, SmartEventDB.updated_at)
                        .where(SmartEventDB.event_id.in_(check_ids)))).all()}
                    for eid in check_ids:
                        if current.get(eid) is None:
                            continue
                        if _parse_db_datetime(base_events[eid].get("updated_at")) != current[eid]:
                            raise EventStoreConflict(f"concurrent_smart_event_update:{eid}")
                for eid in set(base_events) - proposed_ids:
                    await session.execute(delete(SmartEventDB).where(SmartEventDB.event_id == eid))
                for tid in set(base_tasks) - {str(item["task_id"]) for item in tasks}:
                    await session.execute(delete(SmartEventTaskDB).where(SmartEventTaskDB.task_id == tid))

            with_evidence = [item for item in pending_events if "evidence" in item]
            without_evidence = [item for item in pending_events if "evidence" not in item]
            for group, include in ((with_evidence, True), (without_evidence, False)):
                for chunk_start in range(0, len(group), 100):
                    chunk = [_event_row_values(item, include_evidence=include)
                             for item in group[chunk_start:chunk_start + 100]]
                    stmt = pg_insert(SmartEventDB).values(chunk)
                    update_keys = [key for key in chunk[0] if key != "event_id"]
                    if not include:
                        update_keys = [key for key in update_keys if key != "evidence"]
                    stmt = stmt.on_conflict_do_update(
                        index_elements=["event_id"],
                        set_={key: stmt.excluded[key] for key in update_keys},
                    )
                    await session.execute(stmt)
            # 未改动的卡不回写（与文件模式同语义）：整表覆盖会把别的写入方刚落库的状态换回本次
            # 加载时的旧快照。2026-12-27 人工重判的卡在执行中被每分钟回扫回写成「待执行」，提交全部被拒。
            # 2026-12-28 事件侧出过同一竞态：研判结论回写后被同一分钟在跑的回扫换回「未研判」，
            # 而冲突检查只覆盖本次改动的事件，拦不住这种回写，所以事件也按快照比对。
            pending_tasks = tasks if base is None else [
                item for item in tasks if base_tasks.get(str(item["task_id"])) != item]
            for chunk_start in range(0, len(pending_tasks), 200):
                chunk = [_task_row_values(item) for item in pending_tasks[chunk_start:chunk_start + 200]]
                stmt = pg_insert(SmartEventTaskDB).values(chunk)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["task_id"],
                    set_={key: stmt.excluded[key] for key in chunk[0] if key != "task_id"},
                )
                await session.execute(stmt)
            for key, value in store.items():
                if key == "alarm_push_state" and base is not None and value == base.get(key):
                    continue
                if key in _STORE_KEYS or not isinstance(value, (dict, list, str, int, float, bool)):
                    continue
                stmt = pg_insert(SmartEventStateDB).values(key=key, value=value)
                stmt = stmt.on_conflict_do_update(index_elements=["key"], set_={"value": stmt.excluded.value})
                await session.execute(stmt)
    return {"events": len(events), "tasks": len(tasks)}


def _time_column(model):
    return func.coalesce(model.latest_occurrence_time, model.event_start_time)


async def query_events_overview_async(
    *,
    start_time=None,
    end_time=None,
    station_codes=None,
    status=None,
    keyword=None,
    event_type=None,
    event_types=None,
    level=None,
    limit=100,
    offset=0,
) -> dict:
    from sqlalchemy import and_, case, distinct, or_

    from app.db.models.jiangsu_smart_event_db import SmartEventDB, SmartEventStateDB
    from app.db.models.jiangsu_task_review_db import TaskReviewDB
    from app.db.sync_bridge import bridge_session

    async with bridge_session() as session:
        clauses = []
        review_join = None
        time_col = _time_column(SmartEventDB)
        window_clause = []
        if start_time is not None:
            window_clause.append(time_col >= start_time)
        if end_time is not None:
            window_clause.append(time_col <= end_time)
        if window_clause:
            clauses.append(or_(time_col.is_(None), and_(*window_clause)))
        if station_codes:
            clauses.append(SmartEventDB.site_id.in_(station_codes))
        if status:
            # 归档/退回后有效状态由 task_reviews 决定，smart_events.event_status
            # 列可能滞后；过滤按有效状态进行，与 _with_review_states 保持一致。
            review_join = TaskReviewDB
            effective_status = case(
                (or_(SmartEventDB.archived.is_(True),
                     SmartEventDB.event_status == "已归档",
                     TaskReviewDB.status == "archived"), "已归档"),
                (and_(TaskReviewDB.status == "in_disposal",
                      or_(SmartEventDB.event_status.is_(None),
                          SmartEventDB.event_status != "已反馈")), "待反馈"),
                (TaskReviewDB.status == "rejected", "待复核"),
                else_=SmartEventDB.event_status,
            )
            clauses.append(effective_status == status)
        type_values = [str(item).strip() for item in (event_types or []) if str(item).strip()]
        if type_values:
            clauses.append(func.coalesce(SmartEventDB.ai_event_type, SmartEventDB.event_type).in_(type_values))
        elif event_type:
            clauses.append(func.coalesce(SmartEventDB.ai_event_type, SmartEventDB.event_type) == event_type)
        if level:
            clauses.append(SmartEventDB.ai_suggested_level == level)
        if keyword:
            needle = keyword.strip().lower()
            pattern = f"%{needle}%"
            clauses.append(or_(
                SmartEventDB.event_id.ilike(pattern),
                SmartEventDB.event_name.ilike(pattern),
                SmartEventDB.initial_event_name.ilike(pattern),
                SmartEventDB.site_name.ilike(pattern),
                SmartEventDB.site_id.ilike(pattern),
                SmartEventDB.primary_clue_tag.ilike(pattern),
                SmartEventDB.source_alarm_rule_type.ilike(pattern),
            ))
        where = and_(*clauses) if clauses else None

        event_stmt = select(SmartEventDB.data)
        filtered_stmt = select(
            SmartEventDB.event_id,
            SmartEventDB.data["ai_judgment"]["final_response"].astext.label("final_response"),
            func.nullif(func.coalesce(
                func.nullif(SmartEventDB.site_id, ""), SmartEventDB.site_name
            ), "").label("station"),
        )
        if review_join is not None:
            join_condition = SmartEventDB.data["review_id"].astext == TaskReviewDB.review_id
            event_stmt = event_stmt.outerjoin(review_join, join_condition)
            filtered_stmt = filtered_stmt.outerjoin(review_join, join_condition)
        filtered = filtered_stmt.where(where).subquery()
        stats_total, pending, stations = (await session.execute(select(
            func.count(filtered.c.event_id),
            func.sum(case((func.coalesce(filtered.c.final_response, "") == "", 1), else_=0)),
            func.count(distinct(filtered.c.station)),
        ))).one()
        total = stats_total
        stmt = event_stmt.where(where)
        stmt = stmt.order_by(_time_column(SmartEventDB).desc().nullslast()).offset(offset).limit(limit)
        events = [row[0] for row in (await session.execute(stmt)).all()]
        statuses = sorted({row for row in (await session.execute(
            select(SmartEventDB.event_status).where(SmartEventDB.event_status.isnot(None))
        )).scalars()})
        types = sorted({row for row in (await session.execute(
            select(func.coalesce(SmartEventDB.ai_event_type, SmartEventDB.event_type))
        )).scalars() if row})
        levels = sorted({row for row in (await session.execute(
            select(SmartEventDB.ai_suggested_level).where(SmartEventDB.ai_suggested_level.isnot(None))
        )).scalars() if row})
        last_sync_row = (await session.execute(
            select(SmartEventStateDB.value).where(SmartEventStateDB.key == "last_sync")
        )).scalar_one_or_none()
    return {
        "events": events,
        "total": total,
        "stats": {"total": stats_total, "pending": pending or 0, "stations": stations},
        "filters": {"statuses": statuses, "types": types, "levels": levels},
        "last_sync": last_sync_row,
    }


# 当前页审核记录只投影工作台投影与派单预填要读的列：整行读会把 history / submission
# 等逐版全量提交的大 JSONB 一起解出来（50 条实测 0.8s）。
_PAGE_REVIEW_COLUMNS = (
    "review_id", "status", "version", "decision", "summary", "comment", "human_decision", "updated_at",
)


# 工作台队列轻量扫描的计划约束：查询引用的列都在 ix_smart_events_workbench 里，只接受
# Index Only Scan（不回表、不解压 data）。表膨胀被回收后优化器会低估 JSONB 解压成本、
# 按代价改选顺序扫描（同一语句实测 Index Only Scan 约 4ms、顺序扫描 50~90ms），所以不交给
# 代价模型。SET LOCAL 随事务结束失效；没有该索引时优化器照旧退回顺序扫描。
_WORKBENCH_PLAN_HINTS = ("SET LOCAL enable_seqscan = off", "SET LOCAL enable_bitmapscan = off")


@asynccontextmanager
async def _workbench_plan(session):
    """在事务内限定工作台轻量扫描的访问路径；非 PostgreSQL（测试库）不做任何设置。"""
    if session.get_bind().dialect.name != "postgresql":
        yield
        return
    async with session.begin():
        for hint in _WORKBENCH_PLAN_HINTS:
            await session.execute(text(hint))
        yield


def _text_time(value):
    return value.isoformat() if isinstance(value, datetime) else value


def _workbench_light_statement(include_impact: bool):
    """工作台队列的轻量行查询：只读提升列与审核状态列，引用的列都在 ix_smart_events_workbench 里。

    判定条件写成字面量而不是绑定参数：部分索引的谓词要与它逐字对上才能用索引，
    参数化的条件只在 PostgreSQL 的定制计划里对得上，通用计划会退回顺序扫描。
    """
    from sqlalchemy import null

    from app.db.models.jiangsu_smart_event_db import SmartEventDB
    from app.db.models.jiangsu_task_review_db import TaskReviewDB

    impact = literal_column("data->>'ai_data_impact'")
    return (
        select(
            SmartEventDB.event_id.label("event_id"),
            SmartEventDB.event_name.label("event_name"),
            SmartEventDB.initial_event_name.label("initial_event_name"),
            SmartEventDB.site_id.label("site_id"),
            SmartEventDB.site_name.label("site_name"),
            func.coalesce(SmartEventDB.ai_event_type, SmartEventDB.event_type).label("event_type"),
            SmartEventDB.ai_suggested_level.label("ai_suggested_level"),
            # 归档标记在库里判真：SQLite 测试库的 server_default 把 false 存成文本，取回后才是真布尔
            SmartEventDB.archived.is_(True).label("archived"),
            SmartEventDB.event_status.label("event_status"),
            SmartEventDB.updated_at.label("event_updated_at"),
            TaskReviewDB.review_id.label("review_id"),
            TaskReviewDB.status.label("review_status"),
            TaskReviewDB.version.label("review_version"),
            TaskReviewDB.decision.label("decision"),
            TaskReviewDB.updated_at.label("review_updated_at"),
            # 数据影响筛选用到才读 data（索引覆盖不了这一列，退回回表过滤；筛选在调用方做，
            # 这样筛选项的可选值仍取自已出研判的全部事件）
            impact.label("ai_data_impact") if include_impact else null().label("ai_data_impact"),
        )
        .outerjoin(TaskReviewDB, TaskReviewDB.subject_id == SmartEventDB.event_id)
        .where(text("coalesce(data->>'review_id', '') <> ''"))
    )


def _workbench_page_statement(event_ids, *, slim: bool = False):
    """当前页事件文档；``slim``（PostgreSQL）去掉队列不用的 jsonb 大块、只取工单内容。

    ``ai_structured_judgment`` 占文档的大头（50 条约 290KB 文档里 282KB），队列只用它的
    ``work_order_content``；整份取 data 单次解压，逐字段取反而每个 -> 表达式各解压一次。
    SQLite（测试库）没有 jsonb 减号，整份取。
    """
    from sqlalchemy import null

    from app.db.models.jiangsu_smart_event_db import SmartEventDB

    data = SmartEventDB.data
    if slim:
        document = (data.op("-")("ai_structured_judgment").op("-")("judgment_history")
                    .op("-")("operation_records"))
        work_order_content = data["ai_structured_judgment"]["work_order_content"]
    else:
        document = data
        work_order_content = null()
    return select(
        SmartEventDB.event_id.label("event_id"),
        document.label("data"),
        work_order_content.label("work_order_content"),
    ).where(SmartEventDB.event_id.in_(event_ids))


def _page_event(document: dict, light: dict, work_order_content=None) -> dict:
    """当前页事件的视图：事件文档盖上提升列与有效状态（键与文件模式的事件文档一致）。"""
    event = dict(document)
    for key in ("event_id", "event_name", "initial_event_name", "site_id", "site_name", "ai_suggested_level"):
        if light.get(key) is not None:
            event[key] = light[key]
    if light.get("event_type") is not None:
        event["ai_event_type"] = event["event_type"] = light["event_type"]
    if light.get("event_status") is not None:
        event["event_status"] = light["event_status"]
    event["archived"] = bool(light["archived"])
    event["updated_at"] = light["updated_at"]
    if work_order_content is not None:
        event["ai_structured_judgment"] = {"work_order_content": work_order_content}
    return event


async def query_workbench_events_async(
    *,
    keyword=None,
    site=None,
    status=None,
    event_type=None,
    event_types=None,
    level=None,
    decision=None,
    data_impact=None,
    date_from=None,
    date_to=None,
    states=None,
    limit=50,
    offset=0,
) -> dict:
    """工作台队列：已出 AI 研判的事件联当前审核记录，按阶段计数与分页。

    与 ``query_events_overview_async`` 的区别：只收带 ``review_id`` 的事件，行上带
    审核状态 / 版本 / AI 建议与增量研判卡状态（工作台据此决定行内操作的可用性）。

    取数分三步，都不顺序扫描 ``smart_events``、不逐行解压 ``data``（事件文档约 4KB，
    整表解压是队列接口秒级耗时的来源）：

    1. 轻量行：已出研判的事件走覆盖部分索引 ``ix_smart_events_workbench``（Index Only
       Scan），联审核记录的状态列。计数、筛选项、过滤、排序、分页都在轻量行上完成，
       判定函数与文件模式共用（``jiangsu_smart_event_workbench``），两种存储同一口径。
    2. 研判卡：只对存在未结束 / 失败卡的事件取卡，判定"待增量研判 / 增量研判失败"。
    3. 当前页的事件才读投影与派单预填所需的字段、审核记录，经 ``project_workbench_event`` 出行。

    轻量行的审核记录按 ``subject_id`` 关联（同一事件多条时取最新一条，每个事件一条审核
    记录）；页内事件用与分类相同的那条审核记录投影。
    """
    from app.db.models.jiangsu_smart_event_db import SmartEventDB, SmartEventTaskDB
    from app.db.models.jiangsu_task_review_db import TaskReviewDB
    from app.db.sync_bridge import bridge_session
    from app.services import task_review
    from app.services.jiangsu_smart_event_workbench import (
        ACTIVE_CARD_STATUSES,
        STAGE_BY_STATE,
        STAGE_ORDER,
        card_status_of,
        day_window,
        effective_event_status,
        matches_workbench_filters,
        project_workbench_event,
        review_state_of,
        sort_key,
    )

    # 日期参数先校验（非法值在这里抛 ValueError，不接数据库）；窗口比较在过滤时做
    day_window(date_from, date_to)
    async with bridge_session() as session:
        async with _workbench_plan(session):
            light_rows = (await session.execute(
                _workbench_light_statement(include_impact=bool(data_impact))
            )).mappings().all()

        events: dict = {}
        reviews: dict = {}
        for record in light_rows:
            event_id = record["event_id"]
            event = events.setdefault(event_id, {
                "event_id": event_id,
                "event_name": record["event_name"],
                "initial_event_name": record["initial_event_name"],
                "site_id": record["site_id"],
                "site_name": record["site_name"],
                "event_type": record["event_type"],
                "ai_suggested_level": record["ai_suggested_level"],
                "archived": bool(record["archived"]),
                "event_status": record["event_status"],
                "ai_data_impact": record["ai_data_impact"],
                "updated_at": _text_time(record["event_updated_at"]),
            })
            if record["review_id"] is None:
                continue
            review = {
                "review_id": record["review_id"],
                "status": record["review_status"],
                "version": record["review_version"],
                "decision": record["decision"],
                "updated_at": _text_time(record["review_updated_at"]),
            }
            current = reviews.get(event_id)
            # 同一事件的多条审核记录取最新一条（时间列的 ISO 文本按时间先后排序）
            if current is None or str(review["updated_at"] or "") >= str(current["updated_at"] or ""):
                reviews[event_id] = review

        cards_by_event: dict = {}
        if events:
            # 增量研判状态只看最新一张研判卡；最新卡已完成 / 已取消的事件状态不受卡影响，
            # 所以只取存在未结束或失败卡的事件
            unsettled = select(SmartEventTaskDB.event_id).where(
                SmartEventTaskDB.status.in_((*ACTIVE_CARD_STATUSES, "执行失败")))
            card_rows = (await session.execute(
                select(
                    SmartEventTaskDB.event_id,
                    SmartEventTaskDB.status,
                    SmartEventTaskDB.created_at,
                    SmartEventTaskDB.data["retry_exhausted"].astext,
                )
                .where(
                    SmartEventTaskDB.data["task_type"].astext == "ai_judgment",
                    SmartEventTaskDB.event_id.in_(unsettled),
                )
                .order_by(SmartEventTaskDB.created_at.desc())
            )).all()
            for event_id, card_status, created_at, exhausted in card_rows:
                cards_by_event.setdefault(event_id, []).append({
                    "task_type": "ai_judgment", "status": card_status,
                    "created_at": _text_time(created_at),
                    # JSON 布尔的文本形式两种库不一样（PG 'true' / SQLite 1）
                    "retry_exhausted": str(exhausted).strip().lower() in {"true", "1"},
                })

        all_rows = []
        for event in events.values():
            review = reviews.get(event["event_id"])
            state = review_state_of(event, review, card_status_of(cards_by_event.get(event["event_id"])))
            all_rows.append({
                **event,
                "decision": (review or {}).get("decision"),
                "event_status": effective_event_status(event, review),
                "review_state": state,
                "stage": STAGE_BY_STATE[state],
                "updated_at": (review or {}).get("updated_at") or event["updated_at"],
            })

        rows = [row for row in all_rows if matches_workbench_filters(
            row, keyword=keyword, site=site, status=status, event_type=event_type, event_types=event_types,
            level=level, decision=decision, data_impact=data_impact, date_from=date_from, date_to=date_to,
        )]
        counts = dict.fromkeys(STAGE_ORDER, 0)
        for row in rows:
            counts[STAGE_BY_STATE[row["review_state"]]] += 1
        selected = [row for row in rows if states is None or row["review_state"] in states]
        selected.sort(key=sort_key)

        page_rows = {}
        page_ids = [row["event_id"] for row in selected[offset:offset + limit]]
        if page_ids:
            postgres = session.get_bind().dialect.name == "postgresql"
            page_rows = {row["event_id"]: row for row in (await session.execute(
                _workbench_page_statement(page_ids, slim=postgres)
            )).mappings().all()}
    light_by_id = {row["event_id"]: row for row in selected[offset:offset + limit]}
    page_events = {
        event_id: _page_event(row["data"], light_by_id[event_id], row.get("work_order_content"))
        for event_id, row in page_rows.items()
    }
    # 页内事件用与分类相同的审核记录（轻量行选中的那条；没有审核记录时按事件文档的 review_id 查）
    light_review_ids = {event_id: review["review_id"] for event_id, review in reviews.items()}
    page_review_ids = {
        event_id: light_review_ids.get(event_id) or event.get("review_id")
        for event_id, event in page_events.items()
    }
    review_ids = list(dict.fromkeys(rid for rid in page_review_ids.values() if rid))
    # 已在桥接线程上：直接等同一个协程，比 load_reviews 的 run_db 包装少一次线程往返
    page_reviews = (await task_review._db_load_reviews(review_ids, _PAGE_REVIEW_COLUMNS)
                    if review_ids else {})
    # 派单预填的「建议责任人」：按页内站点批量推导（近 180 天工单节点处理人众数，带缓存）
    from app.services.jiangsu_station_assignee import (
        format_suggested_assignee,
        load_suggested_assignees,
    )

    page_site_ids = {
        event_id: str((light_by_id.get(event_id) or {}).get("site_id") or event.get("site_id") or "")
        for event_id, event in page_events.items()
    }
    suggested_assignees = await load_suggested_assignees(page_site_ids.values())
    return {
        "events": [
            project_workbench_event(
                page_events[row["event_id"]],
                page_reviews.get(page_review_ids.get(row["event_id"])),
                card_status=card_status_of(cards_by_event.get(row["event_id"])),
                suggested_assignee=format_suggested_assignee(
                    suggested_assignees.get(page_site_ids.get(row["event_id"], ""))
                ),
            )
            for row in selected[offset:offset + limit] if row["event_id"] in page_events
        ],
        "total": len(selected),
        "counts": counts,
        "attention_count": sum(row["review_state"] == "rerun_failed" for row in rows),
        # 筛选项的可选值取自已出研判的全部事件，不随其他筛选条件收缩
        "filters": {
            "sites": sorted({row["site_name"] or row["site_id"] for row in all_rows
                             if row["site_name"] or row["site_id"]}),
            "types": sorted({row["event_type"] for row in all_rows if row["event_type"]}),
            "statuses": sorted({row["event_status"] for row in all_rows if row["event_status"]}),
        },
    }


async def load_evidence_async(event_ids: list[str]) -> dict[str, dict]:
    """Fetch the heavy legacy evidence payloads for the given events."""
    from app.db.models.jiangsu_smart_event_db import SmartEventDB
    from app.db.sync_bridge import bridge_session

    if not event_ids:
        return {}
    async with bridge_session() as session:
        rows = (await session.execute(
            select(SmartEventDB.event_id, SmartEventDB.evidence)
            .where(SmartEventDB.event_id.in_(event_ids), SmartEventDB.evidence.isnot(None))
        )).all()
        return {row[0]: row[1] for row in rows}


async def list_tasks_async(*, event_id=None, status=None, limit=100) -> list[dict]:
    from app.db.models.jiangsu_smart_event_db import SmartEventTaskDB
    from app.db.sync_bridge import bridge_session

    async with bridge_session() as session:
        stmt = select(SmartEventTaskDB.data)
        if event_id:
            stmt = stmt.where(SmartEventTaskDB.event_id == event_id)
        if status:
            stmt = stmt.where(SmartEventTaskDB.status == status)
        stmt = stmt.order_by(SmartEventTaskDB.created_at.desc()).limit(limit)
        return [row[0] for row in (await session.execute(stmt)).all()]


async def list_ai_judgment_card_refs_async() -> list[dict]:
    """轻量列出 AI 研判卡（不加载事件正文），用于人工退回升量派发。"""
    from sqlalchemy import func, select

    from app.db.models.jiangsu_smart_event_db import SmartEventTaskDB
    from app.db.sync_bridge import bridge_session

    feedback = func.jsonb_extract_path_text(SmartEventTaskDB.data, "continuity", "feedback")
    task_type = func.jsonb_extract_path_text(SmartEventTaskDB.data, "task_type")
    stmt = select(
        SmartEventTaskDB.event_id, SmartEventTaskDB.task_id, SmartEventTaskDB.status, feedback,
    ).where(task_type == "ai_judgment")
    async with bridge_session() as session:
        rows = (await session.execute(stmt)).all()
    return [
        {"event_id": row[0], "task_id": row[1], "status": row[2], "human": row[3] is not None}
        for row in rows
    ]


async def get_task_by_id_async(task_id: str) -> dict | None:
    from app.db.models.jiangsu_smart_event_db import SmartEventTaskDB
    from app.db.sync_bridge import bridge_session

    async with bridge_session() as session:
        return (await session.execute(
            select(SmartEventTaskDB.data).where(SmartEventTaskDB.task_id == task_id)
        )).scalar_one_or_none()


async def get_evidence_path_async(event_id: str) -> str | None:
    from app.db.models.jiangsu_smart_event_db import SmartEventDB
    from app.db.sync_bridge import bridge_session
    from app.utils.path_config import resolve_agent_path

    async with bridge_session() as session:
        path = (await session.execute(
            select(SmartEventDB.evidence_package_path).where(SmartEventDB.event_id == event_id)
        )).scalar_one_or_none()
    if path and resolve_agent_path(path).is_file():
        return path
    return None


async def import_store_from_files_async() -> dict:
    """One-time import of the legacy manifest/packages store into the database."""
    from app.db.models.jiangsu_smart_event_db import SmartEventDB, SmartEventStateDB, SmartEventTaskDB
    from app.db.sync_bridge import bridge_session
    from app.services.jiangsu_smart_event_store import SCHEMA

    packages = _packages()
    manifest = packages.read_manifest()
    events, tasks = [], []
    for row in manifest.get("events", []):
        if not isinstance(row, dict) or not row.get("event_id"):
            continue
        event = packages.read_event(row) if row.get("_detail_ref") else dict(row)
        packages.write_evidence_only(event)
        events.append(event)
    tasks = [dict(item) for item in manifest.get("tasks", []) if isinstance(item, dict) and item.get("task_id")]

    async with bridge_session() as session:
        await session.execute(
            text("DROP TABLE IF EXISTS smart_events, smart_event_tasks, smart_event_state CASCADE"))
        await session.commit()

    from app.db.database import Base

    async with bridge_session() as session:
        bridge_engine = session.bind
        async with bridge_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all,
                                tables=[SmartEventDB.__table__, SmartEventTaskDB.__table__, SmartEventStateDB.__table__])

    store = {**{k: v for k, v in manifest.items() if k not in {"events", "tasks"}},
             "schema_version": SCHEMA, "events": events, "tasks": tasks}
    result = await save_store_async(store)
    return {"imported_events": result["events"], "imported_tasks": result["tasks"]}
