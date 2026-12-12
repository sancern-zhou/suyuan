import assert from 'node:assert/strict'
import { test } from 'node:test'

import { createSmartEventReviewQueue, createWorkOrderReviewQueue } from './jiangsuReviewWorkbenchQueue.js'

test('工单请求江苏分页列表，智能事件请求工作台队列接口（服务端分页）', async () => {
  const calls = []
  const loadOrders = async query => {
    calls.push(query)
    return { orders: [], total: 0, statuses: [] }
  }
  const loadEvents = async query => {
    calls.push(query)
    return { events: [], total: 0, counts: {} }
  }
  await createWorkOrderReviewQueue(loadOrders).fetch({ filters: {}, stage: '', offset: 0, limit: 50 })
  await createSmartEventReviewQueue(loadEvents).fetch({ filters: {}, stage: '', offset: 50, limit: 50 })

  assert.deepEqual(calls, [
    { limit: 200, offset: 0 },
    { keyword: undefined, site: undefined, status: undefined, event_type: undefined, data_impact: undefined,
      date_from: undefined, date_to: undefined, stage: '', offset: 50, limit: 50 }
  ])
})

test('从历史审核卡片进入时精确定位工单号，避免同前缀的工单被选中', async () => {
  const rows = [
    { working_order_code: 'FA1', title: '历史工单一', review_state: 'passed' },
    { working_order_code: 'FA12', title: '工单十二', review_state: 'awaiting_review' },
  ]
  const queue = createWorkOrderReviewQueue(async () => ({ orders: rows, total: rows.length }))

  const page = await queue.fetch({ filters: { keyword: 'FA1', subjectId: 'FA1' }, stage: 'all', offset: 0, limit: 1 })
  assert.deepEqual(page.items.map(item => item.subjectId), ['FA1'])
  assert.equal(page.total, 1)
  assert.equal(page.items[0].title, '历史工单一')
  const search = await queue.fetch({ filters: { keyword: 'FA', subjectId: 'FA1' }, stage: 'all', offset: 0, limit: 2 })
  assert.deepEqual(search.items.map(item => item.subjectId), ['FA12', 'FA1'])
})
