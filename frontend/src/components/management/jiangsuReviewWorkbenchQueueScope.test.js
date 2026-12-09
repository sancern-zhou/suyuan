import assert from 'node:assert/strict'
import { test } from 'node:test'

import { createSmartEventReviewQueue, createWorkOrderReviewQueue } from './jiangsuReviewWorkbenchQueue.js'

test('队列只向接口要本类别的审核结果：取数函数收到 (偏移, 类别)', async () => {
  const calls = []
  const loadReviews = async (...args) => {
    calls.push(args)
    return { reviews: [] }
  }
  await createWorkOrderReviewQueue(loadReviews).fetch({ filters: {}, stage: '', offset: 0, limit: 50 })
  await createSmartEventReviewQueue(loadReviews).fetch({ filters: {}, stage: '', offset: 50, limit: 50 })

  assert.deepEqual(calls, [[0, '工单审核'], [0, '智能事件']])
})

test('接口按类别过滤后，队列仍只收本类别的行并按场景分页', async () => {
  const rows = [
    { review_id: 'w1', category: '工单审核', subject_id: 'FA1', title: '工单一', status: 'pending_review', updated_at: '2026-12-05T09:00:00+08:00' },
    { review_id: 'w2', category: '工单审核', subject_id: 'FA2', title: '工单二', status: 'pending_review', updated_at: '2026-12-05T10:00:00+08:00' },
    { review_id: 'x1', category: '故障诊断', subject_id: 'DG1', title: '其他类别', status: 'pending_review', updated_at: '2026-12-05T11:00:00+08:00' }
  ]
  const queue = createWorkOrderReviewQueue(async () => ({ reviews: rows, total: rows.length }))

  const page = await queue.fetch({ filters: {}, stage: '', offset: 0, limit: 1 })

  assert.deepEqual(page.items.map(item => item.subjectId), ['FA2'])
  assert.equal(page.total, 2)
})
