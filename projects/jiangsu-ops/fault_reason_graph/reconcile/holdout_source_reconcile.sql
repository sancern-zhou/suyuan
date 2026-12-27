-- 留出集来源对账：故障工单 FaultProcess 节点里的原因叙事（submitremark）。
--
-- 整份文件一次执行，所有语句共享同一个快照：
--   psql -v ON_ERROR_STOP=1 -f holdout_source_reconcile.sql
-- 或用同目录的 run_holdout_source_reconcile.py（只输出计数）。
-- 每条语句前有 `-- @名称` 标记，文档里的数字按名称引用。
-- 只读：只做计数与时间范围，不输出工单内容。
--
-- 口径（每条语句都写完整子句，便于单条复制重放）：
--   叙事行   = 故障单（ordertype = 'Fault'）的 FaultProcess 节点行
--   非空     = submitremark 去空白后长度 > 0
--   非作废文本 = submitremark 去空白后 <> '作废'
--   S9       = 非空 且 非作废文本（不限工单是否作废）
--   有效     = 工单未作废（iscancel IS NOT TRUE） 且 S9
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;

-- @q01_all_work_orders
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order";

-- @q02_fault_orders
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order"
WHERE ordertype = 'Fault';

-- @q03_fault_cancelled
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order"
WHERE ordertype = 'Fault' AND iscancel IS TRUE;

-- @q04_fault_by_status
SELECT orderstatus, count(*) AS n
FROM "jiangsu_ods"."mtc_working_order"
WHERE ordertype = 'Fault'
GROUP BY 1
ORDER BY 2 DESC;

-- @q05_faultprocess_rows
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess';

-- @q06_faultprocess_rows_nonempty
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND length(btrim(coalesce(d.submitremark, ''))) > 0;

-- @q07_nonempty_void_text
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND length(btrim(coalesce(d.submitremark, ''))) > 0
  AND btrim(d.submitremark) = '作废';

-- @q08_s9_rows
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND length(btrim(coalesce(d.submitremark, ''))) > 0
  AND btrim(d.submitremark) <> '作废';

-- @q09_s9_rows_from_cancelled_orders
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND length(btrim(coalesce(d.submitremark, ''))) > 0
  AND btrim(d.submitremark) <> '作废'
  AND w.iscancel IS TRUE;

-- @q10_s9_rows_by_non_finish_status
SELECT w.orderstatus, count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND length(btrim(coalesce(d.submitremark, ''))) > 0
  AND btrim(d.submitremark) <> '作废'
  AND w.orderstatus <> 'Finish'
GROUP BY 1;

-- @q11_effective_rows
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND w.iscancel IS NOT TRUE
  AND length(btrim(coalesce(d.submitremark, ''))) > 0
  AND btrim(d.submitremark) <> '作废';

-- @q12_effective_orders
SELECT count(DISTINCT d.workingordercode) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND w.iscancel IS NOT TRUE
  AND length(btrim(coalesce(d.submitremark, ''))) > 0
  AND btrim(d.submitremark) <> '作废';

-- @q13_void_text_in_effective_orders
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND w.iscancel IS NOT TRUE
  AND btrim(coalesce(d.submitremark, '')) = '作废';

-- @q14_effective_distinct_text
SELECT count(DISTINCT regexp_replace(btrim(d.submitremark), '\s+', '', 'g')) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND w.iscancel IS NOT TRUE
  AND length(btrim(coalesce(d.submitremark, ''))) > 0
  AND btrim(d.submitremark) <> '作废';

-- @q15_effective_create_range
SELECT min(w.createtime) AS lo, max(w.createtime) AS hi
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND w.iscancel IS NOT TRUE
  AND length(btrim(coalesce(d.submitremark, ''))) > 0
  AND btrim(d.submitremark) <> '作废';

-- @q16_orders_by_row_count
SELECT cnt, count(*) AS orders
FROM (
    SELECT d.workingordercode, count(*) AS cnt
    FROM "jiangsu_ods"."mtc_working_order_detail" d
    JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
    WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
      AND w.iscancel IS NOT TRUE
    GROUP BY 1
) t
GROUP BY 1
ORDER BY 1;

-- @q17_multi_row_orders_by_live_row
SELECT has_live, count(*) AS orders
FROM (
    SELECT d.workingordercode, bool_or(NOT d.ishistory) AS has_live
    FROM "jiangsu_ods"."mtc_working_order_detail" d
    JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
    WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
      AND w.iscancel IS NOT TRUE
    GROUP BY 1
    HAVING count(*) > 1
) t
GROUP BY 1
ORDER BY 1;

-- @q18_ishistory_breakdown_all_rows
SELECT d.ishistory, count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND w.iscancel IS NOT TRUE
GROUP BY 1;

-- @q19_single_row_orders_marked_history
SELECT count(*) AS n
FROM (
    SELECT d.workingordercode
    FROM "jiangsu_ods"."mtc_working_order_detail" d
    JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
    WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
      AND w.iscancel IS NOT TRUE
    GROUP BY 1
    HAVING count(*) = 1 AND bool_and(d.ishistory)
) t;

-- @q20_prevdetail_chain_closed
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND w.iscancel IS NOT TRUE
  AND d.ishistory
  AND EXISTS (
      SELECT 1
      FROM "jiangsu_ods"."mtc_working_order_detail" p
      WHERE p.id = d.prevdetailid
        AND p.workingordercode = d.workingordercode
        AND p.processstep = 'FaultProcess'
  );

-- @q21_prevdetail_null_among_history_rows
SELECT count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND w.iscancel IS NOT TRUE
  AND d.ishistory
  AND d.prevdetailid IS NULL;

-- @q22_multi_row_orders_by_same_text
SELECT same_text, count(*) AS orders
FROM (
    SELECT d.workingordercode,
           (count(DISTINCT regexp_replace(btrim(coalesce(d.submitremark, '')), '\s+', '', 'g')) = 1) AS same_text
    FROM "jiangsu_ods"."mtc_working_order_detail" d
    JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
    WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
      AND w.iscancel IS NOT TRUE
    GROUP BY 1
    HAVING count(*) > 1
) t
GROUP BY 1
ORDER BY 1;

-- @q23_max_synced_detail
SELECT max(_synced_at) AS ts
FROM "jiangsu_ods"."mtc_working_order_detail";

-- @q24_max_synced_order
SELECT max(_synced_at) AS ts
FROM "jiangsu_ods"."mtc_working_order";

-- @q25_db_now
SELECT current_setting('TimeZone') AS tz, now() AS db_now, transaction_timestamp() AS tx_start;

-- @q26_orders_by_row_count_with_effective_rows
-- 单行 / 多行工单差异：每个行数档里有多少工单、多少工单至少有一行有效叙事、有效叙事行落在哪里、
-- 多行工单里有效叙事是同文重复还是确有不同内容。
WITH per_order AS (
    SELECT d.workingordercode,
           count(*) AS rows_total,
           count(*) FILTER (
               WHERE length(btrim(coalesce(d.submitremark, ''))) > 0 AND btrim(d.submitremark) <> '作废'
           ) AS rows_effective,
           count(DISTINCT regexp_replace(btrim(d.submitremark), '\s+', '', 'g')) FILTER (
               WHERE length(btrim(coalesce(d.submitremark, ''))) > 0 AND btrim(d.submitremark) <> '作废'
           ) AS distinct_texts
    FROM "jiangsu_ods"."mtc_working_order_detail" d
    JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
    WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
      AND w.iscancel IS NOT TRUE
    GROUP BY 1
)
SELECT rows_total,
       count(*) AS orders,
       count(*) FILTER (WHERE rows_effective > 0) AS orders_with_effective,
       coalesce(sum(rows_effective), 0) AS effective_rows,
       count(*) FILTER (WHERE rows_effective > 1 AND distinct_texts = 1) AS orders_repeated_text,
       count(*) FILTER (WHERE distinct_texts >= 2) AS orders_distinct_texts
FROM per_order
GROUP BY 1
ORDER BY 1;

-- @q27_ishistory_breakdown_effective_rows
SELECT d.ishistory, count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND w.iscancel IS NOT TRUE
  AND length(btrim(coalesce(d.submitremark, ''))) > 0
  AND btrim(d.submitremark) <> '作废'
GROUP BY 1;

-- @q28_ishistory_breakdown_s9_rows
SELECT d.ishistory, count(*) AS n
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND length(btrim(coalesce(d.submitremark, ''))) > 0
  AND btrim(d.submitremark) <> '作废'
GROUP BY 1;

-- @q29_s9_rows_created_after_previous_report
-- 上一稿取数时点是 2026-12-27 23:03（两次独立连接）。这里数清此后新建的故障单带进了多少行叙事，
-- 用来解释两稿之间的差值，而不是靠口头归因。
SELECT count(*) AS s9_rows,
       count(*) FILTER (WHERE d.ishistory) AS history_rows,
       count(DISTINCT d.workingordercode) AS orders
FROM "jiangsu_ods"."mtc_working_order_detail" d
JOIN "jiangsu_ods"."mtc_working_order" w ON w.workingordercode = d.workingordercode
WHERE w.ordertype = 'Fault' AND d.processstep = 'FaultProcess'
  AND w.createtime >= '2026-12-27 23:03:00'
  AND length(btrim(coalesce(d.submitremark, ''))) > 0
  AND btrim(d.submitremark) <> '作废';

COMMIT;
