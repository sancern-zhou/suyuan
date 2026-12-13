import assert from 'node:assert/strict'
import test from 'node:test'

import { readSseStream } from './sseStreamReader.js'

const frame = (id, payload) => `id: ${id}\ndata: ${payload}\n\n`

function streamResponse(chunks) {
  let index = 0
  const reader = {
    read: async () => (index < chunks.length ? { done: false, value: chunks[index++] } : { done: true, value: undefined })
  }
  return { body: { getReader: () => reader } }
}

test('parses data events and tracks the last event id', async () => {
  const events = []
  const { lastEventId } = await readSseStream(streamResponse([
    new TextEncoder().encode(frame('1-1', '{"type":"stream_open","data":{}}')),
    new TextEncoder().encode(': keepalive\n\n'),
    new TextEncoder().encode(frame('1-2', '{"type":"thought","data":{"text":"hi"}}'))
  ]), { onEvent: event => events.push(event) })

  assert.equal(events.map(event => event.type).join(','), 'stream_open,thought')
  assert.equal(lastEventId, '1-2')
})

test('keeps the breakpoint when only an id line arrived before the stream ended', async () => {
  // id 行已到、data 行还挂在缓冲区里就断流：该事件没有分发，断点不能越过它，
  // 否则断点续接会跳过这个事件。
  const { lastEventId } = await readSseStream(streamResponse([
    new TextEncoder().encode(frame('2-1', '{"type":"thought"}')),
    new TextEncoder().encode('id: 2-2\n')
  ]), { onEvent: () => {} })

  assert.equal(lastEventId, '2-1')
})

test('advances the breakpoint once the data line of the same frame arrives', async () => {
  const events = []
  const { lastEventId } = await readSseStream(streamResponse([
    new TextEncoder().encode('id: 3-1\ndata: {"type":"tool_use"}\n\n')
  ]), { onEvent: event => events.push(event) })

  assert.equal(events.length, 1)
  assert.equal(lastEventId, '3-1')
})

test('carries an incomplete trailing line back into the buffer', async () => {
  const events = []
  const encoder = new TextEncoder()
  const { lastEventId } = await readSseStream(streamResponse([
    encoder.encode('id: 4-1\ndata: {"type":"thou'),
    encoder.encode('ght"}\n\n')
  ]), { onEvent: event => events.push(event) })

  assert.equal(events[0].type, 'thought')
  assert.equal(lastEventId, '4-1')
})

test('reports parse errors and applies the sanitizer', async () => {
  const parseErrors = []
  const sanitized = []
  const events = []
  const encoder = new TextEncoder()
  await readSseStream(streamResponse([
    encoder.encode(frame('5-1', '{"type":"x","n":NaN}')),
    encoder.encode(frame('5-2', 'not-json'))
  ]), {
    onEvent: event => events.push(event),
    sanitize: data => {
      sanitized.push(data)
      return data.replace(/\bNaN\b/g, 'null')
    },
    onParseError: (data, error) => parseErrors.push({ data, error })
  })

  assert.equal(events[0].n, null)
  assert.equal(parseErrors.length, 1)
  assert.equal(parseErrors[0].data, 'not-json')
  assert.ok(parseErrors[0].error instanceof Error)
  assert.equal(sanitized.length, 2)
})

test('calls onRead after every read and returns null id for id-less streams', async () => {
  let reads = 0
  const { lastEventId } = await readSseStream(streamResponse([
    new TextEncoder().encode('data: {"type":"complete"}\n\n')
  ]), { onEvent: () => {}, onRead: () => { reads += 1 } })

  // 数据读取 + 报告 done 的收尾读取：与旧实现"每次 read 后都做账号代际校验"一致。
  assert.equal(reads, 2)
  assert.equal(lastEventId, null)
})
