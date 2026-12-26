// 广东例行工单审核成效指标（一期）— 口径来源: mart_routine_audit_effectiveness
// 数据来源: scheduled_task_results.metrics.ops_audit_run_rules（仅两条广东例行审核线）
// 一行 = 一个有效审核整批（任务线×审核窗口取最后一轮有效整批；排除失败/局部复查/
// report_ready 非明确 true 的未就绪或缺字段记录；未就绪新轮不覆盖旧就绪整批；
// 被更晚完成且窗口完全包含它的整批覆盖的批次（如月末扩展重跑）不进入）
// 真实数据模型与隔离: scheduled_task_results 无 project_id/owner_user_id 列；本 cube
// 依赖 guangdong_mart 广东专属部署与两条广东项目系统公共任务 ID，mart 构建时通过
// conversation_catalog.owner_user_id='system' 核实会话归属，缺归属依据的记录不进入；
// Cube 层不伪造项目/用户列，无法核实归属时须回到确定性汇总工具或视为不可用。
// 口径限制:
//   - 审核工单数是已出正式报告批次的工单数（未就绪或执行失败/超时的批次整体不计入）
//   - 审核工单数/疑似异常工单数 = 批次计数合计；同窗口已去重，跨窗口业务键去重
//     在确定性汇总工具中依据明细完成（窗口互不包含地重叠且缺明细时工具返回 partial 缺口）
//   - 问题线索数 = 归并后 report_issue_count 合计（不是 final_issue_count）
//   - 覆盖率分母 = 同窗口同范围独立应审工单数（当前工单宽表，状态 Finish/Doing/Wait，
//     不含作废；组分站限 10 家运维单位）；分母为 0/缺失时不可计算
//   - 率类指标通常返回百分数 0-100，超过 100 说明分母范围与审核时不一致；覆盖状态非 complete 的批次仍计入并需说明
cube(`RoutineAuditEffectiveness`, {
  sql: `select * from guangdong_mart.mart_routine_audit_effectiveness`,

  measures: {
    batchCount: {
      type: `count`,
      title: `有效审核整批数(例行工单,report_ready=true,同窗口取最后有效整批)`,
    },
    auditedOrderCount: {
      type: `sum`,
      sql: `order_count`,
      title: `审核工单数(批次计数合计;窗口互不重叠时等价按工单号去重)`,
    },
    suspectedAbnormalOrderCount: {
      type: `sum`,
      sql: `affected_order_count`,
      title: `疑似异常工单数(报告归并问题涉及工单;窗口互不重叠时等价按工单号去重)`,
    },
    identifiedIssueCount: {
      type: `sum`,
      sql: `report_issue_count`,
      title: `识别问题线索数(归并后 report_issue_count 合计,非 final_issue_count)`,
    },
    dueOrderCount: {
      type: `sum`,
      sql: `due_order_count`,
      title: `同范围独立应审工单数(覆盖率分母;当前工单宽表口径)`,
    },
    coverageRate: {
      type: `number`,
      sql: `100.0 * ${auditedOrderCount} / nullif(${dueOrderCount}, 0)`,
      title: `审核覆盖率(%,已审工单/同范围独立应审工单;分母为0或缺失不可计算)`,
    },
    coverageEvaluableBatchCount: {
      type: `count`,
      filters: [{ sql: `${CUBE}.due_order_count > 0` }],
      title: `有独立应审分母的批次数(可计算覆盖率)`,
    },
    overlapGapBatchCount: {
      type: `count`,
      filters: [{ sql: `${CUBE}.overlap_gap` }],
      title: `与其他有效批次审核窗口重叠的批次数(累计需按业务键去重)`,
    },
  },

  dimensions: {
    auditLine: { sql: `audit_line`, type: `string`, title: `审核线代码(regular=常规站,sup=组分站)` },
    lineName: { sql: `line_name`, type: `string`, title: `审核线名称(常规站/组分站)` },
    auditMonth: { sql: `audit_month`, type: `string`, title: `审核窗口起始月份(YYYY-MM)` },
    auditWindowStart: { sql: `audit_window_start`, type: `time`, title: `审核窗口开始时间(工单创建下界,含)` },
    auditWindowEnd: { sql: `audit_window_end`, type: `time`, title: `审核窗口结束时间(工单创建上界,不含)` },
    coverageStatus: { sql: `coverage_status`, type: `string`, title: `取数覆盖状态(complete正常;其他/空按批次说明)` },
    reportReady: { sql: `report_ready`, type: `boolean`, title: `当轮报告是否就绪(本表仅含 report_ready 明确 true 的有效整批)` },
    overlapGap: { sql: `overlap_gap`, type: `boolean`, title: `是否与同任务线其他有效批次窗口重叠(互不包含的重叠两侧都为true)` },
    taskId: { sql: `task_id`, type: `string`, title: `源定时任务ID` },
    executionId: { sql: `execution_id`, type: `string`, title: `源执行ID(排障用)` },
  },
});
