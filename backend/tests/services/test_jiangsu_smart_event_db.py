from contextlib import asynccontextmanager
from datetime import datetime

import pytest
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.schema import CreateTable


@compiles(JSONB, "sqlite")
def compile_jsonb_as_sqlite_json(type_, compiler, **kwargs):
    return "JSON"


from app.db.models.jiangsu_smart_event_db import SmartEventDB, SmartEventStateDB
from app.db.models.jiangsu_task_review_db import TaskReviewDB
from app.services import jiangsu_smart_event_db


@pytest.mark.asyncio
async def test_overview_stats_follow_all_filters_instead_of_page_or_store(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'events.db').as_posix()}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def isolated_session():
        async with sessions() as session:
            yield session

    monkeypatch.setattr("app.db.sync_bridge.bridge_session", isolated_session)

    def event(event_id, *, name, status="待研判", event_type="数据", level="P1",
              site_id="A", site_name="甲站", response="已完成", occurred="2026-09-10T10:00:00",
              review_id=None, archived=False):
        return SmartEventDB(
            event_id=event_id,
            data={"event_id": event_id, "ai_judgment": {"final_response": response}, "review_id": review_id},
            event_name=name,
            initial_event_name=name,
            event_status=status,
            event_type=event_type,
            ai_suggested_level=level,
            site_id=site_id,
            site_name=site_name,
            latest_occurrence_time=datetime.fromisoformat(occurred) if occurred else None,
            archived=archived,
        )

    # smart_events 的有效时间索引带 NULLS LAST，SQLite 建不了；测试只验证查询结果，不建索引
    async with engine.begin() as connection:
        for table in (SmartEventDB.__table__, SmartEventStateDB.__table__, TaskReviewDB.__table__):
            await connection.run_sync(lambda conn, table=table: conn.execute(CreateTable(table)))
    try:
        async with sessions() as session:
            session.add_all([
                event("1", name="仪器波动", review_id="archived"),
                event("2", name="仪器波动", response=""),
                event("3", name="站房环境", response="", site_id="", site_name="乙站", occurred="2026-09-10T09:00:00"),
                event("4", name="历史波动", response="", site_id="C", site_name="丙站", occurred="2026-09-01T10:00:00"),
                event("5", name="其他类型", response="", event_type="运维", site_id="D", site_name="丁站"),
                event("6", name="较低等级", response="", level="P2", site_id="E", site_name="戊站"),
                event("7", name="不同关键词", response="", site_id="F", site_name="己站"),
                event("8", name="无时间波动", response="", site_id="G", site_name="庚站", occurred=None),
            ])
            session.add_all([
                TaskReviewDB(review_id="archived", subject_id="1", status="archived"),
                SmartEventStateDB(key="last_sync", value={"synced_at": "2026-09-10T10:30:00"}),
            ])
            await session.commit()

        window = {"start_time": datetime(2026, 9, 10), "end_time": datetime(2026, 9, 11)}
        overview = await jiangsu_smart_event_db.query_events_overview_async(
            **window, event_type="数据", level="P1", keyword="波动", limit=1, offset=0,
        )
        second_page = await jiangsu_smart_event_db.query_events_overview_async(
            **window, event_type="数据", level="P1", keyword="波动", limit=1, offset=1,
        )

        expected_stats = {"total": 3, "pending": 2, "stations": 2}
        assert [item["event_id"] for item in overview["events"]] == ["1"]
        assert [item["event_id"] for item in second_page["events"]] == ["2"]
        assert overview["total"] == second_page["total"] == 3
        assert overview["stats"] == second_page["stats"] == expected_stats
        assert overview["filters"] == {"statuses": ["待研判"], "types": ["数据", "运维"], "levels": ["P1", "P2"]}
        assert overview["last_sync"] == {"synced_at": "2026-09-10T10:30:00"}

        archived = await jiangsu_smart_event_db.query_events_overview_async(
            **window, status="已归档", keyword="波动", limit=10,
        )
        assert [item["event_id"] for item in archived["events"]] == ["1"]
        assert archived["stats"] == {"total": 1, "pending": 0, "stations": 1}

        pending = await jiangsu_smart_event_db.query_events_overview_async(
            **window, status="待研判", keyword="波动", station_codes=["A"], limit=10,
        )
        assert {item["event_id"] for item in pending["events"]} == {"2"}
        assert pending["stats"] == {"total": 1, "pending": 1, "stations": 1}

        no_match = await jiangsu_smart_event_db.query_events_overview_async(**window, keyword="不存在", limit=10)
        assert no_match["total"] == 0
        assert no_match["stats"] == {"total": 0, "pending": 0, "stations": 0}

        named_site = await jiangsu_smart_event_db.query_events_overview_async(**window, keyword="站房环境", limit=10)
        assert named_site["stats"] == {"total": 1, "pending": 1, "stations": 1}
        assert named_site["filters"]["types"] == ["数据", "运维"]
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_save_store_leaves_unchanged_cards_to_concurrent_writers(tmp_path, monkeypatch):
    """整库快照保存时不回写没动过的研判卡：别的写入方刚落库的派发状态不能被旧快照换回去。

    2026-12-27 实例：人工重判把卡置为「执行中」后，每分钟回扫用它加载时的旧快照保存，
    卡被整表覆盖回「待执行」，模型提交全部被拒。
    """
    from copy import deepcopy
    from app.db.models.jiangsu_smart_event_db import SmartEventTaskDB
    from app.services.jiangsu_smart_event_store import StoreSnapshot

    monkeypatch.setattr("app.services.jiangsu_smart_event_db.get_data_registry", lambda: tmp_path)
    statements = []

    class Session:
        def begin(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, stmt):
            statements.append(stmt)

        async def fetchall(self):
            return []

    monkeypatch.setattr("app.db.sync_bridge.bridge_session", Session)
    monkeypatch.setattr("app.services.jiangsu_smart_event_db._packages",
                        lambda: type("Packages", (), {"write_evidence_only": staticmethod(lambda event: None)})())

    def card(task_id, status):
        return {"task_id": task_id, "event_id": "ev", "task_type": "ai_judgment", "status": status,
                "created_at": "2026-12-27T14:03:20+08:00", "updated_at": "2026-12-27T14:03:20+08:00"}

    # 回扫加载时的快照：两张卡都是「待执行」。加载后人工重判把 task:manual 派发（库里已是「执行中」），
    # 回扫自己只改了 task:other。
    snapshot = {"events": [{"event_id": "ev", "updated_at": "2026-12-27T14:03:00+08:00"}],
                "tasks": [card("task:manual", "待执行"), card("task:other", "待执行")],
                "automation": {"ai_auto_start_at": "2026-12-27T13:38:03+08:00"}}
    def written_cards():
        # 多行 insert 的编译参数按「列名_m<行号>」命名
        return [value for stmt in statements if getattr(getattr(stmt, "table", None), "name", "")
                == SmartEventTaskDB.__tablename__
                for key, value in sorted(stmt.compile().params.items()) if key.startswith("task_id_")]

    store = StoreSnapshot(deepcopy(snapshot), deepcopy(snapshot))
    store["tasks"][1]["status"] = "执行失败"
    await jiangsu_smart_event_db.save_store_async(store)
    assert written_cards() == ["task:other"]

    # 没有快照的调用方（直接拼 store 保存）保持整表写入
    statements.clear()
    await jiangsu_smart_event_db.save_store_async({"events": [], "tasks": [card("task:a", "待执行")]})
    assert written_cards() == ["task:a"]


@pytest.mark.asyncio
async def test_save_store_leaves_unchanged_events_to_concurrent_writers(tmp_path, monkeypatch):
    """整库快照保存时不回写没动过的事件：别的写入方刚落库的研判结论不能被旧快照换回去。

    2026-12-28 实例：研判结论回写后，同一分钟在跑的回扫用它加载时的旧快照保存，
    事件被整表覆盖回「未研判」，而卡片已是「已完成」。
    """
    from copy import deepcopy
    from app.db.models.jiangsu_smart_event_db import SmartEventDB, SmartEventTaskDB
    from app.services.jiangsu_smart_event_store import StoreSnapshot

    monkeypatch.setattr("app.services.jiangsu_smart_event_db.get_data_registry", lambda: tmp_path)
    statements = []

    class Session:
        def begin(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self, stmt):
            statements.append(stmt)
            return self

        def all(self):
            return []

    monkeypatch.setattr("app.db.sync_bridge.bridge_session", Session)
    monkeypatch.setattr("app.services.jiangsu_smart_event_db._packages",
                        lambda: type("Packages", (), {"write_evidence_only": staticmethod(lambda event: None)})())

    def event():
        return {"event_id": "ev", "event_status": "未研判", "updated_at": "2026-12-28T14:01:23+08:00"}

    def card(status):
        return {"task_id": "task:a", "event_id": "ev", "task_type": "ai_judgment", "status": status,
                "created_at": "2026-12-28T14:04:17+08:00", "updated_at": "2026-12-28T14:04:17+08:00"}

    def written(table, key):
        return [value for stmt in statements if getattr(getattr(stmt, "table", None), "name", "") == table
                for name, value in sorted(stmt.compile().params.items()) if name.startswith(key + "_")]

    snapshot = {"events": [event()], "tasks": [card("待执行")]}

    # 回扫只改了卡；加载后研判回写已把事件更新（库里不再是快照里的样子）。
    store = StoreSnapshot(deepcopy(snapshot), deepcopy(snapshot))
    store["tasks"][0]["status"] = "执行中"
    await jiangsu_smart_event_db.save_store_async(store)
    assert written(SmartEventDB.__tablename__, "event_id") == []
    assert written(SmartEventTaskDB.__tablename__, "task_id") == ["task:a"]

    # 调用方改过的事件照常写入。
    statements.clear()
    store = StoreSnapshot(deepcopy(snapshot), deepcopy(snapshot))
    store["events"][0]["event_status"] = "待复核"
    await jiangsu_smart_event_db.save_store_async(store)
    assert written(SmartEventDB.__tablename__, "event_id") == ["ev"]

    # 没有快照的调用方保持整表写入。
    statements.clear()
    await jiangsu_smart_event_db.save_store_async({"events": [event()], "tasks": []})
    assert written(SmartEventDB.__tablename__, "event_id") == ["ev"]


def test_db_load_takes_normalized_events_as_snapshot_baseline(monkeypatch, tmp_path):
    """库模式：加载期补的状态、改写的时间不算调用方的改动，基线就是调用方拿到的加载态。

    2026-12-28 实例：带审核记录的事件每次加载都被归一化，与未归一化的基线比总是「有改动」，
    每次保存都整表回写，研判结论被同一分钟在跑的回扫换回「未研判」。
    """
    from copy import deepcopy

    from app.services import jiangsu_smart_event as module
    from app.services.jiangsu_smart_event_store import StoreSnapshot

    raw = {"event_id": "ev", "review_id": "review:1", "event_status": "待复核",
           "event_start_time": "2026-12-28T14:00:00+08:00",
           "clue_tags": [{"tag_category": "运维", "tag_start_time": "2026-12-28T13:50:00+08:00"}]}

    async def fake_load(event_ids=None):
        value = {"events": [deepcopy(raw)], "tasks": []}
        return StoreSnapshot(value, deepcopy(value))

    monkeypatch.setattr("app.services.task_review.load_reviews",
                        lambda ids: {"review:1": {"status": "in_disposal"}})
    monkeypatch.setattr("app.services.jiangsu_smart_event_db.load_store_async", fake_load)
    monkeypatch.setattr(module.JiangsuSmartEventService, "_db_mode", lambda self: True)
    service = module.JiangsuSmartEventService(data_root=tmp_path)

    store = service._load_store()
    assert store["events"][0]["event_status"] == "待反馈"
    assert store["events"][0]["event_start_time"] == "2026-12-28T13:50:00"
    assert store.base["events"] == store["events"]
    assert store.base["events"][0] is not store["events"][0]

    # 文件模式的基线是磁盘清单，留给保存时的三方合并用，加载期归一化不碰它。
    monkeypatch.setattr(module.JiangsuSmartEventService, "_db_mode", lambda self: False)
    event = {"event_id": "ev", "review_id": "review:1", "event_status": "待复核"}
    plain = StoreSnapshot({"events": [deepcopy(event)]}, {"events": [deepcopy(event)]})
    module.JiangsuSmartEventService._with_review_states(plain)
    assert plain["events"][0]["event_status"] == "待反馈"
    assert plain.base["events"] == [event]
