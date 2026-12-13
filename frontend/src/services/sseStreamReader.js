// SSE 响应体的逐帧读取与事件分发（共享层；纯函数，可被 node --test 直测）。
//
// 脱离型 run 的事件镜像流里，每个业务事件都带 `id:`（Redis Stream 条目 id）。
// 记下最后收到的事件 id，流意外中断后就能作为 GET /agent/stream 的 last_id
// 从断点续接——只补发漏掉的尾部，而不是从头回放造成重复。

/**
 * @param {Response} response 已通过 acceptStreamResponse 校验的流式响应
 * @param {object} handlers
 * @param {(event: object) => void} [handlers.onEvent] 收到一条 data 事件
 * @param {(data: string) => string} [handlers.sanitize] JSON 解析前的文本清理
 * @param {() => void} [handlers.onRead] 每次 read 返回后调用（账号代际校验等）
 * @param {(data: string, error: Error) => void} [handlers.onParseError] data 解析失败
 * @returns {Promise<{ lastEventId: string | null }>} 流正常结束时的最后事件 id
 */
export async function readSseStream(response, { onEvent, sanitize, onRead, onParseError } = {}) {
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let lastEventId = null
  let pendingEventId = null

  while (true) {
    const { done, value } = await reader.read()
    if (typeof onRead === 'function') onRead()

    if (done) {
      break
    }

    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n')
    buffer = lines.pop() // 保存不完整的行

    for (const line of lines) {
      if (line.startsWith('id:')) {
        pendingEventId = line.slice(3).trim() || null
        continue
      }
      if (!line.startsWith('data: ')) continue
      const data = line.slice(6).trim()
      // 该帧的数据行已完整到达，才把断点推进到它的事件 id：只收到 id 行就
      // 断流时，不会跳过这个尚未分发的事件。
      if (pendingEventId) lastEventId = pendingEventId
      pendingEventId = null
      if (!data) continue
      try {
        const event = JSON.parse(typeof sanitize === 'function' ? sanitize(data) : data)
        if (typeof onEvent === 'function') onEvent(event)
      } catch (error) {
        if (typeof onParseError === 'function') onParseError(data, error)
      }
    }
  }

  return { lastEventId }
}
