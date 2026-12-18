"""智能事件队列的库内查询护栏：索引与迁移一致、SQL 形态不整表读 data、库与文件两种存储同口径。"""
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.schema import CreateIndex, CreateTable


@compiles(JSONB, "sqlite")
def compile_jsonb_as_sqlite_json(type_, compiler, **kwargs):
    return "JSON"


from app.db.models.jiangsu_smart_event_db import SmartEventDB, SmartEventTaskDB  # noqa: E402
from app.db.models.jiangsu_task_review_db import TaskReviewDB  # noqa: E402
from app.services import jiangsu_smart_event_db as smart_event_db  # noqa: E402
from app.services.jiangsu_smart_event_workbench import states_for_stage  # noqa: E402

QUEUE_INDEX = "ix_smart_events_workbench"


def _event(event_id, *, site, status, review_id, updated, event_type="数据异常", impact="无数据影响",
           **extra):
    return {
        "event_id": event_id, "event_name": f"{site}{event_type}", "initial_event_name": f"{site}{event_type}",
        "site_id": f"code-{site}", "site_name": site, "event_status": status,
        "event_type": event_type, "ai_event_type": event_type, "ai_suggested_level": "P1",
        "ai_data_impact": impact, "ai_task_priority": "normal", "clue_count": 2,
        "clue_tags": [{"tag_name": "疑似雾炮喷淋"}], "primary_clue_tag": "疑似雾炮喷淋",
        "event_start_time": "2026-12-10T06:00:00", "latest_occurrence_time": "2026-12-10T06:00:00",
        "updated_at": updated, "review_id": review_id, **extra,
    }


def _review(review_id, subject_id, status, *, version=1, decision="approve", updated):
    return {
        "review_id": review_id, "subject_id": subject_id, "event_id": subject_id, "category": "智能事件",
        "title": f"{subject_id} 标题", "summary": f"{subject_id} 研判结论", "status": status,
        "decision": decision, "comment": "", "version": version, "updated_at": updated,
        "sections": [], "checks": [], "data_impact": [], "review_basis": [], "actions": [],
        "human_decision": None,
    }


EVENTS = [
    _event("EV-A", site="甲站", status="待复核", review_id="r-a", updated="2026-12-10T09:55:00",
           impact="有数据影响",
           ai_judgment={"final_response": "EV-A 研判结论"},
           ai_structured_judgment={
               "work_order_content": "现象：PM2.5 持续偏低；影响：小时数据有效性受影响；可能原因：疑似采样管路堵塞。",
               "narrative": {
                   "event_alarm": "08–09 时 PM2.5 持续偏低", "event_impact": "小时数据有效性受影响",
                   "event_cause": "疑似采样管路堵塞",
               }},
           ),
    _event("EV-B", site="乙站", status="待归档", review_id="r-b", event_type="站房环境",
           updated="2026-12-10T11:05:00", impact="无数据影响"),
    _event("EV-C", site="丙站", status="待反馈", review_id="r-c", updated="2026-12-10T09:05:00",
           impact="待确认"),
    _event("EV-D", site="丁站", status="待复核", review_id="r-missing", updated="2026-12-09T08:30:00"),
    _event("EV-W", site="甲站", status="已反馈", review_id="r-w", updated="2026-12-10T12:05:00"),
    _event("EV-F", site="丙站", status="已反馈", review_id="r-f", updated="2026-12-10T13:05:00"),
    # 事件表状态列滞后：归档只记在审核记录上
    _event("EV-DONE", site="戊站", status="待复核", review_id="r-e", updated="2026-12-10T07:00:00"),
    _event("EV-NEW", site="己站", status="未研判", review_id=None, updated="2026-12-10T14:00:00"),
]
REVIEWS = {
    "r-a": _review("r-a", "EV-A", "pending_review", version=2, updated="2026-12-10T10:00:00"),
    "r-b": _review("r-b", "EV-B", "pending_review", decision="needs_evidence", updated="2026-12-10T11:00:00"),
    "r-c": _review("r-c", "EV-C", "pending_review", updated="2026-12-10T09:00:00"),
    "r-w": _review("r-w", "EV-W", "rejected", version=3, decision="reject", updated="2026-12-10T12:00:00"),
    "r-f": _review("r-f", "EV-F", "rejected", version=2, decision="reject", updated="2026-12-10T13:00:00"),
    "r-e": _review("r-e", "EV-DONE", "archived", updated="2026-12-10T07:30:00"),
}
CARDS = [
    # EV-A 早先一轮失败且重试耗尽、之后新一轮已完成：按最新一张卡算，不算受阻
    {"task_id": "t-a-1", "event_id": "EV-A", "task_type": "ai_judgment", "status": "执行失败",
     "created_at": "2026-12-10T08:00:00", "retry_exhausted": True},
    {"task_id": "t-a-2", "event_id": "EV-A", "task_type": "ai_judgment", "status": "已完成",
     "created_at": "2026-12-10T09:50:00"},
    {"task_id": "t-w", "event_id": "EV-W", "task_type": "ai_judgment", "status": "待执行",
     "created_at": "2026-12-10T12:00:00"},
    {"task_id": "t-f", "event_id": "EV-F", "task_type": "ai_judgment", "status": "执行失败",
     "created_at": "2026-12-10T13:00:00", "retry_exhausted": True},
]
FILTERS = dict(keyword=None, site=None, status=None, event_type=None, event_types=None, level=None,
               decision=None, data_impact=None, date_from=None, date_to=None)


def _review_row(review):
    return TaskReviewDB(
        review_id=review["review_id"], subject_id=review["subject_id"], event_id=review["event_id"],
        category=review["category"], title=review["title"], summary=review["summary"], status=review["status"],
        decision=review["decision"], comment=review["comment"], version=review["version"],
        updated_at=datetime.fromisoformat(review["updated_at"]), sections=review["sections"],
        checks=review["checks"], data_impact=review["data_impact"], review_basis=review["review_basis"],
        actions=review["actions"], human_decision=review["human_decision"],
    )


@pytest.fixture
async def queue_db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'queue.db').as_posix()}")
    statements = []
    event.listen(engine.sync_engine, "before_cursor_execute",
                 lambda conn, cursor, statement, parameters, ctx, executemany: statements.append(statement))
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def isolated_session():
        async with sessions() as session:
            yield session

    monkeypatch.setattr("app.db.sync_bridge.bridge_session", isolated_session)
    async with engine.begin() as connection:
        for table in (SmartEventDB.__table__, SmartEventTaskDB.__table__, TaskReviewDB.__table__):
            await connection.run_sync(lambda conn, table=table: conn.execute(CreateTable(table)))
    async with sessions() as session:
        # 走真实的落库映射（提升列 + 事件文档），库内与文件模式的输入同源
        session.add_all([SmartEventDB(**smart_event_db._event_row_values(event, include_evidence=False))
                         for event in EVENTS])
        session.add_all([SmartEventTaskDB(**smart_event_db._task_row_values(card)) for card in CARDS])
        session.add_all([_review_row(review) for review in REVIEWS.values()])
        await session.commit()
    try:
        yield smart_event_db, statements, sessions
    finally:
        await engine.dispose()


def _file_service(monkeypatch):
    """文件模式的队列不碰磁盘：事件库与审核记录都从内存给。"""
    from app.services import task_review
    from app.services.jiangsu_smart_event import JiangsuSmartEventService

    service = JiangsuSmartEventService.__new__(JiangsuSmartEventService)
    store = {"events": [{**event, "archived": event.get("archived", False)} for event in EVENTS], "tasks": CARDS}
    monkeypatch.setattr(service, "_load_list_store", lambda: store)
    monkeypatch.setattr(task_review, "load_reviews", lambda ids, **kwargs: REVIEWS)
    return service


async def _file_result(service, **kwargs):
    import asyncio

    params = {**FILTERS, "limit": 50, "offset": 0, **kwargs}
    return await asyncio.to_thread(service._list_workbench_events_from_files, **params)


@pytest.mark.asyncio
async def test_workbench_query_matches_file_mode_across_filters_and_pages(queue_db, monkeypatch):
    module, _, _ = queue_db
    file_service = _file_service(monkeypatch)
    cases = [
        {"states": states_for_stage("")},
        {"states": states_for_stage("")},  # 索引未建时的默认计划
        {"states": states_for_stage("all")},
        {"states": states_for_stage("working")},
        {"states": states_for_stage("attention")},
        {"states": states_for_stage("done")},
        {"states": states_for_stage("blocked")},
        {"states": states_for_stage(""), "limit": 2},
        {"states": states_for_stage(""), "limit": 2, "offset": 2},
        {"states": states_for_stage("all"), "site": "甲站"},
        {"states": states_for_stage("all"), "keyword": "站房环境"},
        {"states": states_for_stage("all"), "keyword": "code-丙站"},
        {"states": states_for_stage("all"), "status": "待反馈"},
        {"states": states_for_stage("all"), "decision": "reject"},
        {"states": states_for_stage("all"), "event_types": ["站房环境"]},
        {"states": states_for_stage("all"), "level": "P2"},
        {"states": states_for_stage("all"), "data_impact": "有数据影响"},
        {"states": states_for_stage("all"), "date_from": "2026-12-10", "date_to": "2026-12-10"},
        {"states": states_for_stage("all"), "date_from": "2026-12-11"},
    ]
    for case in cases:
        db_result = await module.query_workbench_events_async(**case)
        file_result = await _file_result(file_service, **case)
        assert db_result == file_result, case
        assert db_result == await module.query_workbench_events_async(**case)  # 重复执行计划稳定
    default_view = await module.query_workbench_events_async(states=states_for_stage(""))
    assert default_view["counts"] == {"review": 4, "blocked": 0, "working": 2, "queued": 0, "done": 1}
    assert default_view["attention_count"] == 1
    assert [row["event_id"] for row in default_view["events"]] == [
        "EV-B", "EV-A", "EV-C", "EV-D", "EV-F", "EV-W",
    ]


@pytest.mark.asyncio
async def test_workbench_query_reads_event_data_fields_only_for_the_page(queue_db):
    module, statements, _ = queue_db
    statements.clear()
    payload = await module.query_workbench_events_async(states=states_for_stage("all"), limit=2)
    assert len(payload["events"]) == 2
    event_statements = [
        " ".join(statement.split()) for statement in statements if "FROM smart_events" in statement
    ]
    # 轻量扫描联审核记录、不选 data（只有 WHERE 的判定谓词提到 data）；事件文档字段只按当前页编号取
    assert len(event_statements) == 2
    light = [statement for statement in event_statements if "LEFT OUTER JOIN task_reviews" in statement]
    page = [statement for statement in event_statements if statement not in light]
    assert len(light) == 1 and "SELECT smart_events.event_id AS event_id" in light[0]
    assert "smart_events.data" not in light[0]
    assert len(page) == 1 and "smart_events.event_id IN" in page[0]
    # 当前页事件文档只按当前页编号取（整份 data 单次解压，SQLite 测试库不做 jsonb 减号）
    selected = page[0].split(" FROM smart_events", 1)[0]
    assert "smart_events.event_id AS event_id" in selected and "smart_events.data AS data" in selected
    # 研判卡只对存在未结束 / 失败卡的事件取，不整表读卡
    card_statements = [statement for statement in statements if "FROM smart_event_tasks" in statement]
    assert card_statements and all("smart_event_tasks.status IN" in statement for statement in card_statements)


def test_workbench_page_statement_strips_unused_jsonb_blocks_on_postgresql():
    statement = smart_event_db._workbench_page_statement(["e1"], slim=True)
    sql = " ".join(statement.compile(
        dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}).string.split())
    # 队列不用的结构化研判正文 / 研判历程 / 操作记录不传，工单内容单独取
    assert "((smart_events.data - 'ai_structured_judgment') - 'judgment_history') - 'operation_records'" in sql
    assert "(smart_events.data -> 'ai_structured_judgment') -> 'work_order_content'" in sql
    assert "(smart_events.data -> 'ai_structured_judgment') -> 'narrative'" not in sql
    assert "smart_events.event_id IN ('e1')" in sql


def test_workbench_index_is_partial_covering_and_matches_migration():
    index = next(item for item in SmartEventDB.__table__.indexes if item.name == QUEUE_INDEX)
    ddl = " ".join(str(CreateIndex(index).compile(dialect=postgresql.dialect())).split())
    assert ddl.startswith(f"CREATE INDEX {QUEUE_INDEX} ON smart_events ((data ->> 'review_id')) INCLUDE (")
    assert "WHERE coalesce(data->>'review_id', '') <> ''" in ddl
    included = ddl.split("INCLUDE (", 1)[1].split(")", 1)[0].split(", ")
    migration = (Path(__file__).resolve().parents[2] / "app" / "db" / "migrations"
                 / "028_create_smart_events_workbench_index.sql").read_text(encoding="utf-8")
    assert "CREATE INDEX IF NOT EXISTS ix_smart_events_workbench" in migration
    assert "WHERE coalesce(data->>'review_id', '') <> ''" in migration
    migration_columns = migration.split("INCLUDE (", 1)[1].split(")", 1)[0]
    migration_columns = [column.strip() for column in " ".join(migration_columns.split()).split(",")]
    assert migration_columns == included
    # 队列轻量扫描读的列都在索引里，Index Only Scan 才不用回表
    for column in ("event_id", "event_name", "initial_event_name", "site_id", "site_name", "event_type",
                   "ai_event_type", "ai_suggested_level", "archived", "event_status", "updated_at"):
        assert column in included


@pytest.mark.asyncio
async def test_workbench_query_keeps_one_row_per_event_when_reviews_repeat(queue_db):
    module, _, sessions = queue_db
    # 同一事件出现第二条审核记录（更晚）：轻量行不重复、按最新一条分类，页内也投影同一条
    async with sessions() as session:
        session.add(_review_row(_review("r-a2", "EV-A", "archived", version=3, updated="2026-12-10T15:00:00")))
        await session.commit()
    result = await module.query_workbench_events_async(states=states_for_stage("all"), limit=50)
    rows = [row for row in result["events"] if row["event_id"] == "EV-A"]
    assert len(rows) == 1
    assert (rows[0]["review_id"], rows[0]["review_state"], rows[0]["stage"]) == ("r-a2", "archived", "done")
    assert result["counts"]["done"] == 2
