import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import { createSSRApp, h } from 'vue'
import { compileScript, parse } from 'vue/compiler-sfc'
import { renderToString } from 'vue/server-renderer'

const readComponent = name => readFile(new URL(name, import.meta.url), 'utf8')
const filename = 'TodoStatusArea.vue'
const { descriptor } = parse(await readComponent(filename), { filename })
const { content } = compileScript(descriptor, { id: 'todo-status-test', inlineTemplate: true })
const moduleUrl = `data:text/javascript,${encodeURIComponent(
  content.replace(/from ['"]vue['"]/g, `from '${import.meta.resolve('vue')}'`)
)}`
const { default: TodoStatusArea } = await import(moduleUrl)
const render = todos => renderToString(createSSRApp({ render: () => h(TodoStatusArea, { todos }) }))

test('the plan renders a collapsed disclosure, progress, and three text statuses in server order', async () => {
  const html = await render([
    { content: '接收任务', status: 'completed', priority: 'low' },
    { content: '<核对数据>', status: 'in_progress', priority: 'high' },
    { content: '汇总结果', status: 'pending', priority: 'medium' }
  ])
  assert.match(html, /<details class="todo-status-area"><summary>\s*计划清单\s*<span[^>]*>1\/3<\/span>/)
  assert.match(html, /进行中：&lt;核对数据&gt;/)
  assert.match(html, /<ol>.*接收任务.*已完成.*<li aria-current="step">.*&lt;核对数据&gt;.*进行中.*汇总结果.*待处理.*<\/ol>/s)
  assert.doesNotMatch(html, /<button|<input|<details[^>]+\bopen\b/)
})

test('an empty snapshot renders no plan and a completed snapshot stays visible', async () => {
  assert.match(await render([]), /^<!--[\w-]*-->$/)
  const html = await render([{ content: '汇总结果', status: 'completed', priority: 'medium' }])
  assert.match(html, />1\/1</)
  assert.match(html, /已完成/)
  assert.doesNotMatch(html, /aria-current|进行中：/)
})

test('full chat and floating use the shared list with a session-keyed disclosure', async () => {
  const [list, chat, floating] = await Promise.all([
    readComponent('ReActMessageList.vue'),
    readComponent('reactAnalysis/ChatArea.vue'),
    readComponent('assistantFloating/AssistantFloatingPanel.vue')
  ])
  assert.match(list, /<TodoStatusArea :key="sessionId" :todos="todos"\s*\/>/)
  assert.match(chat, /<ReActMessageList[^>]+:todos="todos"[^>]+:session-id="sessionId"/)
  assert.match(floating, /<ReActMessageList[^>]+:todos="state\.todos"[^>]+:session-id="state\.sessionId/)
})
