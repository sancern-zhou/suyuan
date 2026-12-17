import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

const sourcePath = fileURLToPath(new URL('./AssistantFloatingPanel.vue', import.meta.url))
const source = readFileSync(sourcePath, 'utf8')


test('floating assistant exposes the shared assistant entry switch', () => {
  assert.match(source, /<AssistantEntrySwitch\s*\/>/)
  assert.match(source, /import AssistantEntrySwitch from '@\/components\/AssistantEntrySwitch\.vue'/)
  assert.match(source, /handleSend\(\{ \.\.\.payload, agentMode: 'assistant'/)
})
