-- 定时任务结构化结果增加可聚合指标列。
-- {tool_name: {指标名: 标量}}：由工具在返回体顶层声明 metrics，执行收尾时
-- 确定性收集入库，供助手直接求和/去重，不必回读产物文件重算。
-- 列类型跟随本表既有 JSON 列（create_all 建出的即 json）。
ALTER TABLE scheduled_task_results
    ADD COLUMN IF NOT EXISTS metrics JSON NOT NULL DEFAULT '{}'::json;
