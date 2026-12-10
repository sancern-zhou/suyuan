// 故障工单审核工作区的 Agent 命令契约。
// Agent 通过工具结果里的 data.ui_command 驱动右侧「工单审核」tab；
// 人工反馈在故障工单审核工作台内提交。

export const FAULT_WORK_ORDER_WORKBENCH_ID = 'jiangsu-fault-work-order-review'
export const OPEN_FAULT_WORK_ORDER_WORKBENCH = Symbol('open-fault-work-order-workbench')

export const WORK_ORDER_REVIEW_STATUS = Object.freeze({
  awaiting_judgment: '待研判',
  awaiting_review: '待人工反馈',
  passed: '已通过',
  rerun_queued: '待增量研判',
  rerun_running: '增量研判中',
  rerun_failed: '增量研判失败',
  legacy_rejected: '已退回',
})

export const workOrderReviewStatus = entry => entry?.status || WORK_ORDER_REVIEW_STATUS[entry?.review_state] || '待研判'

export function isJiangsuFaultWorkOrderReview(review) {
  return review?.task_id === 'jiangsu_fault_work_order_review'
    || (review?.category === '工单审核' && String(review.subject_id || '').startsWith('FA'))
}

export function workOrderJudgmentReason(judgment) {
  return [judgment?.key_reason, judgment?.comment, judgment?.summary]
    .find(value => typeof value === 'string' && value.trim())?.trim() || ''
}

export function workOrderFeedbackTarget(entry, judgment) {
  if (entry?.review_state !== 'awaiting_review') return null
  const { working_order_code: code, review_id, review_version: version } = entry
  if (!code || !review_id || !Number.isInteger(version) || version < 1) return null
  if (judgment?.review_id !== review_id || judgment.version !== version) return null
  return { code, review_id, version }
}

export function workOrderFeedbackBody(target, verdict, reason = '') {
  if (verdict !== 'pass' && verdict !== 'fail') throw new Error('请选择通过或不通过。')
  const body = { review_id: target.review_id, version: target.version, verdict }
  if (verdict === 'fail') {
    const explanation = reason.trim()
    if (!explanation) throw new Error('请填写不通过的原因。')
    body.reason = explanation
  }
  return body
}

export const WORK_ORDER_REVIEW_COMMANDS = Object.freeze({
  OPEN: 'open_work_order_review',
})

export function extractWorkOrderReviewCommand(messages = []) {
  for (const message of [...messages].reverse()) {
    if (message?.type !== 'tool_result') continue
    const result = message.data?.result || {}
    const command = result.data?.ui_command || result.ui_command
    if (command?.type === WORK_ORDER_REVIEW_COMMANDS.OPEN && command.working_order_code) {
      return command
    }
  }
  return null
}
