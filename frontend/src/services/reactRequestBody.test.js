import assert from 'node:assert/strict'
import test from 'node:test'

import { buildAnalyzeRequestBody } from './reactRequestBody.js'

test('builds the breaking structured analyze protocol', () => {
  const body = buildAnalyzeRequestBody('分析数据', {
    sessionId: 'query_session_1',
    agentMode: 'query',
    modelTier: 'pro',
    skillIds: ['trend'],
    activeContexts: [{ type: 'skill', id: 'trend' }],
    contextRefs: [{ type: 'conversation_file', resource_id: 'ref-1', display_name: '数据.xlsx' }]
  })

  assert.equal(body.query, '分析数据')
  assert.deepEqual(body.skill_ids, ['trend'])
  assert.deepEqual(body.active_contexts, [{ type: 'skill', id: 'trend' }])
  assert.equal(body.context_refs[0].resource_id, 'ref-1')
  assert.equal(body.model_tier, 'pro')
  assert.equal('attachments' in body, false)
  assert.equal('modelTier' in body, false)
  assert.equal('debug_mode' in body, false)
  assert.equal('skip_auto_followup' in body, false)
})

test('always includes empty selection arrays', () => {
  const body = buildAnalyzeRequestBody('继续', {})
  assert.deepEqual(body.skill_ids, [])
  assert.deepEqual(body.context_refs, [])
  assert.equal(body.active_contexts, null)
})

test('Web assistant uses assistant runtime while professional requests retain their modes', () => {
  assert.equal(buildAnalyzeRequestBody('继续', { agentMode: 'assistant' }).mode, 'assistant')
  assert.equal(buildAnalyzeRequestBody('继续', { agentMode: 'assistant' }).mode, 'assistant')
  for (const mode of ['query', 'expert', 'report', 'ppt', 'board', 'knowledge']) {
    assert.equal(buildAnalyzeRequestBody('继续', { agentMode: mode }).mode, mode)
  }
})

test('only assistant requests carry a sanitized page context', () => {
  const pageContext = { route_name: 'knowledge-base', title: '知识库管理' }
  assert.deepEqual(buildAnalyzeRequestBody('当前页面怎么用', { agentMode: 'assistant', pageContext }).page_context, pageContext)
  assert.equal('page_context' in buildAnalyzeRequestBody('查询', { agentMode: 'query', pageContext }), false)
})

test('工作项事实随任何场景声明的模式带上，没有工作项时不占请求体', () => {
  const workItem = { workbench_id: 'demo', kind: 'demo_event', subject_id: 'EV-001', stage: 'review' }
  for (const mode of ['assistant', 'query', 'expert', 'station_fault_diagnosis']) {
    assert.deepEqual(buildAnalyzeRequestBody('这个事件为什么判成仪器故障', { agentMode: mode, workItem }).work_item, workItem)
  }
  assert.equal('work_item' in buildAnalyzeRequestBody('查询', { agentMode: 'query' }), false)
})

test('carries the previous paused run barrier into the next normal turn', () => {
  const body = buildAnalyzeRequestBody('继续刚才的数据分析', {
    sessionId: 'assistant_session_1',
    previousPausedRunId: 'run_paused_1',
    isInterruption: false
  })

  assert.equal(body.previous_paused_run_id, 'run_paused_1')
  assert.equal(body.is_interruption, false)
})

test('only the approved assistant resume sends a publish interaction ID', () => {
  const publishInteractionId = 'interaction_0123456789abcdef0123456789abcdef'
  const options = { agentMode: 'assistant', publishInteractionId }
  assert.equal(buildAnalyzeRequestBody('继续', options).publish_interaction_id, publishInteractionId)
  assert.equal('publish_interaction_id' in buildAnalyzeRequestBody('继续', { agentMode: 'assistant' }), false)
  assert.equal('publish_interaction_id' in buildAnalyzeRequestBody('继续', { ...options, agentMode: 'report' }), false)
})

test('only focused assistant entries add an entry id to the request', () => {
  const focused = buildAnalyzeRequestBody('查询广州 PM2.5', { agentMode: 'assistant', entryId: 'monitoring' })
  assert.equal(focused.entry_id, 'monitoring')
  assert.equal('entry_id' in buildAnalyzeRequestBody('继续', { agentMode: 'assistant', entryId: 'general' }), false)
  assert.equal('entry_id' in buildAnalyzeRequestBody('继续', { agentMode: 'assistant' }), false)
  assert.equal('entry_id' in buildAnalyzeRequestBody('查询', { agentMode: 'query', entryId: 'monitoring' }), false)
})
