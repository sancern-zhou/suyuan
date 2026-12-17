-- smart_events 工作台队列索引（2026-12-17）：审核工作台的智能事件队列每次取数要对
-- smart_events 做 6 次顺序扫描（916 活行 / 约 31MB 活数据，表却膨胀到 3.0GB，且每行
-- data JSONB 解压约 40µs），单次请求 2.2~2.9s，前端还每 15 秒轮询一次。
-- 本索引只收带审核指针的事件，并把队列分类 / 计数 / 筛选项要用的列放进 INCLUDE，
-- 查询走 Index Only Scan，不回表、不解压 data（实测 4~12ms）。
-- 查询见 jiangsu_smart_event_db.query_workbench_events_async；干净 schema 由模型的
-- __table_args__ 建同款索引。建索引需扫一遍堆表（SHARE 锁，阻塞写入约 1 秒），
-- 请避开每分钟的研判队列 tick。已有库为幂等可重复执行。
-- Apply after 027 to DATABASE_URL (not SESSION_DATABASE_URL).
BEGIN;
CREATE INDEX IF NOT EXISTS ix_smart_events_workbench
    ON smart_events ((data->>'review_id'))
    INCLUDE (event_id, event_name, initial_event_name, site_id, site_name, event_type, ai_event_type,
             ai_suggested_level, archived, event_status, updated_at)
    WHERE coalesce(data->>'review_id', '') <> '';
COMMIT;
