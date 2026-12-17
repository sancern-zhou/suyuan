import assert from 'node:assert/strict'
import { access, readFile } from 'node:fs/promises'
import test from 'node:test'

const read = relative => readFile(new URL(relative, import.meta.url), 'utf8')
const exists = relative => access(new URL(relative, import.meta.url)).then(() => true, () => false)

test('input box shows full recommended questions at its top-left and sends directly on click', async () => {
  const source = await read('./InputBox.vue')

  // 推荐区展示完整问题文本（而非短标题），点击直接发送，不再回填输入框等二次点击。
  assert.match(source, /class="input-quick-prompts" aria-label="常用问题"/)
  assert.match(source, /v-if="showQuickPrompts"/)
  assert.match(source, /input-quick-prompts-title">为你推荐</)
  assert.match(source, /@click="sendQuickPrompt\(prompt\.prompt\)"[^>]*>\{\{ prompt\.prompt \}\}<\/button>/)
  assert.doesNotMatch(source, /fillQuickPrompt/)
  assert.match(source, /const sendQuickPrompt = prompt => \{[\s\S]*?emit\('send', \{[\s\S]*?query: prompt/)
  // 直接发送不改动用户正在编辑的草稿
  assert.match(source, /const sendQuickPrompt[\s\S]*?skill: null,[\s\S]*?files: \[\]/)
})

test('recommended questions hide after the user sends and return on a new conversation', async () => {
  const inputBox = await read('./InputBox.vue')
  const chatArea = await read('./reactAnalysis/ChatArea.vue')

  assert.match(inputBox, /hideQuickPrompts:\s*\{\s*type: Boolean/)
  assert.match(inputBox, /const showQuickPrompts = computed\(\(\) => \(/)
  assert.match(inputBox, /!props\.hideQuickPrompts && !quickPromptsDismissed\.value/)
  assert.match(inputBox, /const sendQuickPrompt[\s\S]*?quickPromptsDismissed\.value = true/)
  assert.match(inputBox, /const restoreRejectedDraft[\s\S]*?quickPromptsDismissed\.value = false/)
  assert.match(inputBox, /quickPromptsDismissed\.value = true\s+localValue\.value = ''/)
  assert.match(inputBox, /watch\(\s*\(\) => \[props\.hideQuickPrompts, props\.sessionId\]/)
  assert.match(chatArea, /:hide-quick-prompts="messages\.length > 0 \|\| todos\.length > 0"/)
  // 项目分支把浮窗抽成公共 FloatingConversationPanel，共享 main 仍是 AssistantFloatingPanel。
  const floating = (await exists('./floating/FloatingConversationPanel.vue'))
    ? await read('./floating/FloatingConversationPanel.vue')
    : await read('./assistantFloating/AssistantFloatingPanel.vue')
  assert.match(floating, /!hasConversation/)
  assert.match(floating, /:hide-quick-prompts="hasConversation"/)
})

test('quick prompt management page describes direct-send input recommendations', async () => {
  const source = await read('../views/QuickPromptsManagementView.vue')

  assert.match(source, /输入框左上方“为你推荐”/)
  assert.match(source, /完整推荐问题（\{\{ form\.prompt\.length \}\}\/\{\{ MAX_PROMPT \}\}，显示在输入框左上方，点击后直接发送）/)
  assert.match(source, /<label v-if="form\.surface !== 'input'" class="field">/)
  assert.match(source, /const deriveInputLabel = \(prompt, mode, currentId = null\)/)
  assert.match(source, /form\.value\.surface === 'input'\s+\? deriveInputLabel\(promptText, form\.value\.mode, editing\.value\?\.id \?\? null\)/)
  assert.match(source, /<span class="input-row-label" :title="item\.prompt">\{\{ item\.prompt \}\}<\/span>/)
  assert.match(source, /return Boolean\(form\.value\.mode && form\.value\.prompt\.trim\(\)\)/)
  assert.doesNotMatch(source, /管理名称/)
  assert.doesNotMatch(source, /填入输入框的内容/)
  assert.doesNotMatch(source, /点击按钮后填入对话输入框的文字/)
})
