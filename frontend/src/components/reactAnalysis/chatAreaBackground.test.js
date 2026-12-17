import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'

const read = relative => readFile(new URL(relative, import.meta.url), 'utf8')

test('chat area and input box share the same white background', async () => {
  const chatArea = await read('./ChatArea.vue')
  const inputBox = await read('../InputBox.vue')
  const chatBlock = chatArea.slice(chatArea.indexOf('.chat-area {'), chatArea.indexOf('.chat-area.drag-over'))

  assert.match(chatBlock, /background:\s*var\(--bg-container\)/)
  assert.doesNotMatch(chatBlock, /background:\s*var\(--bg-hover\)/)
  assert.match(inputBox, /\.input-area\s*\{[\s\S]*?background:\s*var\(--bg-container\)/)
})
