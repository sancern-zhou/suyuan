import test from 'node:test'
import assert from 'node:assert/strict'

import {
  followsStructuredQuestion,
  getStructuredQuestionForFinal
} from './messageProcessGrouping.js'

test('identifies a question handoff from its paired tool result across the follow-up', () => {
  const messages = [
    { id: 'u1', type: 'user', content: '测试工具' },
    { id: 'call', type: 'tool_use', data: { tool_use_id: 't1', tool_name: 'ask_user_question' } },
    {
      id: 'result', type: 'tool_result',
      data: {
        tool_use_id: 't1', tool_name: 'ask_user_question',
        result: { metadata: { interaction_required: {
          kind: 'structured_question', questions: [{ question: '选择格式？' }]
        } } }
      }
    },
    { id: 'waiting', type: 'final', content: '已暂停，等待用户回答后继续。' },
    { id: 'reply', type: 'final', content: '已收到选择。' },
    { id: 'later', type: 'final', content: '其他回复。' }
  ]
  assert.equal(getStructuredQuestionForFinal(messages[3], messages).questions[0].question, '选择格式？')
  assert.equal(followsStructuredQuestion(messages[4], messages), true)
  assert.equal(followsStructuredQuestion(messages[5], messages), false)
})
