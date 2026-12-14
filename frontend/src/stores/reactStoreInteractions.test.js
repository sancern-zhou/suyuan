import test from 'node:test'
import assert from 'node:assert/strict'

import {
  buildQuestionResumeOptions, sameRunQuestionMatchesEvent, sameRunQuestionMatchesTarget
} from './reactStoreInteractions.js'

const interaction = { interaction_id: 'it-1', mode: 'assistant' }

test('full-page resolution keeps the legacy behavior: no preserveCurrentMode', () => {
  // 全页工作区没有外部目标状态，续跑参数与历史行为完全一致。
  const options = buildQuestionResumeOptions({
    resolution: { resume_query: '继续' },
    interaction,
    interactionState: { mode: 'assistant' },
    currentMode: 'data_query',
    externalTarget: false
  })

  assert.equal(options.agentMode, 'assistant')
  assert.equal(options.preserveCurrentMode, false)
  assert.equal(options.synthetic, true)
  assert.equal(options.queuedAlreadyShown, true)
  assert.equal(options.syntheticMeta.source, 'structured_question_resume')
  assert.equal(options.syntheticMeta.interaction_id, 'it-1')
})

test('floating-window resolution resumes in place without hijacking the global mode', () => {
  // 浮窗回答：不切换全局 currentMode，原地续跑 assistant 会话。
  const options = buildQuestionResumeOptions({
    resolution: { resume_query: '继续' },
    interaction,
    interactionState: { mode: 'assistant' },
    currentMode: 'data_query',
    externalTarget: true
  })

  assert.equal(options.agentMode, 'assistant')
  assert.equal(options.preserveCurrentMode, true)
})

test('agentMode falls back through resolution, interaction, state then global mode', () => {
  const base = { interaction, interactionState: { mode: 'assistant' }, externalTarget: true }
  assert.equal(buildQuestionResumeOptions({ ...base, resolution: { mode: 'expert' } }).agentMode, 'expert')
  assert.equal(buildQuestionResumeOptions({ ...base, resolution: {} }).agentMode, 'assistant')
  // interaction.mode 缺失时取会话状态记录的模式。
  assert.equal(
    buildQuestionResumeOptions({ ...base, resolution: {}, interaction: { interaction_id: 'it-1' } }).agentMode,
    'assistant'
  )
  // 全链缺失时才回落全局当前模式。
  assert.equal(
    buildQuestionResumeOptions({
      ...base,
      resolution: {},
      interaction: { interaction_id: 'it-1' },
      interactionState: {},
      currentMode: 'expert'
    }).agentMode,
    'expert'
  )
})

test('same-run answers require the same work item and review but accept a newer selection', () => {
  const target = {
    workbench_id: 'wb', kind: 'smart_event', subject_id: 'EVT-2', review_id: 'review-2',
    view: { instance: 'view-1', version: 'review-2:1', revision: 3 }
  }
  const question = { work_item: target }
  assert.equal(sameRunQuestionMatchesTarget(question, target), true)
  assert.equal(sameRunQuestionMatchesTarget(question, { ...target, view: { ...target.view, revision: 4 } }), true)
  for (const changed of [null, { ...target, subject_id: 'EVT-3' }, { ...target, review_version: 2 },
    { ...target, view: { ...target.view, version: 'review-2:2' } },
    { ...target, view: { ...target.view, revision: 2 } }]) {
    assert.equal(sameRunQuestionMatchesTarget(question, changed), false)
  }
})

test('late resolution cannot clear a question from a different run or interaction', () => {
  const question = { continuation: 'same_run', run_id: 'run-1', interaction_id: 'int-1' }
  assert.equal(sameRunQuestionMatchesEvent(question, { run_id: 'run-1', interaction_id: 'int-1' }), true)
  assert.equal(sameRunQuestionMatchesEvent(question, { run_id: 'run-2', interaction_id: 'int-1' }), false)
  assert.equal(sameRunQuestionMatchesEvent(question, { run_id: 'run-1', interaction_id: 'int-2' }), false)
})

test('publish approval ID comes only from the server response', () => {
  const options = { interaction: { interaction_id: 'it-1', mode: 'assistant' } }
  assert.equal('publishInteractionId' in buildQuestionResumeOptions(options), false)
  assert.equal(buildQuestionResumeOptions({
    ...options,
    resolution: { publish_interaction_id: 'it-1' }
  }).publishInteractionId, 'it-1')
})
