import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { test } from 'node:test'

import { buildRounds, executionWindow, findExecution } from './jiangsuWorkbenchTaskRounds.js'

const read = name => fs.readFileSync(path.join(import.meta.dirname, name), 'utf8')
const at = (day, hour) => new Date(2026, 11, day, hour).toISOString()

test('执行记录按日期段取：以执行时间为中心，向前两天、向后一天', () => {
  assert.deepEqual(executionWindow(at(5, 10)), { startDate: '2026-12-03', endDate: '2026-12-06' })
})

test('按执行 ID 在日期段里认领记录，段内多于一页时翻页找', async () => {
  const pages = {
    1: [{ execution_id: 'x1' }, { execution_id: 'x2' }],
    2: [{ execution_id: 'x3' }, { execution_id: 'target' }]
  }
  const calls = []
  const fetchResults = async options => {
    calls.push(options)
    return { results: pages[options.page] || [], totalPages: 2 }
  }
  const found = await findExecution(fetchResults, { taskId: 'task-1', executionId: 'target', aroundTime: at(5, 10) })
  assert.equal(found.execution_id, 'target')
  assert.deepEqual(calls.map(call => [call.taskId, call.page, call.pageSize, call.startDate, call.endDate]), [
    ['task-1', 1, 100, '2026-12-03', '2026-12-06'],
    ['task-1', 2, 100, '2026-12-03', '2026-12-06']
  ])

  // 找不到时翻到最后一页为止
  calls.length = 0
  assert.equal(await findExecution(fetchResults, { taskId: 'task-1', executionId: 'missing', aroundTime: at(5, 10) }), null)
  assert.equal(calls.length, 2)

  // 没有任务或执行 ID 时不发请求
  calls.length = 0
  assert.equal(await findExecution(fetchResults, { taskId: '', executionId: 'target' }), null)
  assert.equal(calls.length, 0)
})

test('智能事件按研判轮次整理：按创建时间排序，标出本轮审核的来源，给跑过的轮次认领执行记录', async () => {
  const base = { event_id: 'EVT-1', task_type: 'ai_judgment', scheduled_task_id: 'sched-ai' }
  const cards = [
    { ...base, task_id: 'task:new', status: '已完成', execution_id: 'exec-new', created_at: at(4, 10), updated_at: at(4, 11), final_response: '判定为仪器故障' },
    { ...base, task_id: 'task:queued', status: '待执行', created_at: at(4, 12), next_retry_at: at(4, 13) },
    { ...base, task_id: 'task:old', status: '执行失败', execution_id: 'exec-old', created_at: at(4, 8), updated_at: at(4, 9), automatic_attempts: 3, retry_exhausted: true }
  ]
  const lookups = []
  const findRecord = async args => {
    lookups.push(args)
    return args.executionId === 'exec-new' ? { execution_id: 'exec-new', status: 'success' } : null
  }
  const item = { kind: 'smart_event', reviewId: 'review_EVT-1', subjectId: 'EVT-1', review: { execution_id: 'exec-new', task_id: 'sched-ai' } }

  const rounds = await buildRounds({ item, cards, findRecord })
  assert.deepEqual(rounds.map(round => [round.key, round.index, round.status, round.isSource]), [
    ['task:old', 1, '执行失败', false],
    ['task:new', 2, '已完成', true],
    ['task:queued', 3, '待执行', false]
  ])
  assert.equal(rounds[0].retryExhausted, true)
  assert.equal(rounds[0].record, null)
  assert.equal(rounds[1].record.status, 'success')
  assert.equal(rounds[1].summary, '判定为仪器故障')
  assert.equal(rounds[2].nextRetryAt, at(4, 13))
  // 还没跑的轮次没有执行记录可认领
  assert.deepEqual(lookups.map(lookup => [lookup.taskId, lookup.executionId]), [['sched-ai', 'exec-old'], ['sched-ai', 'exec-new']])
})

test('工单审核只有一次来源执行；查不到与查询失败分开标记', async () => {
  const item = {
    kind: 'fault_work_order', reviewId: 'review_FA1', subjectId: 'FA1',
    review: { execution_id: 'exec-1', task_id: 'sched-wo', task_name: '故障工单审核', updated_at: at(5, 9) }
  }
  const [found] = await buildRounds({ item, findRecord: async () => ({ execution_id: 'exec-1' }) })
  assert.equal(found.isSource, true)
  assert.equal(found.record.execution_id, 'exec-1')

  const [missing] = await buildRounds({ item, findRecord: async () => null })
  assert.equal(missing.record, null)
  assert.equal(missing.lookupFailed, false)

  const [failed] = await buildRounds({ item, findRecord: async () => { throw new Error('Task not found') } })
  assert.equal(failed.record, null)
  assert.equal(failed.lookupFailed, true)
})

test('两个场景包都注册了任务执行详情页签，关联任务卡片经主工作面在右区打开它', () => {
  for (const name of ['jiangsuFaultWorkOrderReviewWorkbench.js', 'jiangsuSmartEventWorkbench.js']) {
    assert.match(read(name), /tabs: \[\{ id: 'tasks', label: '任务执行详情', component: JiangsuWorkbenchTaskTab \}\]/, name)
  }
  const surface = read('JiangsuWorkbenchSmartEventSurface.vue')
  assert.match(surface, /@open-task="openTaskTab"/)
  assert.match(surface, /wb\.openTab\('tasks', task\)/)
  // 工作台里"关联任务"重新列出：点击后的去向是右区页签，不再是没有去处
  assert.doesNotMatch(read('JiangsuSmartEventCenterPanel.vue'), /section\.key !== 'tasks'/)
  const tab = read('JiangsuWorkbenchTaskTab.vue')
  // 报告在新标签页里打开，下载与图片带上预览票据
  assert.match(tab, /target="_blank" rel="noopener"/)
  assert.match(tab, /preview_ticket=/)
})
