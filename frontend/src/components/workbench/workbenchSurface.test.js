import test from 'node:test'
import assert from 'node:assert/strict'
import { surfaceFor, surfaceContext, deliverSurfaceResult } from './workbenchSurface.js'

test('view context and tool results stay on their mounted work item', () => {
  const frame = {}
  const calls = []
  const binding = { tool: 'focus', subject: 'A', snapshot: () => ({ revision: 3 }), apply: c => calls.push(c) }
  surfaceFor(frame).value = binding
  assert.equal(surfaceFor({}).value, null)
  assert.equal(surfaceContext({ subject_id: 'B' }, binding).view, undefined)
  assert.equal(surfaceContext({ subject_id: 'A' }, binding).view.revision, 3)
  function send(tool_name, subject, type = 'workbench_view') {
    deliverSurfaceResult(surfaceFor(frame).value, { type: 'tool_result', data: {
      tool_name, result: { success: true, data: { ui_command: { type, subject } } }
    } })
  }
  send('other', 'A')
  send('focus', 'B')
  send('focus', 'A', 'write')
  send('focus', 'A')
  assert.deepEqual(calls, [{ type: 'workbench_view', subject: 'A' }])
})
