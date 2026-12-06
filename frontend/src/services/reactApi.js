import { accountGeneration, assertAccountGeneration } from '../auth/accountSession.js'
import { authFetch } from '@/auth/http.js'
import { buildAnalyzeRequestBody } from './reactRequestBody.js'
import { assistantEntryStore } from '../stores/assistantEntryStore.js'
import { acceptStreamResponse } from './streamAcceptance.js'
export { buildAnalyzeRequestBody } from './reactRequestBody.js'
// ReAct Agent API客户端
// 处理与ReAct Agent的SSE流式通信

const API_BASE_URL = (import.meta.env?.VITE_API_BASE_URL || '/api').replace(/\/$/, '')

class ReactAgentAPI {
  constructor() {
    this.controller = null
    this.controllers = new Map()
  }

  // 清理JSON数据中的无效值
  sanitizeJSONString(jsonStr) {
    // 将NaN, Infinity, -Infinity替换为null，确保JSON可解析
    return jsonStr
      .replace(/\bNaN\b/g, 'null')
      .replace(/\bInfinity\b/g, 'null')
      .replace(/\b-Infinity\b/g, 'null')
  }

  // 流式分析（新架构）
  async analyze(query, options = {}) {
    const {
      sessionId = null,
      enhanceWithHistory = true,
      maxIterations = null,
      assistantMode = null,  // 助手模式
      agentMode = 'expert',  // ✅ 双模式架构：assistant | expert
      knowledgeBaseIds = null,  // ✅ 知识库ID列表
      modelTier = 'flash',
      skillIds = [],
      contextRefs = [],
      activeContexts = null,
      boardContext = null,
      mapContext = null,
      userIdentifier = null,  // ✅ 用户标识（跨会话持久化）
      isInterruption = false,
      previousPausedRunId = null,
      publishInteractionId = null,
      pageContext = null,
      // 场景工作台对话浮窗随消息带上的当前工作项事实。
      workItem = null,
      // Web 助手入口预设：未显式传入时用用户当前选择的入口。
      entryId = assistantEntryStore.currentEntry,
      requestKey = sessionId,
      onAccepted,
      onRejected,
      onEvent
    } = options

    const url = `${API_BASE_URL}/agent/analyze`
    const body = buildAnalyzeRequestBody(query, {
      sessionId,
      enhanceWithHistory,
      maxIterations,
      assistantMode,
      agentMode,
      knowledgeBaseIds,
      modelTier,
      skillIds,
      contextRefs,
      activeContexts,
      boardContext,
      mapContext,
      userIdentifier,
      isInterruption,
      previousPausedRunId,
      publishInteractionId,
      pageContext,
      workItem,
      entryId
    })

    return this._streamRequest(
      url,
      body,
      onEvent,
      requestKey || sessionId || `request_${Date.now()}`,
      onAccepted,
      onRejected
    )
  }

  // ✅ 新增：内部方法 - 统一的SSE流处理
  async _streamRequest(url, body, onEvent, requestKey = 'default', onAccepted, onRejected) {
    if (this.controllers.has(requestKey)) {
      this.controllers.get(requestKey).abort()
      this.controllers.delete(requestKey)
    }

    const controller = new AbortController()
    this.controllers.set(requestKey, controller)
    this.controller = controller

    let accepted = false
    try {
      const response = await authFetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(body),
        signal: controller.signal
      })

      acceptStreamResponse(response, onAccepted)
      accepted = true

      await this._readSseStream(response, onEvent)
    } catch (error) {
      if (error.name === 'AbortError') {
        console.log('Request was aborted')
      } else {
        console.error('Analysis failed:', error)
        if (!accepted && typeof onRejected === 'function') onRejected(error)
        throw error
      }
    } finally {
      if (this.controllers.get(requestKey) === controller) {
        this.controllers.delete(requestKey)
      }
      if (this.controller === controller) {
        this.controller = null
      }
    }
  }

  // 接回仍在运行的 detached run 事件流（GET /agent/stream）
  // 用于页面刷新/历史会话恢复时，重新跟随运行中任务的实时进度
  async followRunStream(sessionId, options = {}) {
    const { requestKey = sessionId, streamId, onEvent, onAccepted } = options
    const params = new URLSearchParams({ session_id: sessionId })
    if (streamId) params.set('stream_id', streamId)
    if (this.controllers.has(requestKey)) {
      this.controllers.get(requestKey).abort()
      this.controllers.delete(requestKey)
    }

    const controller = new AbortController()
    this.controllers.set(requestKey, controller)
    this.controller = controller

    try {
      const response = await authFetch(
        `${API_BASE_URL}/agent/stream?${params}`,
        {
          method: 'GET',
          headers: { Accept: 'text/event-stream' },
          signal: controller.signal
        }
      )

      acceptStreamResponse(response, onAccepted)

      await this._readSseStream(response, onEvent)
    } catch (error) {
      if (error.name === 'AbortError') {
        console.log('[followRunStream] 已停止跟随运行中任务:', sessionId)
        return
      }
      console.error('[followRunStream] 跟随运行中任务失败:', error)
      throw error
    } finally {
      if (this.controllers.get(requestKey) === controller) {
        this.controllers.delete(requestKey)
      }
      if (this.controller === controller) {
        this.controller = null
      }
    }
  }

  // 内部方法：读取 SSE 响应体并按事件分发
  async _readSseStream(response, onEvent) {
    const generation = accountGeneration()
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    while (true) {
      const { done, value } = await reader.read()
      assertAccountGeneration(generation)

      if (done) {
        break
      }

      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() // 保存不完整的行

      for (const line of lines) {
        if (line.startsWith('data: ')) {
          const data = line.slice(6).trim()
          if (data) {
            try {
              // 清理JSON字符串中的无效值
              const sanitizedData = this.sanitizeJSONString(data)
              const event = JSON.parse(sanitizedData)
              if (onEvent && typeof onEvent === 'function') {
                onEvent(event)
              }
            } catch (e) {
              console.error('Failed to parse SSE data:', data, e)
            }
          }
        }
      }
    }
  }

  // 简单查询（非流式）；maxIterations 为 null 时不传（后端默认无步数上限）
  async simpleQuery(query, maxIterations = null) {
    const url = `${API_BASE_URL}/agent/query`
    const body = { query }
    if (maxIterations !== null) body.max_iterations = maxIterations

    try {
      const response = await authFetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(body)
      })

      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`)
      }

      return await response.json()
    } catch (error) {
      console.error('Query failed:', error)
      throw error
    }
  }

  // 获取工具列表
  async getTools() {
    const url = `${API_BASE_URL}/agent/tools`

    try {
      const response = await authFetch(url)

      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`)
      }

      return await response.json()
    } catch (error) {
      console.error('Failed to get tools:', error)
      throw error
    }
  }

  async steer(sessionId, message, inputId = null) {
    const url = `${API_BASE_URL}/agent/${encodeURIComponent(sessionId)}/steer`
    const response = await authFetch(url, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ message, input_id: inputId })
    })

    if (!response.ok) {
      throw new Error(`HTTP error! status: ${response.status}`)
    }

    return await response.json()
  }

  // 取消请求
  async cancel(requestKey = null, runId = null, reason = 'user_paused') {
    if (requestKey) {
      const controller = this.controllers.get(requestKey)
      try {
        await authFetch(`${API_BASE_URL}/agent/${encodeURIComponent(requestKey)}/cancel`, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({
            ...(runId ? { run_id: runId } : {}),
            reason,
          })
        })
      } catch (error) {
        console.warn('Failed to cancel backend analysis:', error)
      } finally {
        controller?.abort()
        if (this.controllers.get(requestKey) === controller) {
          this.controllers.delete(requestKey)
        }
        if (this.controller === controller) {
          this.controller = null
        }
      }
      return
    }

    for (const controller of this.controllers.values()) {
      controller.abort()
    }
    this.controllers.clear()
    this.controller = null
  }
}

// 导出单例
export const agentAPI = new ReactAgentAPI()
