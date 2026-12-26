{{ config(
    indexes=[
        {'columns': ['execution_id'], 'unique': True},
        {'columns': ['task_id']},
        {'columns': ['audit_window_start']},
        {'columns': ['audit_line']},
    ],
    post_hook=[
        "GRANT SELECT ON {{ this }} TO agent_reader",
    ],
) }}

-- ============================================================
-- mart_routine_audit_effectiveness 广东例行工单审核成效（一期）
-- 口径来源: scheduled_task_results.metrics.ops_audit_run_rules
--   仅 gd_routine_work_order_audit(常规站六类) / gd_sup_station_work_order_audit(组分站两类)
--   1) 仅执行状态 success 且 metrics 完整的记录；
--   2) 仅有效整批: report_ready 明确为 true、order_type_count 达到该任务线完整类型数
--      且无单号过滤(局部复查、失败、指标非法、未就绪或缺 report_ready 的记录不进入)；
--      问题工单数大于审核工单数的指标自相矛盾，同样不进入；
--      未就绪/缺字段记录在排名前排除，新未完成轮次不得覆盖同窗口旧的就绪整批；
--   3) 同任务线 × 同审核窗口取 completed_at 最后一轮(并列取 execution_id 最大)；
--      审核窗口被更晚完成的有效整批完全包含的批次(如同一周先按整周、后按月末
--      扩展窗口重跑)已被覆盖，不进入本表，避免问题线索重复累计；
--   4) 一行 = 一个有效审核整批；互不包含的重叠窗口用 overlap_gap 标记(两侧都标)，
--      跨批次业务键去重由确定性汇总工具按明细完成(缺明细时明示缺口，不在此伪造)。
--   5) due_order_count = 同窗口同范围独立应审工单数(覆盖率分母，取当前工单宽表；
--      范围: 状态 Finish/Doing/Wait，不含作废；主网六类/组分站两类且限 10 家运维单位)。
-- 数据模型与隔离(不依赖也不存在 scheduled_task_results.project_id/owner_user_id 列):
--   - 任务身份只认广东项目 project.yaml scheduled_tasks 声明的两条项目公共系统任务
--     (种子 owner_user_id=system、workspace_entry.enabled=true，按既有公共任务可见规则)；
--   - 用户隔离通过 public.conversation_catalog 核实执行会话归属(task executor 按
--     task.owner_user_id 登记会话)，只保留 owner_user_id='system'；缺会话登记或非系统
--     归属的记录不进入本表(缺少归属依据时 fail-closed，不伪造归属列)；
--   - 项目隔离依赖本项目专属 guangdong_mart schema 与上述广东专属任务 ID；源表没有
--     project_id 列，无法在本模型内额外核实项目列，部署共享会话库时须先补齐来源依据。
-- 说明: 源表 public.scheduled_task_results / public.conversation_catalog 与本 mart
--       同库(广东本机 suyuan_app)。
-- 刷新: tag:frequent(每小时) 全量重建。
-- ============================================================
with raw as (
    select
        r.execution_id,
        r.task_id,
        r.completed_at,
        (r.metrics::jsonb) -> 'ops_audit_run_rules' as m
    from public.scheduled_task_results r
    join public.conversation_catalog c
      on c.session_id = r.session_id
     and c.owner_user_id = 'system'
    where r.task_id in ('gd_routine_work_order_audit', 'gd_sup_station_work_order_audit')
      and r.status = 'success'
),
parsed as (
    select
        execution_id,
        task_id,
        completed_at,
        case task_id
            when 'gd_routine_work_order_audit' then 'regular'
            else 'sup'
        end as audit_line,
        case task_id
            when 'gd_routine_work_order_audit' then '常规站'
            else '组分站'
        end as line_name,
        case task_id
            when 'gd_routine_work_order_audit' then 6
            else 2
        end as expected_order_type_count,
        nullif(m ->> 'audit_window_start', '') as audit_window_start_text,
        nullif(m ->> 'audit_window_end', '') as audit_window_end_text,
        nullif(m ->> 'order_type_count', '')::int as order_type_count,
        coalesce(nullif(m ->> 'has_order_code_filter', '')::boolean, false) as has_order_code_filter,
        nullif(m ->> 'order_count', '')::int as order_count,
        nullif(m ->> 'affected_order_count', '')::int as affected_order_count,
        nullif(m ->> 'report_issue_count', '')::int as report_issue_count,
        coalesce((m -> 'report_ready') = 'true'::jsonb, false) as report_ready,
        nullif(m ->> 'coverage_status', '') as coverage_status
    from raw
    where m is not null
),
typed as (
    select
        *,
        case
            when audit_window_start_text ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}$'
                then audit_window_start_text::timestamp
        end as audit_window_start,
        case
            when audit_window_end_text ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}$'
                then audit_window_end_text::timestamp
        end as audit_window_end
    from parsed
    where order_type_count is not null
      and order_count is not null
      and affected_order_count is not null
      and report_issue_count is not null
      and order_count >= 0
      and affected_order_count >= 0
      and report_issue_count >= 0
),
valid_full as (
    select *
    from typed
    where audit_window_start is not null
      and audit_window_end is not null
      and audit_window_end > audit_window_start
      and report_ready is true
      and order_type_count >= expected_order_type_count
      and not has_order_code_filter
      and affected_order_count <= order_count
),
ranked as (
    select
        *,
        row_number() over (
            partition by task_id, audit_window_start, audit_window_end
            order by completed_at desc nulls last, execution_id desc
        ) as rn
    from valid_full
),
selected as (
    select *
    from ranked
    where rn = 1
),
effective as (
    -- 被更晚完成、窗口完全包含它的有效整批覆盖的批次不进入本表
    select s.*
    from selected s
    where not exists (
        select 1
        from selected t
        where t.task_id = s.task_id
          and t.execution_id <> s.execution_id
          and t.audit_window_start <= s.audit_window_start
          and t.audit_window_end >= s.audit_window_end
          and (
                coalesce(t.completed_at, '-infinity'::timestamp) > coalesce(s.completed_at, '-infinity'::timestamp)
                or (
                    coalesce(t.completed_at, '-infinity'::timestamp) = coalesce(s.completed_at, '-infinity'::timestamp)
                    and t.execution_id > s.execution_id
                )
          )
    )
),
due_counts as (
    select
        b.execution_id,
        count(distinct w.working_order_code) as due_order_count
    from effective b
    join {{ ref('mart_work_order_analysis') }} w
      on w.create_time >= b.audit_window_start
     and w.create_time < b.audit_window_end
     and w.order_status in ('Finish', 'Doing', 'Wait')
     and (
        (
            b.task_id = 'gd_routine_work_order_audit'
            and w.order_type in (
                'Check', 'SECCheck', 'SECCheckCnemc',
                'SECFlightCheck', 'Inspection', 'WorkRectify'
            )
        )
        or (
            b.task_id = 'gd_sup_station_work_order_audit'
            and w.order_type in ('SupCheck', 'SupSECCheck')
            and exists (
                select 1
                from {{ ref('dim_station') }} d
                where d.station_id = w.station_id::text
                  and d.operation_unit_name in (
                      '202805贝瑟', '202805博之越', '202805科迪隆', '202805蓝盾',
                      '202805力合科技', '202805鹏宇', '202805武汉天虹', '202805祥得',
                      '202805壹点', '202805中科光电'
                  )
            )
        )
     )
    group by b.execution_id
),
with_overlap as (
    select
        b.*,
        -- 与同任务线其他有效批次窗口重叠：前面有批次越过了本批次起点，或后面有批次起点早于本批次终点
        coalesce(
            max(b.audit_window_end) over (
                partition by b.task_id
                order by b.audit_window_start, b.audit_window_end
                rows between unbounded preceding and 1 preceding
            ) > b.audit_window_start
            or min(b.audit_window_start) over (
                partition by b.task_id
                order by b.audit_window_start, b.audit_window_end
                rows between 1 following and unbounded following
            ) < b.audit_window_end,
            false
        ) as overlap_gap
    from effective b
)
select
    b.execution_id,
    b.task_id,
    b.audit_line,
    b.line_name,
    b.audit_window_start,
    b.audit_window_end,
    to_char(b.audit_window_start, 'YYYY-MM') as audit_month,
    b.completed_at,
    b.order_type_count,
    b.order_count,
    b.affected_order_count,
    b.report_issue_count,
    b.report_ready,
    b.coverage_status,
    d.due_order_count,
    b.overlap_gap,
    now()::timestamp as refreshed_at
from with_overlap b
left join due_counts d
       on d.execution_id = b.execution_id
