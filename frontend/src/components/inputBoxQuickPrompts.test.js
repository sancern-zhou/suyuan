import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const read = relative => readFile(new URL(relative, import.meta.url), 'utf8')

test('input box shows full recommended questions at its top-left and sends directly on click', async () => {
  const source = await read('./InputBox.vue')

  // 推荐区展示完整问题文本（而非短标题），点击直接发送，不再回填输入框等二次点击。
  assert.match(source, /class="input-quick-prompts" aria-label="常用问题"/)
  assert.match(source, /input-quick-prompts-title">为你推荐</)
  assert.match(source, /@click="sendQuickPrompt\(prompt\.prompt\)"[^>]*>\{\{ prompt\.prompt \}\}<\/button>/)
  assert.doesNotMatch(source, /fillQuickPrompt/)
  assert.match(source, /const sendQuickPrompt = prompt => \{[\s\S]*?emit\('send', \{[\s\S]*?query: prompt/)
  // 直接发送不改动用户正在编辑的草稿
  assert.match(source, /const sendQuickPrompt[\s\S]*?skill: null,[\s\S]*?files: \[\]/)
})

test('quick prompt management page describes direct-send input recommendations', async () => {
  const source = await read('../views/QuickPromptsManagementView.vue')

  assert.match(source, /输入框左上方“为你推荐”/)
  assert.match(source, /完整推荐问题（\{\{ form\.prompt\.length \}\}\/\{\{ MAX_PROMPT \}\}，显示在输入框左上方，点击后直接发送）/)
  assert.match(source, /管理名称（\{\{ form\.label\.length \}\}\/\{\{ MAX_LABEL \}\}，仅用于后台列表识别）/)
  assert.match(source, /<span class="input-row-label" :title="item\.prompt">\{\{ item\.prompt \}\}<\/span>/)
  assert.match(source, /管理名称：\{\{ item\.label \}\}/)
  assert.match(source, /form\.value\.surface === 'input' && form\.value\.prompt\.trim\(\)\.length === 0/)
  assert.doesNotMatch(source, /填入输入框的内容/)
  assert.doesNotMatch(source, /点击按钮后填入对话输入框的文字/)
})
