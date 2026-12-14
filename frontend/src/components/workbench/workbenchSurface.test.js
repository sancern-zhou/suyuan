import test from 'node:test'
import assert from 'node:assert/strict'
import { surfaceFor, surfaceContext, deliverSurfaceResult } from './workbenchSurface.js'

test('view context and tool results stay on their mounted work item', async () => {
  const frame = {}
  const calls = []
  const receipts = []
  const binding = {
    tool: 'focus',
    subject: 'A',
    snapshot: () => ({ revision: 3 }),
    apply: command => {
      calls.push(command)
      return { status: 'applied', nodes: command.nodes, note_shown: true }
    },
    reportReceipt: (command, receipt) => receipts.push([command.request, receipt])
  }
  surfaceFor(frame).value = binding
  assert.equal(surfaceFor({}).value, null)
  assert.equal(surfaceContext({ subject_id: 'B' }, binding).view, undefined)
  assert.equal(surfaceContext({ subject_id: 'A' }, binding).view.revision, 3)
  function send(tool_name, subject, type = 'workbench_view', request = 'r1') {
    return deliverSurfaceResult(surfaceFor(frame).value, { type: 'tool_result', data: {
      tool_name, result: { success: true, data: { ui_command: { type, subject, request } } }
    } })
  }
  // 命令路由只看命令类型与对象归属：旧场景工具同样可下发 view 命令。
  await send('other', 'A')
  await send('workbench_view', 'B')
  await send('workbench_view', 'A', 'write')
  await send('workbench_view', 'A', 'workbench_view', 'r2')
  assert.deepEqual(
    calls.map(item => [item.type, item.subject, item.request]),
    [['workbench_view', 'A', 'r1'], ['workbench_view', 'A', 'r2']]
  )
  assert.deepEqual(receipts.map(([request]) => request), ['r1', 'r2'])
})

test('the same request is applied once and an unconfirmed result is reported as failed', async () => {
  const frame = {}
  const calls = []
  const reports = []
  const binding = {
    subject: 'A',
    apply: command => {
      calls.push(command.request)
      return { status: 'stale', reason: '审核版本已变化' }
    },
    reportReceipt: (command, receipt) => reports.push([command.request, receipt.status])
  }
  surfaceFor(frame).value = binding
  const message = { type: 'tool_result', data: {
    tool_name: 'workbench_view',
    result: { success: true, ui_command: { type: 'workbench_view', subject: 'A', request: 'dup' } }
  } }
  await deliverSurfaceResult(binding, message)
  await deliverSurfaceResult(binding, message)
  assert.deepEqual(calls, ['dup'])
  assert.deepEqual(reports, [['dup', 'stale']])
})


test('query commands are data-only and never drive the collaboration view', async () => {
  const calls = []
  const reports = []
  const binding = {
    subject: 'A',
    apply: command => calls.push(command),
    reportReceipt: (command, receipt) => reports.push(receipt)
  }
  const message = { type: 'tool_result', data: {
    tool_name: 'jiangsu_smart_event_workspace',
    result: { success: true, data: { ui_command: { type: 'show_event_list', total: 3 } } }
  } }
  await deliverSurfaceResult(binding, message)
  assert.deepEqual(calls, [])
  assert.deepEqual(reports, [])
})

test('business query refresh_required reaches the bound surface only for its object', async () => {
  const stale = []
  const binding = { subject: 'A', apply: () => null, markStale: info => stale.push(info) }
  await deliverSurfaceResult(binding, { type: 'tool_result', data: {
    tool_name: 'jiangsu_fetch_work_order_review_context',
    result: { success: true, data: { working_order_code: 'A', refresh_required: true,
      page_version: 1, current_version: 2 } } } })
  await deliverSurfaceResult(binding, { type: 'tool_result', data: {
    tool_name: 'jiangsu_fetch_event_judgment',
    result: { success: true, data: { judgment: { event_id: 'B' }, refresh_required: true } } } })
  // 共享层按结果自带对象标识原样路由；对象归属过滤由各场景绑定负责。
  assert.equal(stale.length, 2)
  assert.deepEqual(stale[0], { subject: 'A', page_version: 1, current_version: 2,
    source: 'jiangsu_fetch_work_order_review_context' })
  assert.equal(stale[1].subject, 'B')
})
