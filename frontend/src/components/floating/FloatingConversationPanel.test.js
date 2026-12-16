import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'

const read = relative => fs.readFileSync(path.join(import.meta.dirname, relative), 'utf8')

// 助手浮窗与工作台对话浮窗共用同一个组件、同一份样式：呈现只在公共组件里写一次，
// 两个持有方都是薄封装，不得再各带一套消息列表、输入框或样式。
test('the assistant and workbench floating conversations share one panel', () => {
  const shared = read('FloatingConversationPanel.vue')
  assert.match(shared, /<ReActMessageList[\s\S]*?:agent-mode="agentMode"[\s\S]*?:session-id="state\.sessionId/)
  assert.match(shared, /<InputBox[\s\S]*?v-model="state\.currentMessage"[\s\S]*?:agent-mode="agentMode"[\s\S]*?@send="send"/)
  assert.match(shared, /<AgentInteractionDialog[\s\S]*?targetState: props\.state/)
  assert.match(shared, /restoredConversationPolicy\(props\.state\?\.conversationAccess \|\| \{\}\)/)
  // 发送失败要说出来：输入框、快捷提问与持有方转来的提交都走同一个入口
  assert.match(shared, /defineExpose\(\{ send \}\)/)
  assert.match(shared, /catch \(failure\) \{ error\.value = failure\?\.message \|\| '发送失败，请稍后重试' \}/)

  const hosts = [
    ['助手浮窗', '../assistantFloating/AssistantFloatingPanel.vue'],
    ['工作台对话浮窗', '../workbench/WorkbenchConversationPanel.vue']
  ]
  for (const [name, file] of hosts) {
    const source = read(file)
    assert.match(source, /<FloatingConversationPanel/, `${name} 没有使用公共浮窗对话组件`)
    assert.doesNotMatch(source, /<InputBox|<ReActMessageList|<AgentInteractionDialog|<style/, `${name} 仍自带一套浮窗呈现`)
  }
  // 各自只决定跟哪个会话对话、发送时带什么上下文
  assert.match(read(hosts[0][1]), /agent-mode="assistant"/)
  assert.match(read(hosts[0][1]), /handleSend\(\{ \.\.\.payload, agentMode: 'assistant', pageContext: buildAssistantPageContext\(route\) \}\)/)
  assert.match(read(hosts[1][1]), /handleSend\(\{ \.\.\.payload, agentMode: props\.agentMode, workItem: props\.workItem \}\)/)
})
