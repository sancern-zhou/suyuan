// 工作台"任务执行详情"页签的数据逻辑：把当前工作项对应的执行记录整理成"轮次"。
// 不依赖 Vue 与接口模块（取数函数由页签组件注入），可以直接用 node --test 覆盖。
import { localDay } from './jiangsuReviewWorkbenchQueue.js'

const DAY = 24 * 60 * 60 * 1000

// 执行记录接口只能按任务和日期段查询，没有按执行 ID 取单条的入口。以一次执行的大致时间
// 为中心取一个日期段（向前多留两天：排队和执行都可能比提交审核早不少），再按执行 ID 认领。
export function executionWindow(time) {
  const parsed = time ? new Date(time).getTime() : Number.NaN
  const center = Number.isNaN(parsed) ? Date.now() : parsed
  return { startDate: localDay(new Date(center - 2 * DAY)), endDate: localDay(new Date(center + DAY)) }
}

// 日期段里的记录可能多于一页，翻页找，找不到就返回 null。
export async function findExecution(fetchResults, { taskId, executionId, aroundTime }, { maxPages = 10 } = {}) {
  if (!taskId || !executionId) return null
  const { startDate, endDate } = executionWindow(aroundTime)
  for (let page = 1; page <= maxPages; page += 1) {
    const { results, totalPages } = await fetchResults({ taskId, page, pageSize: 100, startDate, endDate })
    const found = (results || []).find(record => record.execution_id === executionId)
    if (found) return found
    if (page >= totalPages) return null
  }
  return null
}

// 智能事件的每一轮研判对应一张任务卡片；工单审核只有产出当前审核的那一次执行。
// record 是认领到的执行记录，取不到时为 null；lookupFailed 表示查询本身失败（如任务已删除），
// 两者在页签里的说法不同，不混为一谈。
export async function buildRounds({ item, cards = [], findRecord }) {
  const sourceExecutionId = item.review?.execution_id
  const claim = async round => {
    let record = null
    let lookupFailed = false
    if (round.executionId) {
      try {
        record = await findRecord({ taskId: round.taskId, executionId: round.executionId, aroundTime: round.time })
      } catch {
        lookupFailed = true
      }
    }
    return { ...round, record, lookupFailed, isSource: Boolean(round.executionId) && round.executionId === sourceExecutionId }
  }

  if (item.kind !== 'smart_event') {
    const review = item.review || {}
    return [await claim({
      key: item.reviewId, index: 1, title: review.task_name || '本次审核的来源执行',
      status: '', time: review.updated_at, taskId: review.task_id, executionId: review.execution_id, summary: ''
    })]
  }

  const ordered = [...cards].sort((a, b) => String(a.created_at || '').localeCompare(String(b.created_at || '')))
  const rounds = []
  for (const [index, card] of ordered.entries()) {
    rounds.push(await claim({
      key: card.task_id,
      index: index + 1,
      title: card.title || '',
      status: card.status || '',
      time: card.updated_at || card.created_at,
      attempts: card.automatic_attempts,
      retryExhausted: Boolean(card.retry_exhausted),
      nextRetryAt: card.next_retry_at || '',
      taskId: card.scheduled_task_id || item.review?.task_id,
      executionId: card.execution_id || '',
      summary: card.final_response || '',
      card
    }))
  }
  return rounds
}
