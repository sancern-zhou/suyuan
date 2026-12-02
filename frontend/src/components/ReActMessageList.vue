<template>
  <div class="message-viewport">
    <div class="react-message-list" ref="messagesContainer" @scroll.passive="handleUserScroll">
      <div class="message-list-content" ref="messagesContent" @click.capture="handleContentClick">
    <!-- 欢迎消息 -->
    <div v-if="messages.length === 0 && !hideWelcome" class="welcome-message">
      <h2>{{ welcomeContent.title }}</h2>
      <p>{{ welcomeContent.description }}</p>
      <ul class="welcome-capabilities">
        <li
          v-for="(feature, index) in welcomeContent.features"
          :key="index"
          class="welcome-capability"
        >
          {{ feature }}
        </li>
      </ul>
      <p class="hint">{{ welcomeContent.example }}</p>
    </div>

    <!-- 加载更多按钮 -->
    <div v-if="hasMoreMessages" class="load-more-container">
      <button
        v-if="!loadingMore"
        @click="loadMoreMessages"
        class="load-more-btn"
      >
        加载更早的消息 ({{ totalMessageCount - messages.length }} 条)
      </button>
      <div v-else class="loading-indicator">
        <span class="spinner"></span> 加载中...
      </div>
    </div>

    <!-- 对话消息：过程事件留在运行状态中，不作为独立轨迹插入对话。 -->
    <div v-for="(message, index) in displayedMessages" :key="message.id" class="message-wrapper"
      :class="{
        'has-sources': getMessageType(message) === 'final' && (message.data?.sources?.length > 0 || message.sources?.length > 0),
        'clickable': getMessageType(message) === 'final' && (message.data?.sources?.length > 0 || message.sources?.length > 0),
        'selected': selectedMessageId === message.id
      }"
      @click="handleMessageClick(message, index)"
    >
      <!-- 用户消息 -->
      <div
        v-if="getMessageType(message) === 'user'"
        class="message user-message"
        :class="{
          'steering-pending': isPendingSteeringMessage(message)
        }"
      >
        <!-- 附件显示 -->
        <div v-if="message.attachments && message.attachments.length > 0" class="message-attachments">
          <div v-for="(attachment, idx) in message.attachments" :key="idx" class="message-attachment">
            <!-- 图片附件 -->
            <AuthenticatedImage
              v-if="attachment.type === 'image'"
              :source="attachment.url"
              :alt="attachment.name"
              :title="attachment.name"
              class="attachment-image"
              @click.stop="previewAttachment(attachment)"
            />
            <!-- 文档附件 -->
            <div
              v-else
              class="attachment-file clickable-attachment"
              :title="attachment.name"
              role="button"
              tabindex="0"
              @click.stop="previewAttachment(attachment)"
              @keydown.enter.stop="previewAttachment(attachment)"
              @keydown.space.prevent.stop="previewAttachment(attachment)"
            >
              <svg viewBox="0 0 24 24" class="attachment-file-icon">
                <path d="M6 3.5h8l4 4v13H6v-17Z" />
                <path d="M14 3.5v4h4" />
                <path d="M9 12h6" />
                <path d="M9 15.5h5" />
              </svg>
              <span class="attachment-file-name">{{ attachment.name }}</span>
            </div>
          </div>
        </div>

        <div class="message-content user-message-content" v-if="getMessageContent(message)">
          <div
            v-if="isPendingSteeringMessage(message)"
            class="user-message-status"
            role="status"
            aria-label="等待 Agent 接收"
          >
            <span class="pending-steering-icon" aria-hidden="true">
              <span></span>
              <span></span>
              <span></span>
            </span>
          </div>
          <div
            class="user-message-text"
            :class="{ collapsed: isUserMessageCollapsed(message) }"
          >
            {{ getUserMessageDisplayText(message) }}
          </div>
          <button
            v-if="isUserMessageLong(getMessageContent(message))"
            class="user-message-expand"
            type="button"
            @click.stop="toggleUserMessageExpanded(message.id)"
          >
            {{ isUserMessageCollapsed(message) ? '展开' : '收起' }}
          </button>
        </div>

        <div class="user-message-tools">
          <button
            class="user-message-tool-button"
            :class="{ copied: copiedUserMessageId === message.id }"
            type="button"
            :title="copiedUserMessageId === message.id ? '已复制' : '复制'"
            @click.stop="copyUserMessage(message)"
          >
            <svg v-if="copiedUserMessageId === message.id" viewBox="0 0 24 24" aria-hidden="true">
              <path d="m5 12 4 4 10-10" />
            </svg>
            <svg v-else viewBox="0 0 24 24" aria-hidden="true">
              <rect x="9" y="9" width="11" height="11" rx="2" />
              <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
            </svg>
          </button>
        </div>

        <!-- Reflexion状态提示 -->
        <div v-if="showReflexion && reflexionCount > 0" class="reflexion-badge">
          <span class="badge-icon">🧠</span>
          <span class="badge-text">智能恢复中 ({{ reflexionCount }})</span>
        </div>
      </div>

      <!-- Agent消息（最终答案） -->
      <!-- 移除 v-once 以支持流式更新 -->
      <div
        v-else-if="getMessageType(message) === 'final'"
        class="message agent-message final"
        :class="{
          'question-handoff-message': getStructuredQuestionForFinal(message, messages),
          'question-followup-message': followsStructuredQuestion(message, messages)
        }"
      >
        <div v-if="getStructuredQuestionForFinal(message, messages)" class="question-handoff">
          <div class="question-handoff-title">需要你的选择</div>
          <div
            v-for="(question, questionIndex) in getStructuredQuestionForFinal(message, messages).questions"
            :key="questionIndex"
            class="question-handoff-item"
          >
            <span class="question-handoff-index">{{ questionIndex + 1 }}.</span>
            <span>{{ question.question }}</span>
          </div>
        </div>
        <div
          v-if="!message.streaming && (getProcessItemsForFinal(message, messages).length > 0 || getFinalDurationText(message))"
          class="assistant-process-summary"
        >
          <button
            v-if="getThoughtItemsForFinal(message).length"
            type="button"
            class="thought-summary-toggle"
            :aria-expanded="!!isProcessExpanded(message.id)"
            @click.stop="toggleThoughtExpanded(message.id)"
          >
            <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9" /><path d="M12 7.5V12l3 2" /></svg>
            <span>{{ getProcessSummaryText(message, messages) }}</span>
            <span aria-hidden="true">{{ isProcessExpanded(message.id) ? '⌃' : '⌄' }}</span>
          </button>
          <span v-else class="thought-summary-toggle">
            <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9" /><path d="M12 7.5V12l3 2" /></svg>
            <span>{{ getProcessSummaryText(message, messages) }}</span>
          </span>
        </div>
        <div v-if="isProcessExpanded(message.id)" class="assistant-thought-content">
          <div v-for="thought in getThoughtItemsForFinal(message)" :key="thought.id">{{ thought.content }}</div>
        </div>

        <div class="message-content" v-if="!getStructuredQuestionForFinal(message, messages) && useMarkdown">
          <MarkdownRenderer
            :content="contentToString(getMessageContent(message))"
            :streaming="message.streaming === true"
            :chart-resources="inlineCharts"
          />
        </div>
        <div class="message-content" v-else-if="!getStructuredQuestionForFinal(message, messages)">{{ contentToString(getMessageContent(message)) }}</div>
        <ReplyOutcomeCards v-if="!message.streaming" :message="message" :messages="messages" :resources="currentSessionResources()"
          @preview="resourceId => emit('preview-message-attachment', { sessionId: props.sessionId, resourceId })" />

        <!-- 多专家系统：直接显示报告内容，无额外装饰 -->
        <div v-if="message.data?.expert_results?.report && reportContentCacheMap.get(message.data.expert_results.report)" class="expert-report-content">
          <div v-if="reportContentCacheMap.get(message.data.expert_results.report).markdown_content">
            <MarkdownRenderer
              :key="`report-${message.id}`"
              :content="reportContentCacheMap.get(message.data.expert_results.report).markdown_content"
            />
          </div>
          <div v-else class="report-section" v-for="(section, sectionKey) in reportContentCacheMap.get(message.data.expert_results.report)" :key="sectionKey">
            <h5 class="section-title">{{ formatSectionTitle(sectionKey) }}</h5>
            <div class="section-content">
              <template v-if="typeof section === 'string'">
                {{ section }}
              </template>
              <template v-else-if="Array.isArray(section)">
                <ul>
                  <li v-for="(item, idx) in section" :key="idx">{{ typeof item === 'object' ? JSON.stringify(item) : item }}</li>
                </ul>
              </template>
              <template v-else-if="typeof section === 'object'">
                <div v-for="(val, key) in section" :key="key" class="subsection">
                  <span class="subsection-key">{{ key }}:</span>
                  <span class="subsection-value">{{ typeof val === 'object' ? JSON.stringify(val) : val }}</span>
                </div>
              </template>
            </div>
          </div>
        </div>

        <!-- AI回复操作栏：复制按钮（用时统一由上方过程摘要展示） -->
        <div v-if="showAgentMessageFooter(message)" class="agent-message-footer">
          <div class="agent-message-tools">
            <button
              v-if="sessionId"
              class="agent-message-tool-button"
              type="button"
              title="分享此对话到共享面板"
              @click.stop="emit('share-session')"
            >
              <svg viewBox="0 0 24 24" aria-hidden="true">
                <circle cx="8" cy="8.5" r="3" />
                <circle cx="16.5" cy="10" r="2.4" />
                <path d="M3.5 19c.4-3 2.3-4.7 4.5-4.7s4.1 1.7 4.5 4.7" />
                <path d="M14 14.6c.8-.5 1.6-.8 2.5-.8 1.9 0 3.5 1.3 3.9 3.9" />
              </svg>
            </button>
            <button
              class="agent-message-tool-button"
              :class="{ copied: copiedAgentMessageId === message.id }"
              type="button"
              :title="copiedAgentMessageId === message.id ? '已复制' : '复制'"
              @click.stop="copyAgentMessage(message)"
            >
              <svg v-if="copiedAgentMessageId === message.id" viewBox="0 0 24 24" aria-hidden="true">
                <path d="m5 12 4 4 10-10" />
              </svg>
              <svg v-else viewBox="0 0 24 24" aria-hidden="true">
                <rect x="9" y="9" width="11" height="11" rx="2" />
                <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
              </svg>
            </button>
          </div>
        </div>
      </div>

      <!-- 错误消息 -->
      <div v-else-if="getMessageType(message) === 'error'" class="event-content error">
        <div class="event-icon">⚠️</div>
        <div class="event-text">{{ contentToString(getMessageContent(message)) }}</div>
      </div>
    </div>

    <details v-if="isAnalyzing && liveThoughtItems.length" class="assistant-live-thoughts">
      <summary>查看思考内容</summary>
      <div class="assistant-thought-content"><div v-for="thought in liveThoughtItems" :key="thought.id">{{ thought.content }}</div></div>
    </details>
    <div v-if="isAnalyzing" class="task-progress-status" aria-label="Agent 任务进度">
      <span class="thinking-indicator" aria-hidden="true"></span>
      <div class="task-progress-copy">
        <div class="task-progress-main">
          <span class="task-progress-stage" role="status" aria-live="polite">{{ currentProgressStatus }}</span>
          <span class="task-progress-elapsed" aria-live="off">{{ runningElapsedText }}</span>
        </div>
        <div v-if="currentProgressTip" class="task-progress-tip">
          <span>小技巧</span>
          <span>{{ currentProgressTip }}</span>
        </div>
      </div>
    </div>

      </div>
    </div>

    <button
      v-if="showScrollToBottom"
      class="scroll-bottom-button"
      type="button"
      title="回到底部"
      @click="scrollToBottomFromButton"
    >
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M12 5v14" />
        <path d="m6 13 6 6 6-6" />
      </svg>
    </button>

    <!-- 图片预览模态框 -->
    <div v-if="previewedImage" class="image-preview-modal" @click="closeImagePreview">
      <div class="image-preview-content" @click.stop>
        <AuthenticatedImage
          :source="previewedImage.url"
          :alt="previewedImage.name"
          class="preview-image"
          @resolved="setPreviewResolvedUrl"
        />
        <div class="preview-info">
          <span class="preview-filename">{{ previewedImage.name }}</span>
          <button
            v-if="previewedImage.downloadUrl"
            type="button"
            class="preview-download"
            :disabled="previewImageDownloading"
            @click.stop="downloadPreviewedImage"
          >
            {{ previewImageDownloading ? '下载中' : '下载' }}
          </button>
        </div>
        <button class="preview-close" @click="closeImagePreview" title="关闭 (ESC)">
          <svg viewBox="0 0 24 24">
            <line x1="18" y1="6" x2="6" y2="18" stroke="currentColor" stroke-width="2"/>
            <line x1="6" y1="6" x2="18" y2="18" stroke="currentColor" stroke-width="2"/>
          </svg>
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { authFetch } from '@/auth/http.js'
import { ref, watch, nextTick, computed, onMounted, onBeforeUnmount } from 'vue'
import { useReactStore } from '@/stores/reactStore'
import { useSessionResourceStore } from '@/stores/sessionResourceStore.js'
import {
  isImageAttachmentResource,
  resolveMessageAttachmentResource
} from '@/services/messageAttachmentPreview.js'
import { getAgentMode } from '@/config/agentModes.js'
import { projectConfig } from '@/config/projectConfig.js'
import {
  formatRunningElapsed,
  getAgentProgressStatus,
  selectAgentProgressTip
} from './agentPlatform/agentProgressPresentation.js'
import MarkdownRenderer from './MarkdownRenderer.vue'
import ReplyOutcomeCards from './ReplyOutcomeCards.vue'
import { indexInlineChartResources } from '@/services/inlineChartResources.js'
import AuthenticatedImage from './AuthenticatedImage.vue'
import {
  followsStructuredQuestion,
  getExecutingProcessMessages,
  getMessageType,
  getStructuredQuestionForFinal,
  getUnifiedProcessMessages as collectUnifiedProcessMessages,
  isProcessMessage
} from './reactAnalysis/messageProcessGrouping.js'

const reactStore = useReactStore()

// 【新增】辅助函数：将 content 转换为字符串（支持字符串和 content blocks 格式）
const contentToString = (content) => {
  if (content === null || content === undefined) {
    return ''
  }
  if (typeof content === 'string') {
    return content
  }
  if (Array.isArray(content)) {
    // Anthropic content blocks 格式：提取可显示文本块并拼接
    const textBlocks = content
      .filter(block => block.type === 'text' || block.type === 'thinking')
      .map(block => block.text || block.thinking || '')
    return textBlocks.length > 0 ? textBlocks.join('') : ''
  }
  if (typeof content === 'object') {
    if (content.text) return String(content.text)
    if (content.thinking) return String(content.thinking)
    if (content.message) return String(content.message)
    try {
      return JSON.stringify(content)
    } catch {
      return String(content)
    }
  }
  return String(content)
}

const props = defineProps({
  messages: {
    type: Array,
    default: () => []
  },
  isAnalyzing: {
    type: Boolean,
    default: false
  },
  showReflexion: {
    type: Boolean,
    default: false
  },
  reflexionCount: {
    type: Number,
    default: 0
  },
  useMarkdown: {
    type: Boolean,
    default: true  // 默认启用Markdown渲染
  },
  assistantMode: {
    type: String,
    default: 'general-agent'
  },
  agentMode: {
    type: String,
    default: 'assistant'
  },
  hideWelcome: {
    type: Boolean,
    default: false
  },
  // 【新增】当前选中的消息ID（用于高亮显示）
  selectedMessageId: {
    type: String,
    default: null
  },
  // 【新增】消息点击回调（用于知识问答模式选择消息查看来源）
  onMessageClick: {
    type: Function,
    default: null
  },
  // 【新增】分页加载状态
  hasMoreMessages: {
    type: Boolean,
    default: false
  },
  totalMessageCount: {
    type: Number,
    default: 0
  },
  loadingMore: {
    type: Boolean,
    default: false
  },
  sessionId: {
    type: String,
    default: ''
  }
})

const emit = defineEmits(['load-more', 'preview-message-attachment', 'share-session'])
const sessionResourceStore = useSessionResourceStore()
const currentSessionResources = () => sessionResourceStore.activeSessionId === props.sessionId
  ? sessionResourceStore.activeSessionState?.resources || []
  : []
const inlineCharts = computed(() => indexInlineChartResources(
  sessionResourceStore.sessionState(props.sessionId)?.resources, 'sessions', props.sessionId
))

const messagesContainer = ref(null)
const messagesContent = ref(null)

// 【新增】处理消息点击（支持所有模式的final消息）
const handleMessageClick = (message, index) => {
  // 检查是否是final消息且有sources字段（兼容新旧两种位置）
  const hasSources = getMessageType(message) === 'final' &&
    ((message.data?.sources && Array.isArray(message.data.sources) && message.data.sources.length > 0) ||
     (message.sources && Array.isArray(message.sources) && message.sources.length > 0))

  if (hasSources && props.onMessageClick) {
    props.onMessageClick(message.id, message)
  }
}

// 【新增】缓存报告内容，避免重复处理
const reportContentCache = ref(new Map())
// 【关键修复】添加响应式触发器，确保缓存更新后能触发视图更新
const cacheUpdateTrigger = ref(0)

// 【新增】事件完成状态管理（防抖机制：等待所有事件结束后再截图）
const pendingEventsCount = ref(0) // 待处理事件计数
const isProcessingComplete = ref(true) // 是否处理完成
let debounceTimer = null // 防抖定时器
const DEBOUNCE_DELAY = 2000 // 等待2秒确认没有新事件后开始处理

// 更新待处理事件计数
const updatePendingEvents = (messages) => {
  const toolUseCount = messages.filter(m => m.type === 'tool_use').length
  const toolResultCount = messages.filter(m => m.type === 'tool_result').length
  const thoughtCount = messages.filter(m => m.type === 'thought').length
  const totalPending = toolUseCount + toolResultCount + thoughtCount

  if (totalPending !== pendingEventsCount.value) {
    console.log(`[ReActMessageList] 待处理事件变化: ${pendingEventsCount.value} -> ${totalPending}`, {
      toolUses: toolUseCount,
      toolResults: toolResultCount,
      thoughts: thoughtCount
    })
    pendingEventsCount.value = totalPending

    // 如果没有待处理事件，设置防抖定时器
    if (totalPending === 0 && isProcessingComplete.value === false) {
      console.log(`[ReActMessageList] 所有事件已完成，等待 ${DEBOUNCE_DELAY}ms 后开始截图...`)
      clearTimeout(debounceTimer)
      debounceTimer = setTimeout(async () => {
        console.log('[ReActMessageList] 防抖时间到，开始截图和处理报告')
        isProcessingComplete.value = true
        await fillReportCache(messages)
      }, DEBOUNCE_DELAY)
    } else if (totalPending > 0) {
      // 有待处理事件，取消之前的防抖定时器
      clearTimeout(debounceTimer)
      debounceTimer = null
      isProcessingComplete.value = false
      console.log(`[ReActMessageList] 有 ${totalPending} 个待处理事件，暂停截图`)
    }
  }
}

// 【新增】备用触发函数：直接处理report expert数据
// 【新方案】后端直接生成图片URL，无需截图和占位符处理
const triggerReportCacheImmediately = async (messages) => {
  console.log('[ReActMessageList] triggerReportCacheImmediately 被调用')

  // 查找包含 report expert 的消息
  for (const msg of messages) {
    if (msg.data?.expert_results?.report) {
      const reportExpertData = msg.data.expert_results.report
      const cacheKey = JSON.stringify(reportExpertData?.tool_results || [])

      console.log('[ReActMessageList] 找到report expert:', {
        hasToolResults: !!reportExpertData?.tool_results,
        toolResultsLength: reportExpertData?.tool_results?.length || 0,
        cacheKey: cacheKey.substring(0, 50)
      })

      if (!reportContentCache.value.has(cacheKey)) {
        console.log('[ReActMessageList] 立即处理报告内容...')
        const res = await getReportContent(reportExpertData)
        reportContentCache.value.set(cacheKey, res)
        cacheUpdateTrigger.value++
        console.log('[ReActMessageList] 立即处理完成:', {
          hasContent: !!res?.markdown_content,
          contentLength: res?.markdown_content?.length || 0
        })
      }
    }
  }
}

// 【修复】异步预先处理报告内容（URL直接输出方案，无需截图）
const fillReportCache = async (messages) => {
  // 【新增】详细调试日志
  console.log('[ReActMessageList] fillReportCache 被调用', {
    messagesCount: messages?.length || 0,
    isProcessingComplete: isProcessingComplete.value
  })

  // 如果正在处理中，跳过
  if (!isProcessingComplete.value) {
    console.log('[ReActMessageList] 正在处理中，跳过')
    return
  }

  // 【新方案】后端直接生成图片URL，无需前端截图和占位符替换
  const tasks = []
  messages.forEach(msg => {
    if (msg.data?.expert_results?.report) {
      const reportExpertData = msg.data.expert_results.report
      const cacheKey = JSON.stringify(reportExpertData?.tool_results || [])
      if (!reportContentCache.value.has(cacheKey)) {
        tasks.push(
          getReportContent(reportExpertData).then(res => {
            // 【关键修复】更新缓存并触发响应式更新
            reportContentCache.value.set(cacheKey, res)
            cacheUpdateTrigger.value++ // 触发响应式更新
            console.log('[ReActMessageList] 缓存已更新，触发视图刷新', {
              cacheKey: cacheKey.substring(0, 50),
              hasContent: !!res?.markdown_content,
              contentLength: res?.markdown_content?.length || 0
            })
          })
        )
      }
    }
  })
  if (tasks.length) {
    console.log('[ReActMessageList] 开始处理', tasks.length, '个报告任务')
    await Promise.allSettled(tasks)
    console.log('[ReActMessageList] 所有报告任务完成')
  } else {
    console.log('[ReActMessageList] 没有需要处理的报告任务')
  }
}

// 监听消息变化，填充缓存（在展示前获取截图并替换占位符）
// 【关键修复】使用防抖机制，等待所有事件完成后再截图
watch(
  () => props.messages,
  async (newMessages, oldMessages) => {
    console.log('[ReActMessageList] watch触发 - 消息变化:', {
      新消息数量: newMessages?.length || 0,
      旧消息数量: oldMessages?.length || 0,
      消息类型分布: {
        user: newMessages?.filter(m => m.type === 'user').length || 0,
        thought: newMessages?.filter(m => m.type === 'thought').length || 0,
        tool_use: newMessages?.filter(m => m.type === 'tool_use').length || 0,
        tool_result: newMessages?.filter(m => m.type === 'tool_result').length || 0,
        final: newMessages?.filter(m => m.type === 'final').length || 0
      }
    })

    // 【新增】检查是否有report expert数据，如果有立即处理（不等待防抖）
    const hasReportData = newMessages.some(msg => msg.data?.expert_results?.report)
    if (hasReportData) {
      console.log('[ReActMessageList] 检测到report数据，触发备用处理')
      triggerReportCacheImmediately(newMessages)
    }

    // 检查消息数量变化
    const newLength = newMessages?.length || 0
    const oldLength = oldMessages?.length || 0

    if (newLength === 0) {
      console.log('[ReActMessageList] 消息数量为0，跳过处理')
      return
    }

    // 如果是首次加载，直接处理
    if (oldLength === 0) {
      console.log('[ReActMessageList] 首次加载消息，消息数量:', newLength)
      isProcessingComplete.value = false
      updatePendingEvents(newMessages)
      return
    }

    // 检查是否有新消息添加
    const hasNewMessages = newLength > oldLength

    if (hasNewMessages) {
      // 有新消息，标记为处理中并更新待处理事件计数
      console.log('[ReActMessageList] 检测到新消息，延迟处理')
      isProcessingComplete.value = false
      clearTimeout(debounceTimer)
      updatePendingEvents(newMessages)
    } else {
      console.log('[ReActMessageList] 消息数量未变化，可能是内容更新')
    }
  },
  { deep: true, immediate: true }
)

// 只读取已缓存的结果，避免在计算属性里做异步
// 【关键修复】依赖 cacheUpdateTrigger 确保缓存更新后重新计算
const reportContentCacheMap = computed(() => {
  // 依赖 cacheUpdateTrigger 触发重新计算
  const _ = cacheUpdateTrigger.value
  
  const cacheMap = new Map()
  props.messages.forEach(msg => {
    if (msg.data?.expert_results?.report) {
      const reportExpertData = msg.data.expert_results.report
      const cacheKey = JSON.stringify(reportExpertData?.tool_results || [])
      if (reportContentCache.value.has(cacheKey)) {
        const cached = reportContentCache.value.get(cacheKey)
        cacheMap.set(reportExpertData, cached)
        console.log('[ReActMessageList] reportContentCacheMap 读取缓存', {
          cacheKey: cacheKey.substring(0, 50),
          hasContent: !!cached?.markdown_content,
          contentLength: cached?.markdown_content?.length || 0
        })
      }
    }
  })
  return cacheMap
})

// 根据所选智能体返回欢迎消息内容
const welcomeContent = computed(() => {
  const selectedAgent = getAgentMode(props.agentMode, projectConfig.agentModeOverrides)
  const agent = selectedAgent?.welcome
    ? selectedAgent
    : getAgentMode('assistant', projectConfig.agentModeOverrides)

  return {
    title: agent.name,
    description: agent.welcome.description,
    features: agent.welcome.features,
    example: agent.welcome.example
  }
})

// 执行中的过程消息：只显示当前用户消息之后、最终答案到达之前的过程。
const executingProcessMessages = computed(() => {
  return getExecutingProcessMessages(props.messages)
})

const displayedMessages = computed(() => {
  return props.messages.filter(m => {
    const type = getMessageType(m)
    return type === 'user' || type === 'final' || type === 'error'
  })
})

// 【新增】details展开状态管理（用于控制<details>的open属性）
const expandedProcessIds = ref(new Set())
const toggleThoughtExpanded = messageId => {
  const next = new Set(expandedProcessIds.value)
  if (next.has(messageId)) next.delete(messageId)
  else next.add(messageId)
  expandedProcessIds.value = next
}

const expandedUserMessageIds = ref(new Set())
const copiedUserMessageId = ref(null)
const USER_MESSAGE_PREVIEW_LENGTH = 320
const USER_MESSAGE_PREVIEW_LINES = 6
let copiedUserMessageTimer = null

// 【新增】判断final消息的过程区域是否应该展开
const isProcessExpanded = (messageId) => {
  return Boolean(messageId && expandedProcessIds.value.has(messageId))
}

const getMessageContent = (message) => message?.content ?? message?.content_preview ?? ''

const isPendingSteeringMessage = (message) => message?.steering && message?.steeringStatus === 'pending'

const getUserMessageText = (content) => contentToString(content).trim()

const isUserMessageLong = (content) => {
  const text = getUserMessageText(content)
  if (text.length > USER_MESSAGE_PREVIEW_LENGTH) return true
  return text.split(/\r?\n/).length > USER_MESSAGE_PREVIEW_LINES
}

const isUserMessageCollapsed = (message) => {
  if (!message?.id || !isUserMessageLong(getMessageContent(message))) return false
  return !expandedUserMessageIds.value.has(message.id)
}

const getUserMessageDisplayText = (message) => {
  const text = getUserMessageText(getMessageContent(message))
  if (!isUserMessageCollapsed(message)) return text

  const lines = text.split(/\r?\n/)
  const byLines = lines.length > USER_MESSAGE_PREVIEW_LINES
    ? lines.slice(0, USER_MESSAGE_PREVIEW_LINES).join('\n')
    : text

  if (byLines.length <= USER_MESSAGE_PREVIEW_LENGTH) {
    return `${byLines.trimEnd()}...`
  }
  return `${byLines.slice(0, USER_MESSAGE_PREVIEW_LENGTH).trimEnd()}...`
}

const toggleUserMessageExpanded = (messageId) => {
  if (!messageId) return
  const next = new Set(expandedUserMessageIds.value)
  if (next.has(messageId)) {
    next.delete(messageId)
  } else {
    next.add(messageId)
  }
  expandedUserMessageIds.value = next
}

const markUserMessageCopied = (messageId) => {
  copiedUserMessageId.value = messageId || null
  if (copiedUserMessageTimer) {
    clearTimeout(copiedUserMessageTimer)
  }
  copiedUserMessageTimer = setTimeout(() => {
    copiedUserMessageId.value = null
    copiedUserMessageTimer = null
  }, 1400)
}

// 【新增】共享剪贴板写入（优先 Clipboard API，失败时降级 execCommand）
const writeClipboardText = async (text) => {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch (error) {
    console.warn('Clipboard copy failed, falling back:', error)
  }

  try {
    const textarea = document.createElement('textarea')
    textarea.value = text
    textarea.setAttribute('readonly', '')
    textarea.style.position = 'fixed'
    textarea.style.left = '-9999px'
    document.body.appendChild(textarea)
    textarea.select()
    document.execCommand('copy')
    document.body.removeChild(textarea)
    return true
  } catch (error) {
    console.warn('Clipboard fallback copy failed:', error)
    return false
  }
}

const copyUserMessage = async (message) => {
  const text = getUserMessageText(getMessageContent(message))
  if (!text) return

  if (await writeClipboardText(text)) {
    markUserMessageCopied(message?.id)
  }
}

// 【新增】AI回复（final消息）复制按钮状态与处理
const copiedAgentMessageId = ref(null)
let copiedAgentMessageTimer = null

const markAgentMessageCopied = (messageId) => {
  copiedAgentMessageId.value = messageId || null
  if (copiedAgentMessageTimer) {
    clearTimeout(copiedAgentMessageTimer)
  }
  copiedAgentMessageTimer = setTimeout(() => {
    copiedAgentMessageId.value = null
    copiedAgentMessageTimer = null
  }, 1400)
}

const copyAgentMessage = async (message) => {
  const text = contentToString(getMessageContent(message)).trim()
  if (!text) return

  if (await writeClipboardText(text)) {
    markAgentMessageCopied(message?.id)
  }
}

// 首响用时（从用户输入到开始回答）：优先使用生命周期终态时记录的first_response_ms，
// 否则用 final 消息（流式路径下创建于首个回答块到达时刻）与其前最近 user 消息的
// 时间戳差值兜底（历史消息恢复场景）。不要回退到response_duration_ms（总时长口径）
const formatResponseDuration = (durationMs) => {
  if (!Number.isFinite(durationMs) || durationMs < 0) return ''
  const totalSeconds = durationMs / 1000
  if (totalSeconds < 60) return `${totalSeconds.toFixed(1)} 秒`
  const totalWholeSeconds = Math.round(totalSeconds)
  const minutes = Math.floor(totalWholeSeconds / 60)
  const seconds = totalWholeSeconds % 60
  if (minutes < 60) return seconds ? `${minutes} 分 ${seconds} 秒` : `${minutes} 分`
  const hours = Math.floor(minutes / 60)
  const restMinutes = minutes % 60
  return restMinutes ? `${hours} 小时 ${restMinutes} 分` : `${hours} 小时`
}

const finalDurationTextMap = computed(() => {
  const map = new Map()
  const msgs = props.messages

  for (let i = 0; i < msgs.length; i++) {
    const message = msgs[i]
    if (getMessageType(message) !== 'final') continue

    const precomputed = message.data?.first_response_ms == null ? NaN : Number(message.data.first_response_ms)
    let durationMs = Number.isFinite(precomputed) ? precomputed : null

    if (durationMs === null) {
      let startTimestamp = null
      for (let j = i - 1; j >= 0; j--) {
        if (getMessageType(msgs[j]) === 'user') {
          startTimestamp = msgs[j].timestamp
          break
        }
      }
      const endTimestamp = message.timestamp
      if (startTimestamp && endTimestamp) {
        const start = Date.parse(startTimestamp)
        const end = Date.parse(endTimestamp)
        if (Number.isFinite(start) && Number.isFinite(end)) {
          durationMs = end - start
        }
      }
    }

    const text = formatResponseDuration(durationMs)
    if (text) map.set(message.id, text)
  }

  return map
})

const getFinalDurationText = (message) => finalDurationTextMap.value.get(message?.id) || ''

// 【新增】AI回复操作栏显示条件：流式结束且有可复制内容
const showAgentMessageFooter = (message) => (
  message?.streaming !== true && !!contentToString(getMessageContent(message)).trim()
)

const getProcessCorrelationId = (message) => {
  const data = message?.data || {}
  if (data.tool_use_id) return `tool:${data.tool_use_id}`
  if (data.tool_call_id) return `tool:${data.tool_call_id}`
  if (data.id) return `tool:${data.id}`
  if (data.task_id) return `task:${data.task_id}`
  if (data.expert_type) return `expert:${data.expert_type}`
  return null
}

const getProcessToolName = (message) => {
  const data = message?.data || {}
  if (data.tool_name) return data.tool_name
  if (data.tool) return data.tool
  if (data.name) return data.name
  if (data.expert_type) return getExpertLabel(data.expert_type)

  const text = contentToString(getMessageContent(message))
  const toolUseMatch = text.match(/Tool Use:\s*([^\s(]+)/i)
  if (toolUseMatch?.[1]) return toolUseMatch[1]
  const cnMatch = text.match(/执行【([^】]+)】/)
  if (cnMatch?.[1]) return cnMatch[1]
  return text.replace(/^[\u{1F527}\u2705\u274C]\s*/u, '').split(/[(:：\n]/)[0].trim() || '工具调用'
}

const getProcessInput = (message) => {
  const data = message?.data || {}
  if (data.input !== undefined) return data.input
  if (data.params !== undefined) return data.params
  if (data.arguments !== undefined) return data.arguments
  return null
}

const getProcessResultSummary = (message) => {
  const data = message?.data || {}
  const result = data.result
  if (result?.summary) return result.summary
  if (result?.error) return result.error
  if (data.status) return `状态: ${data.status}`
  if (Array.isArray(data.file_paths)) return `产生 ${data.file_paths.length} 个数据结果`
  const text = contentToString(getMessageContent(message)).trim()
  return text.replace(/^[\u{1F527}\u2705\u274C]\s*/u, '') || ''
}

const shouldShowThought = (message, previousThought = '') => {
  const content = contentToString(getMessageContent(message)).trim()
  if (!content) return false
  const isTemplateThinking =
    content.startsWith('准备调用工具:') ||
    content.startsWith('我需要调用') ||
    content.startsWith('现在调用') ||
    content.startsWith('开始执行') ||
    content === '思考回复策略' ||
    content === '思考中...'
  if (isTemplateThinking) return false
  if (previousThought && previousThought === content) {
    return false
  }
  return true
}

const buildProcessItems = (messages, options = {}) => {
  const items = []
  const toolItemsByKey = new Map()
  let previousThought = ''

  for (const message of messages || []) {
    const type = getMessageType(message)

    if (type === 'thought') {
      const content = contentToString(getMessageContent(message))
      if (!shouldShowThought(message, previousThought)) continue
      previousThought = content.trim()
      items.push({
        kind: 'thought',
        id: message.id || `thought-${items.length}`,
        content,
        streaming: message.streaming === true
      })
      continue
    }

    if (type === 'tool_use') {
      const key = getProcessCorrelationId(message) || `message:${message.id}`
      const existingItem = toolItemsByKey.get(key)
      if (existingItem) {
        existingItem.toolName = getProcessToolName(message)
        existingItem.input = getProcessInput(message)
        existingItem.startedAt = message.timestamp
        if (!existingItem.result) {
          existingItem.status = 'running'
        }
        continue
      }

      const item = {
        kind: 'tool',
        id: key,
        correlationId: key,
        toolUseId: message.data?.tool_use_id || null,
        toolName: getProcessToolName(message),
        input: getProcessInput(message),
        result: null,
        resultHidden: false,
        summary: '',
        status: 'running',
        startedAt: message.timestamp
      }
      toolItemsByKey.set(key, item)
      items.push(item)
      continue
    }

    if (type === 'tool_result') {
      const key = getProcessCorrelationId(message)
      let item = key ? toolItemsByKey.get(key) : null
      if (!item) {
        item = {
          kind: 'tool',
          id: key || `result:${message.id}`,
          correlationId: key,
          toolUseId: message.data?.tool_use_id || null,
          toolName: getProcessToolName(message),
          input: null,
          result: null,
          resultHidden: false,
          summary: '',
          status: 'done',
          startedAt: null
        }
        if (key) toolItemsByKey.set(key, item)
        items.push(item)
      }

      item.status = message.data?.is_error ? 'error' : 'done'
      item.result = message.data?.result ?? message.data ?? null
      item.resultHidden = false
      item.summary = getProcessResultSummary(message)
      item.completedAt = message.timestamp
    }
  }

  if (options.finalized) {
    for (const item of items) {
      if (item.kind === 'tool' && item.status === 'running') {
        item.status = 'called'
      }
    }
  }

  return items
}

const liveProcessItems = computed(() => buildProcessItems(executingProcessMessages.value))
const liveThoughtItems = computed(() => liveProcessItems.value.filter(item => item.kind === 'thought'))
const runningElapsedSeconds = ref(0)
const progressTipSeed = ref(0)
let progressStartedAt = 0
let progressTimer = null

const currentProgressStatus = computed(() => getAgentProgressStatus(liveProcessItems.value, props.agentMode))
const runningElapsedText = computed(() => formatRunningElapsed(runningElapsedSeconds.value))
const currentProgressTip = computed(() => {
  if (runningElapsedSeconds.value < 6) return ''
  const rotationIndex = Math.floor((runningElapsedSeconds.value - 6) / 10)
  return selectAgentProgressTip(props.agentMode, rotationIndex, progressTipSeed.value)
})

const stopProgressTimer = () => {
  if (progressTimer !== null) window.clearInterval(progressTimer)
  progressTimer = null
}

const startProgressTimer = () => {
  stopProgressTimer()
  progressStartedAt = Date.now()
  runningElapsedSeconds.value = 0
  const latestUser = [...props.messages].reverse().find(message => getMessageType(message) === 'user')
  progressTipSeed.value = String(latestUser?.id || props.sessionId || props.agentMode)
    .split('')
    .reduce((total, char) => total + char.charCodeAt(0), 0)
  progressTimer = window.setInterval(() => {
    runningElapsedSeconds.value = Math.floor((Date.now() - progressStartedAt) / 1000)
  }, 1000)
}

watch(() => [props.isAnalyzing, props.sessionId], ([analyzing, sessionId], previous = []) => {
  const [wasAnalyzing, previousSessionId] = previous
  if (analyzing && (!wasAnalyzing || sessionId !== previousSessionId)) startProgressTimer()
  else if (!analyzing) stopProgressTimer()
}, { immediate: true })

const getProcessItemsForFinal = (finalMessage, allMessages) => {
  return buildProcessItems(getUnifiedProcessMessages(finalMessage, allMessages), { finalized: true })
}

const getThoughtItemsForFinal = message => getProcessItemsForFinal(message, props.messages).filter(item => item.kind === 'thought')

const getProcessSummaryText = (finalMessage, allMessages) => {
  const items = getProcessItemsForFinal(finalMessage, allMessages)
  const toolCount = items.filter(item => item.kind === 'tool').length
  const failedCount = items.filter(item => item.kind === 'tool' && item.status === 'error').length
  const duration = getFinalDurationText(finalMessage)
  const summary = `${duration ? `${duration}后开始回答` : '已完成'} · ${toolCount}个工具调用`
  return failedCount > 0 ? `${summary} · ${failedCount}个步骤失败` : summary
}

const getProcessStatusText = (status) => {
  const labels = {
    running: '执行中',
    called: '已调用',
    done: '已完成',
    error: '失败'
  }
  return labels[status] || '处理中'
}

const hasProcessValue = (value) => {
  if (value === null || value === undefined || value === '') return false
  if (Array.isArray(value)) return value.length > 0
  if (typeof value === 'object') return Object.keys(value).length > 0
  return true
}

const formatProcessValue = (value) => {
  if (typeof value === 'string') return value
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

const getUnifiedProcessMessages = (finalMessage, allMessages) => {
  return collectUnifiedProcessMessages(finalMessage, allMessages)
}

const showScrollToBottom = ref(false)
let followingBottom = true
let lastScrollTop = 0
let pendingHistory = null
let resizeObserver

const updateScrollState = () => {
  const container = messagesContainer.value
  if (!container || !container.clientHeight) return
  showScrollToBottom.value = container.scrollHeight - container.scrollTop - container.clientHeight > 30
  lastScrollTop = container.scrollTop
}

// Observe rendered sizes so streaming text, images and composer resizing share one path.
const syncScroll = () => {
  const container = messagesContainer.value
  if (!container || !container.clientHeight) return
  if (followingBottom && !pendingHistory) container.scrollTop = container.scrollHeight
  updateScrollState()
}

const scrollToBottomFromButton = () => {
  followingBottom = true
  pendingHistory = null
  syncScroll()
}

const loadMoreMessages = () => {
  const container = messagesContainer.value
  if (!container || !props.hasMoreMessages || props.loadingMore || pendingHistory) return
  followingBottom = false
  pendingHistory = { height: container.scrollHeight, top: container.scrollTop }
  emit('load-more')
}

const handleUserScroll = () => {
  const container = messagesContainer.value
  if (!container || !container.clientHeight) return
  const isScrollingUp = container.scrollTop < lastScrollTop
  const atBottom = container.scrollHeight - container.scrollTop - container.clientHeight <= 30
  if (atBottom) followingBottom = true
  else if (isScrollingUp) followingBottom = false
  if (isScrollingUp && container.scrollTop <= 30) loadMoreMessages()
  updateScrollState()
}

const handleContentClick = (event) => {
  // Expanding a message should keep the clicked section in view.
  if (event.target.closest('summary, .user-message-expand')) followingBottom = false
}

watch(
  () => [props.messages.length, props.messages[0]?.id],
  ([length, firstId], [oldLength, oldFirstId]) => {
    const container = messagesContainer.value
    if (pendingHistory && firstId !== oldFirstId && length > oldLength && container) {
      container.scrollTop = pendingHistory.top + container.scrollHeight - pendingHistory.height
      pendingHistory = null
      updateScrollState()
    } else if (oldLength === 0 || (length > oldLength && getMessageType(props.messages[length - 1]) === 'user')) {
      scrollToBottomFromButton()
    }
  },
  { flush: 'post' }
)

watch(() => props.loadingMore, (loading) => {
  if (!loading) pendingHistory = null
}, { flush: 'post' })

watch(() => props.sessionId, () => {
  pendingHistory = null
  followingBottom = true
  nextTick(syncScroll)
})

onMounted(() => {
  resizeObserver = new ResizeObserver(syncScroll)
  resizeObserver.observe(messagesContainer.value)
  resizeObserver.observe(messagesContent.value)
  syncScroll()
  document.addEventListener('keydown', handleEscKey)
})

// 批量加载历史时默认折叠分析过程；用户手动展开状态只在当前加载批次内保留
watch(
  () => props.messages,
  (newMessages, oldMessages) => {
    if (!newMessages || newMessages.length === 0) return

    const isFirstLoad = !oldMessages || oldMessages.length === 0
    const isBulkLoad = oldMessages && Math.abs(newMessages.length - oldMessages.length) > 5

    if (isFirstLoad || isBulkLoad) {
      expandedProcessIds.value.clear()
    }
  },
  { deep: true }
)

// 清理滚动事件监听
onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  stopProgressTimer()
  if (copiedUserMessageTimer) {
    clearTimeout(copiedUserMessageTimer)
  }
  if (copiedAgentMessageTimer) {
    clearTimeout(copiedAgentMessageTimer)
  }
  document.removeEventListener('keydown', handleEscKey)
})

// 处理ESC键关闭图片预览
const handleEscKey = (e) => {
  if (e.key === 'Escape' && previewedImage.value) {
    closeImagePreview()
  }
}

// 获取专家标签
const getExpertLabel = (expertType) => {
  const labelMap = {
    'weather': '气象分析专家',
    'component': '组分分析专家',
    'viz': '可视化专家',
    'report': '报告生成专家'
  }
  return labelMap[expertType] || expertType
}

// 已移除脱敏限制

// 【新增】带缓存的获取报告内容函数（用于模板中避免重复调用）
const getCachedReportContent = async (expertData) => {
  const cacheKey = JSON.stringify(expertData?.tool_results || [])
  if (reportContentCache.value.has(cacheKey)) {
    return reportContentCache.value.get(cacheKey)
  }
  // 如果缓存中没有，调用原始函数
  return await getReportContent(expertData)
}

// 获取报告完整内容（新方案：后端直接生成图片URL）
const getReportContent = async (expertData) => {
  console.log('getReportContent expertData:', expertData)

  // 【新增】使用缓存，避免重复处理
  const cacheKey = JSON.stringify(expertData?.tool_results || [])
  if (reportContentCache.value.has(cacheKey)) {
    console.log('[ReActMessageList] 使用缓存的报告内容')
    const cached = reportContentCache.value.get(cacheKey)
    console.log('[ReActMessageList] 缓存内容长度:', cached?.markdown_content?.length || 0)
    return reportContentCache.value.get(cacheKey)
  }

  if (!expertData?.tool_results?.length) {
    console.log('No tool_results')
    return null
  }
  const reportResult = expertData.tool_results.find(t => t.tool === 'report_generation')
  console.log('reportResult:', reportResult)
  if (!reportResult?.result) {
    console.log('No result in reportResult')
    return null
  }

  const result = reportResult.result

  // 【修复】处理Markdown格式的报告内容 - 合并所有sections
  if (result.sections && result.sections.length > 0) {
    // 检查是否为Markdown格式（通过检查第一个section）
    const firstSection = result.sections[0]
    if (firstSection.markdown_content) {
      // 【关键修复】合并所有sections的markdown_content，而不是只取第一个
      let allMarkdownContent = result.sections
        .filter(section => section.markdown_content)
        .map(section => section.markdown_content)
        .join('\n\n')

      console.log('Markdown格式报告（合并所有sections）:', allMarkdownContent.substring(0, 500) + '...')
      console.log('总sections数量:', result.sections.length)
      console.log('合并后内容长度:', allMarkdownContent.length)

      // 【新方案】后端直接生成图片URL格式，前端无需处理占位符
      console.log('[ReActMessageList] 检查图片格式...')
      console.log('[ReActMessageList] 包含/api/image/:', allMarkdownContent.includes('/api/image/'))
      console.log('[ReActMessageList] 包含base64:', allMarkdownContent.includes('data:image/png;base64,'))

      // 【新增】清理后端章节标识标记（这些标识用于提取章节，但不应显示给用户）
      allMarkdownContent = allMarkdownContent
        .replace(/\[WEATHER_SECTION_START\]/g, '')
        .replace(/\[WEATHER_SECTION_END\]/g, '')
        .replace(/\[COMPONENT_SECTION_START\]/g, '')
        .replace(/\[COMPONENT_SECTION_END\]/g, '')
        .replace(/\[CONCLUSION_SECTION_START\]/g, '')
        .replace(/\[CONCLUSION_SECTION_END\]/g, '')
        .replace(/\[CHART_\d+_START\]/g, '')
        .replace(/\[CHART_\d+_END\]/g, '')

      const result1 = { markdown_content: allMarkdownContent }
      reportContentCache.value.set(cacheKey, result1)
      // 【关键修复】触发响应式更新，确保视图刷新
      cacheUpdateTrigger.value++
      console.log('[ReActMessageList] getReportContent 更新缓存并触发刷新', {
        cacheKey: cacheKey.substring(0, 50),
        contentLength: allMarkdownContent.length
      })
      return result1
    } else if (typeof firstSection === 'object' && !firstSection.markdown_content) {
      // JSON格式的sections（兼容旧格式）- 也需要合并所有sections
      console.log('JSON格式sections数量:', result.sections.length)
      // 返回所有sections的合并对象
      const mergedSections = {}
      result.sections.forEach((section, index) => {
        Object.keys(section).forEach(key => {
          mergedSections[`${index}_${key}`] = section[key]
        })
      })
      reportContentCache.value.set(cacheKey, mergedSections)
      cacheUpdateTrigger.value++ // 触发响应式更新
      return mergedSections
    }
  } else if (result.summary || result.title) {
    // 如果只有summary或title，构建简单的markdown内容
    const markdownContent = `# ${result.title || '环境数据分析报告'}\n\n${result.summary || ''}`
    console.log('构建的Markdown内容:', markdownContent)
    const result2 = { markdown_content: markdownContent }
    reportContentCache.value.set(cacheKey, result2)
    cacheUpdateTrigger.value++ // 触发响应式更新
    return result2
  }

  console.log('无法解析报告内容，result:', result)
  const result3 = null
  reportContentCache.value.set(cacheKey, result3)
  cacheUpdateTrigger.value++ // 触发响应式更新
  return result3
}

// 格式化section标题
const formatSectionTitle = (key) => {
  const titleMap = {
    '1_overall_assessment': '总体评估',
    '2_meteorological_analysis': '气象分析',
    '3_chemical_diagnostics': '化学诊断',
    '5_control_recommendations': '控制建议',
    '6_risk_assessment': '风险评估',
    'executive_summary': '执行摘要',
    'report_metadata': '报告元数据'
  }
  return titleMap[key] || key
}

// 附件预览
const previewedImage = ref(null)
const previewImageDownloading = ref(false)
let attachmentPreviewToken = 0

const previewAttachment = async (attachment) => {
  const token = ++attachmentPreviewToken
  try {
    const resource = await resolveMessageAttachmentResource(
      sessionResourceStore,
      props.sessionId,
      attachment
    )
    if (token !== attachmentPreviewToken) return
    if (isImageAttachmentResource(resource)) {
      previewedImage.value = {
        ...attachment,
        name: resource.label || attachment.name,
        url: resource.content_url,
        downloadUrl: resource.download_url,
        resolvedUrl: ''
      }
      return
    }
    emit('preview-message-attachment', {
      sessionId: props.sessionId,
      resourceId: resource.resource_id
    })
  } catch (error) {
    if (token === attachmentPreviewToken) {
      console.error('[message-attachment-preview] failed', error)
      window.alert(error?.message || '附件资源不可用')
    }
  }
}

const setPreviewResolvedUrl = (url) => {
  if (previewedImage.value) {
    previewedImage.value.resolvedUrl = url
  }
}

const closeImagePreview = () => {
  previewedImage.value = null
}

const downloadPreviewedImage = async () => {
  const current = previewedImage.value
  if (!current?.downloadUrl || previewImageDownloading.value) return
  previewImageDownloading.value = true
  try {
    const response = await authFetch(current.downloadUrl)
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    const objectUrl = URL.createObjectURL(await response.blob())
    const link = document.createElement('a')
    link.href = objectUrl
    link.download = current.name || 'image'
    document.body.appendChild(link)
    link.click()
    link.remove()
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 0)
  } catch (error) {
    console.error('[message-attachment-download] failed', error)
    window.alert(error?.message || '下载失败')
  } finally {
    previewImageDownloading.value = false
  }
}
</script>

<style lang="scss" scoped>
.message-viewport {
  flex: 1;
  min-height: 0;
  min-width: 0;
  position: relative;
}

.react-message-list {
  height: 100%;
  overflow-y: auto;
  overflow-anchor: none;

  &::-webkit-scrollbar {
    width: 6px;
  }

  &::-webkit-scrollbar-thumb {
    background: var(--scrollbar-thumb);
    border-radius: 4px;
  }
}

.message-list-content {
  min-height: 100%;
  padding: 20px;
  display: flex;
  flex-direction: column;
}

// 加载更多按钮
.load-more-container {
  display: flex;
  justify-content: center;
  padding: 12px 0 8px;
}

.load-more-btn {
  padding: 8px 20px;
  border: 1px solid var(--border-2);
  border-radius: 20px;
  background: var(--bg-muted);
  color: var(--text-2);
  font-size: 13px;
  cursor: pointer;
  transition: all 0.2s ease;

  &:hover {
    background: var(--bg-hover);
    border-color: var(--border-3);
    color: var(--text-1);
  }
}

.loading-indicator {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--text-3);
  font-size: 13px;

  .spinner {
    display: inline-block;
    width: 14px;
    height: 14px;
    border: 2px solid var(--border-2);
    border-top-color: var(--text-3);
    border-radius: 50%;
    animation: spin 0.6s linear infinite;
  }
}

@keyframes spin {
  to { transform: rotate(360deg); }
}

@keyframes slideIn {
  from {
    opacity: 0;
    transform: translateY(-10px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

.welcome-message {
  text-align: center;
  width: min(760px, 100%);
  margin: auto;
  padding: 36px 20px;
  color: var(--text-2);

  h2 {
    color: #24324a;
    margin: 0 0 12px;
    font-size: 24px;
    line-height: 1.25;
  }

  p {
    margin: 0 auto;
    max-width: 680px;
    line-height: 1.7;
  }

  .welcome-capabilities {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 6px;
    margin: 22px auto 0;
    padding: 0;
    list-style: none;
    text-align: center;
  }

  .welcome-capability {
    color: var(--text-1);
    font-size: 13px;
    line-height: 1.6;
    text-align: center;
  }

  .hint {
    margin-top: 18px;
    color: #6f7f97;
    font-size: 13px;
    font-style: normal;
  }
}

.scroll-bottom-button {
  position: absolute;
  bottom: 14px;
  left: 50%;
  transform: translateX(-50%);
  z-index: 20;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border: 1px solid var(--border-2);
  border-radius: 999px;
  color: var(--text-2);
  background: rgba(255, 255, 255, 0.96);
  box-shadow: var(--shadow-1);
  cursor: pointer;
  transition: color 0.16s ease, border-color 0.16s ease, transform 0.16s ease;

  svg {
    width: 18px;
    height: 18px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.8;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    color: var(--color-primary);
    border-color: #90CAF9;
    transform: translate(-50%, -1px);
  }
}

.message {
  animation: fadeIn 0.3s;
}

.message-wrapper {
  margin: 0;
  display: flex;
  flex-direction: column;

  // 有来源的消息可点击（所有模式）
  &.clickable {
    cursor: pointer;
    border-radius: 8px;
    transition: background 0.2s;
    position: relative;

    &:hover {
      background: var(--color-primary-bg);
    }

    // 选中状态
    &.selected {
      background: var(--color-primary-bg);
      border-left: 3px solid var(--color-primary);

      &:hover {
        background: var(--color-primary-bg);
      }
    }

    // 来源提示样式
    .qa-sources {
      opacity: 0.7;
      transition: opacity 0.2s;
    }

    &:hover .qa-sources {
      opacity: 1;
    }
  }

  &.has-sources {
    .qa-sources {
      cursor: pointer;
    }
  }
}

.message-wrapper + .message-wrapper {
  margin-top: 0;
}

.user-message {
  position: relative;
  padding: 10px 16px;
  background: var(--bg-bubble-user);
  border-radius: var(--radius-lg);
  border-top-right-radius: 2px;
  border: 1px solid var(--border-2);
  margin-left: auto;
  margin-right: 0;
  align-self: flex-end;
  text-align: left;
  font-size: 14px;
  line-height: 1.6;
  display: inline-flex;
  flex-direction: column;
  align-items: flex-start;
  justify-content: flex-start;
  width: auto;
  max-width: 70%;
  box-sizing: border-box;
  min-width: 0;

  &.steering-pending {
    background: #f7f8fa;
    border-style: dashed;
    border-color: #b7c0cc;
    color: #6b7280;
    opacity: 0.82;
  }

  .user-message-status {
    margin-bottom: 4px;
    display: inline-flex;
    align-items: center;
    height: 14px;

    .pending-steering-icon {
      display: inline-flex;
      align-items: center;
      gap: 4px;

      span {
        width: 5px;
        height: 5px;
        border-radius: 50%;
        background: var(--text-2);
        opacity: 0.42;
        animation: message-pending-steering-pulse 1.2s ease-in-out infinite;

        &:nth-child(2) {
          animation-delay: 0.16s;
        }

        &:nth-child(3) {
          animation-delay: 0.32s;
        }
      }
  }
}

  .message-content {
    text-align: left;
    min-width: 0;
    max-width: 100%;
  }

  .user-message-text {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    word-break: break-word;

    &.collapsed {
      color: #3f4756;
    }
  }

  .user-message-expand {
    margin-top: 6px;
    padding: 0;
    border: none;
    background: transparent;
    color: var(--color-primary);
    font-size: 12px;
    line-height: 1.4;
    cursor: pointer;

    &:hover {
      color: #0D47A1;
      text-decoration: underline;
    }
  }

  .user-message-tools {
    position: absolute;
    top: 6px;
    right: 6px;
    display: flex;
    gap: 4px;
    opacity: 0;
    pointer-events: none;
    transition: opacity 0.16s ease;
  }

  &:hover .user-message-tools,
  &:focus-within .user-message-tools {
    opacity: 1;
    pointer-events: auto;
  }

  .user-message-tool-button {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    width: 26px;
    height: 26px;
    border: 1px solid var(--border-2);
    border-radius: 6px;
    color: #627089;
    background: rgba(255, 255, 255, 0.92);
    cursor: pointer;
    transition: color 0.16s ease, border-color 0.16s ease, background 0.16s ease;

    svg {
      width: 15px;
      height: 15px;
      fill: none;
      stroke: currentColor;
      stroke-width: 1.8;
      stroke-linecap: round;
      stroke-linejoin: round;
    }

    &:hover {
      color: var(--color-primary);
      border-color: #90CAF9;
      background: var(--bg-container);
    }

    &.copied {
      color: var(--color-success);
      border-color: #a5d6a7;
      background: #f1f8f4;
    }
  }

  .reflexion-badge {
    margin-top: 8px;
    padding: 4px 8px;
    background: rgba(255, 152, 0, 0.1);
    border: 1px solid var(--color-warning);
    border-radius: 4px;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    color: #F57C00;

    .badge-icon {
      font-size: 14px;
    }

    .badge-text {
      font-weight: 500;
    }
  }
}

@keyframes message-pending-steering-pulse {
  0%,
  80%,
  100% {
    transform: translateY(0);
    opacity: 0.35;
  }

  40% {
    transform: translateY(-3px);
    opacity: 0.9;
  }
}

.agent-message.final {
  padding: 10px 16px;
  background: var(--bg-hover);
  border-radius: var(--radius-lg);
  border-top-left-radius: 2px;
  margin-left: 0;
  margin-right: 0;
  border: none;
  max-width: 100%;
  font-size: 14px;
  line-height: 1.6;

  .expert-system-info {
    margin-top: 12px;
    padding: 12px;
    background: var(--color-primary-bg);
    border: 1px solid var(--color-primary-bg-hover);
    border-radius: 8px;

    .expert-badge {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 8px;
      background: var(--color-primary-bg);
      border-radius: 4px;
      margin-bottom: 8px;

      .badge-icon {
        font-size: 16px;
      }

      .badge-text {
        font-size: 12px;
        font-weight: 500;
        color: var(--color-primary);
      }
    }

    .expert-list {
      margin: 8px 0;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 8px;

      .expert-label {
        font-size: 12px;
        color: var(--text-2);
        font-weight: 500;
      }

      .expert-tag {
        padding: 2px 8px;
        background: rgba(76, 175, 80, 0.1);
        border: 1px solid rgba(76, 175, 80, 0.3);
        border-radius: 12px;
        font-size: 12px;
        color: var(--color-success);
        white-space: nowrap;
      }
    }

    .conclusions, .recommendations {
      margin-top: 8px;

      h4 {
        font-size: 13px;
        margin: 0 0 6px 0;
        color: var(--text-1);
        font-weight: 600;
      }

      ul {
        margin: 0;
        padding-left: 20px;

        li {
          font-size: 12px;
          line-height: 1.6;
          color: var(--text-2);
          margin-bottom: 4px;
        }
      }
    }

    .expert-summaries {
      margin-top: 12px;

      h4 {
        font-size: 13px;
        margin: 0 0 8px 0;
        color: var(--text-1);
        font-weight: 600;
      }

      .expert-summary-item {
        margin-bottom: 10px;
        padding: 8px;
        background: rgba(255, 255, 255, 0.5);
        border: 1px solid var(--color-primary-bg-hover);
        border-radius: 6px;

        &:last-child {
          margin-bottom: 0;
        }

        .expert-summary-header {
          display: flex;
          align-items: center;
          gap: 8px;
          margin-bottom: 6px;
          padding-bottom: 6px;
          border-bottom: 1px solid var(--color-primary-bg-hover);

          .expert-summary-icon {
            font-size: 16px;
          }

          .expert-summary-name {
            font-size: 12px;
            font-weight: 600;
            color: var(--color-primary);
            flex: 1;
          }

          .expert-confidence {
            font-size: 11px;
            color: var(--color-success);
            font-weight: 500;
          }
        }

        .expert-summary-content {
          .markdown-summary {
            margin-bottom: 8px;
            padding: 8px;
            background: rgba(255, 255, 255, 0.6);
            border-radius: 4px;
            border-left: 2px solid var(--color-primary);

            // 继承MarkdownRenderer的样式，但调整字体大小
            :deep(h1) {
              font-size: 14px;
              font-weight: 600;
              color: var(--color-primary);
              margin: 0 0 8px 0;
            }

            :deep(h2) {
              font-size: 13px;
              font-weight: 600;
              color: var(--color-primary);
              margin: 10px 0 6px 0;
            }

            :deep(h3) {
              font-size: 12px;
              font-weight: 600;
              color: var(--text-1);
              margin: 8px 0 4px 0;
            }

            :deep(p) {
              font-size: 11px;
              line-height: 1.5;
              color: #444;
              margin: 4px 0;
            }

            :deep(ul), :deep(ol) {
              margin: 4px 0;
              padding-left: 16px;

              li {
                font-size: 11px;
                line-height: 1.5;
                color: #444;
                margin-bottom: 2px;
              }
            }

            :deep(table) {
              font-size: 10px;

              th, td {
                padding: 4px 6px;
              }
            }

            :deep(strong) {
              font-weight: 600;
              color: var(--text-1);
            }
          }

          .expert-summary-text {
            font-size: 12px;
            line-height: 1.6;
            color: var(--text-2);
            margin: 0 0 6px 0;
          }

          .expert-key-findings {
            background: var(--color-primary-bg);
            border-radius: 4px;
            padding: 6px 8px;
            border-left: 2px solid var(--color-primary);

            .findings-label {
              display: inline-block;
              font-size: 11px;
              font-weight: 600;
              color: var(--color-primary);
              margin-bottom: 4px;
            }

            .findings-list {
              margin: 0;
              padding-left: 16px;

              li {
                font-size: 11px;
                line-height: 1.5;
                color: var(--text-2);
                margin-bottom: 2px;

                &:last-child {
                  margin-bottom: 0;
                }
              }
            }
          }

          .report-full-content {
            .markdown-report {
              margin-bottom: 12px;
              padding: 10px;
              background: rgba(255, 255, 255, 0.8);
              border-radius: 6px;
              border-left: 3px solid var(--color-primary);

              // Markdown内容样式
              :deep(h1) {
                font-size: 16px;
                font-weight: 600;
                color: var(--color-primary);
                margin: 0 0 12px 0;
                padding-bottom: 6px;
                border-bottom: 2px solid var(--color-primary);
              }

              :deep(h2) {
                font-size: 14px;
                font-weight: 600;
                color: var(--color-primary);
                margin: 16px 0 8px 0;
              }

              :deep(h3) {
                font-size: 13px;
                font-weight: 600;
                color: var(--text-1);
                margin: 12px 0 6px 0;
              }

              :deep(p) {
                font-size: 12px;
                line-height: 1.6;
                color: #444;
                margin: 6px 0;
              }

              :deep(ul), :deep(ol) {
                margin: 8px 0;
                padding-left: 20px;

                li {
                  font-size: 12px;
                  line-height: 1.6;
                  color: #444;
                  margin-bottom: 4px;
                }
              }

              :deep(table) {
                width: 100%;
                border-collapse: collapse;
                margin: 8px 0;

                th, td {
                  font-size: 11px;
                  padding: 6px 8px;
                  border: 1px solid var(--border-3);
                  text-align: left;
                }

                th {
                  background-color: var(--bg-hover);
                  font-weight: 600;
                  color: var(--color-primary);
                }
              }

              :deep(strong) {
                font-weight: 600;
                color: var(--text-1);
              }

              :deep(em) {
                font-style: italic;
                color: var(--text-2);
              }
            }

            .report-section {
              margin-bottom: 12px;
              padding: 10px;
              background: rgba(255, 255, 255, 0.8);
              border-radius: 6px;
              border-left: 3px solid var(--color-primary);

              .section-title {
                font-size: 13px;
                font-weight: 600;
                color: var(--color-primary);
                margin: 0 0 8px 0;
              }

              .section-content {
                font-size: 12px;
                line-height: 1.6;
                color: #444;

                ul {
                  margin: 4px 0;
                  padding-left: 20px;
                  li {
                    margin-bottom: 4px;
                  }
                }

                .subsection {
                  margin-bottom: 6px;
                  .subsection-key {
                    font-weight: 500;
                    color: var(--text-2);
                    margin-right: 6px;
                  }
                  .subsection-value {
                    color: var(--text-1);
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}

// 【新增】AI回复操作栏：用时统计 + 复制按钮
.agent-message-footer {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 4px;
  min-height: 26px;
}

.agent-message.final.question-handoff-message,
.agent-message.final.question-followup-message {
  width: fit-content;
  max-width: min(100%, 860px);
  min-width: 0;
  box-sizing: border-box;
}

.question-handoff {
  display: grid;
  gap: 4px;
  overflow-wrap: anywhere;
}

.question-handoff-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-1);
}

.question-handoff-item {
  display: flex;
  gap: 6px;
  color: var(--text-2);
}

.question-handoff-index {
  flex: none;
}

.question-handoff-message .process-collapse {
  margin: 4px 0 0;
}

// 【新增】AI回复用时统计
.agent-message-duration {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--text-size-xs);
  line-height: 1;
  color: var(--text-3);
  user-select: none;
  white-space: nowrap;

  svg {
    width: 13px;
    height: 13px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.7;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
}

.agent-message-tools {
  display: flex;
  gap: 4px;
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.16s ease;
}

.message-wrapper:hover .agent-message-tools,
.message-wrapper:focus-within .agent-message-tools {
  opacity: 1;
  pointer-events: auto;
}

.agent-message-tool-button {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  border: 1px solid #d8deea;
  border-radius: 6px;
  color: #627089;
  background: rgba(255, 255, 255, 0.92);
  cursor: pointer;
  transition: color 0.16s ease, border-color 0.16s ease, background 0.16s ease;

  svg {
    width: 15px;
    height: 15px;
    fill: none;
    stroke: currentColor;
    stroke-width: 1.8;
    stroke-linecap: round;
    stroke-linejoin: round;
  }

  &:hover {
    color: #1976D2;
    border-color: #90CAF9;
    background: #fff;
  }

  &.copied {
    color: #2e7d32;
    border-color: #a5d6a7;
    background: #f1f8f4;
  }
}

.live-process-details {
  margin: 6px 0 10px 0;
  border: none;
  border-radius: 0;
  background: transparent;
  font-size: 14px;
  color: var(--text-1);

  summary {
    cursor: pointer;
    color: var(--text-1);
    font-weight: 500;
    font-size: 13px;
    user-select: none;
    padding: 9px 12px;
    border-radius: 8px;
    display: flex;
    align-items: center;
    gap: 8px;
    background: transparent;

    &:hover {
      background: transparent;
    }

    &::marker {
      display: none;
    }

    &::-webkit-details-marker {
      display: none;
    }

    &::before {
      content: '▶';
      font-size: 10px;
      transition: transform 0.2s;
    }
  }

  &[open] summary::before {
    transform: rotate(90deg);
  }
}

.task-progress-status {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  margin: 6px 0 10px;
  padding: 10px 12px;
  color: var(--text-1);
  font-size: 13px;
  line-height: 1.6;
  animation: fadeIn 0.2s;
}

.assistant-process-summary {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  margin: 2px 0 10px;
  color: var(--text-3);
  font-size: 11px;
  line-height: 1.4;
}

.thought-summary-toggle { display: inline-flex; align-items: center; gap: 7px; padding: 0; border: 0; background: transparent; color: inherit; font: inherit; }
button.thought-summary-toggle { cursor: pointer; }
.thought-summary-toggle svg { width: 13px; height: 13px; fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
.assistant-thought-content { color: var(--text-2); font-size: 12px; line-height: 1.7; white-space: pre-wrap; overflow-wrap: anywhere; margin: 0 0 12px; padding: 8px 12px; border-left: 2px solid var(--border-2, #e2e8f0); }
.assistant-thought-content > div + div { margin-top: 8px; }
.assistant-live-thoughts summary { cursor: pointer; color: var(--text-3); font-size: 12px; margin-bottom: 8px; }

.task-progress-copy {
  display: grid;
  gap: 3px;
  min-width: 0;
}

.task-progress-main {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 5px 8px;
}

.task-progress-stage {
  font-weight: 600;
}

.task-progress-elapsed {
  color: var(--text-3);
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.task-progress-tip {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 5px;
  color: var(--text-3);
  font-size: 11px;
  font-weight: 400;
}

.task-progress-tip > span:first-child {
  color: var(--primary-color, #2878ff);
  font-weight: 600;
}

.thinking-indicator {
  width: 10px;
  height: 10px;
  flex: 0 0 10px;
  border-radius: 50%;
  background: #6f7f97;
  margin-top: 6px;
  animation: thinking-indicator-pulse 1.2s ease-in-out infinite;
}

@media (prefers-reduced-motion: reduce) {
  .thinking-indicator {
    animation: none;
    opacity: 0.7;
  }
}

@keyframes thinking-indicator-pulse {
  0%, 100% {
    opacity: 0.35;
    transform: scale(0.72);
  }

  50% {
    opacity: 0.9;
    transform: scale(1);
  }
}

.live-process-content {
  padding: 4px 12px 10px;
  border-top: none;
  background: transparent;
}

.live-process-item {
  padding: 8px 0 8px 14px;
  border-top: none;
  border-left: none;

  &:first-of-type {
    border-top: none;
  }
}

.event-content {
  display: flex;
  align-items: flex-start;
  gap: 12px;

  .event-icon {
    font-size: 12px;
    font-weight: 600;
    color: #6f7f97;
    flex-shrink: 0;
    margin-top: 2px;
    min-width: 36px;
  }

  .event-text {
    flex: 1;
    line-height: 1.6;
    color: var(--text-1);

    .tool-use-main {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      font-weight: 500;
      color: var(--text-1);
    }

    .tool-use-details {
      margin-top: 8px;

      details {
        summary {
          cursor: pointer;
          color: var(--text-2);
          font-size: 12px;
          user-select: none;
          padding: 4px 8px;
          border-radius: 4px;
          display: inline-flex;
          align-items: center;
        }

        pre {
          margin-top: 8px;
          padding: 8px;
          background: var(--bg-muted);
          border: 1px solid var(--bg-muted);
          border-radius: 4px;
          font-size: 12px;
          overflow-x: auto;
        }
      }
    }

    .tool-result-summary {
      margin-top: 8px;
      padding: 8px;
      background: var(--bg-muted);
      border-radius: 4px;
      font-size: 13px;
      color: var(--text-2);
    }

  }

  &.error {
    .event-text {
      color: #C62828;
    }
  }
}

// 【新增】内联图表样式 - 使用float实现文字环绕
.inline-chart-wrapper {
  float: right;
  margin: 4px 0 8px 12px;
  clear: right;

  .inline-chart-img {
    max-width: 280px;
    max-height: 200px;
    width: auto;
    height: auto;
    border-radius: 6px;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.12);
    border: 1px solid var(--border-2);
    display: block;
  }
}

// 清除markdown段落中的浮动
.markdown-report {
  overflow: hidden;
}

// 针对图片后面的段落恢复正常的文档流
.markdown-report p {
  overflow: hidden;
  clear: both;
}

// 处理过程折叠区域样式
.process-collapse {
  margin: 10px 0 8px;
  border: none;
  border-radius: 0;
  overflow: hidden;
  color: var(--text-1);
  background: transparent;

  > summary {
    padding: 8px 12px;
    cursor: pointer;
    font-size: 13px;
    font-weight: 500;
    text-align: left;
    display: block;
    user-select: none;
    color: var(--text-2);
    background: transparent;

    &:hover {
      background: transparent;
      color: var(--color-primary);
    }
  }

  .process-content {
    padding: 4px 12px 10px;
    max-height: 400px;
    overflow-y: auto;
    border-top: none;

    .process-item {
      padding: 8px 0 8px 14px;
      border-bottom: none;
      border-left: none;

      &:last-child {
        border-bottom: none;
      }
    }

    .process-thought,
    .process-tool {
      display: flex;
      align-items: flex-start;
      gap: 8px;

      .process-label {
        font-size: 11px;
        font-weight: 600;
        color: #6f7f97;
        white-space: nowrap;
        min-width: 36px;
      }

      .process-text {
        font-size: 12px;
        color: var(--text-2);
        line-height: 1.5;
        word-break: break-word;
      }
    }

    .process-tool {
      flex-direction: column;
      gap: 6px;
    }

    .process-tool-header {
      display: flex;
      align-items: center;
      gap: 8px;
      width: 100%;
    }

    .process-tool-name {
      color: var(--text-1);
      font-size: 12px;
      font-weight: 500;
    }
  }
}

.process-status {
  display: inline-flex;
  align-items: center;
  padding: 1px 6px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 500;
  color: var(--text-2);
  background: #f2f6fb;
}

.process-details {
  width: 100%;
  margin-top: 4px;

  > summary {
    cursor: pointer;
    color: var(--text-2);
    font-size: 12px;
    user-select: none;
  }

  pre {
    max-height: 220px;
    overflow: auto;
    margin: 6px 0 0;
    padding: 8px;
    background: var(--bg-muted);
    border: 1px solid var(--bg-muted);
    border-radius: 4px;
    font-size: 12px;
    line-height: 1.5;
    white-space: pre-wrap;
    word-break: break-word;
  }
}

// 附件样式
.message-attachments {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 6px;
  max-width: 100%;
}

.message-attachment {
  display: inline-flex;
  align-items: center;
  position: relative;
  min-width: 0;
}

.attachment-image {
  width: 72px;
  height: 54px;
  border-radius: 7px;
  border: 1px solid var(--border-2);
  background: var(--bg-container);
  cursor: pointer;
  object-fit: cover;
  transition: opacity 0.16s ease, border-color 0.16s ease, transform 0.16s ease;

  &:hover {
    opacity: 0.85;
    border-color: #90CAF9;
    transform: translateY(-1px);
  }
}

.attachment-file {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  min-width: 0;
  padding: 0 9px;
  background: var(--bg-container);
  border-radius: 999px;
  border: 1px solid var(--border-2);
  max-width: 100%;
  color: #5f6f89;
}

.clickable-attachment {
  cursor: pointer;
}

.clickable-attachment:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

.attachment-file-icon {
  width: 15px;
  height: 15px;
  flex-shrink: 0;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.8;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.attachment-file-name {
  min-width: 0;
  max-width: 136px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  line-height: 1;
  color: var(--text-2);
}

@media (max-width: 768px) {
  .message-list-content {
    padding: 14px 12px;
  }

  .user-message {
    max-width: 88%;
  }

  .user-message .user-message-tools {
    position: static;
    margin-top: 6px;
    opacity: 1;
    pointer-events: auto;
    align-self: flex-end;
  }

  .agent-message-tools {
    opacity: 1;
    pointer-events: auto;
  }

  .attachment-image {
    width: 64px;
    height: 48px;
  }

  .attachment-file-name {
    max-width: 112px;
  }
}

// 图片预览模态框
.image-preview-modal {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  background: rgba(0, 0, 0, 0.85);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 9999;
  cursor: pointer;
}

.image-preview-content {
  position: relative;
  max-width: 90vw;
  max-height: 90vh;
  display: flex;
  flex-direction: column;
  align-items: center;
  cursor: default;
}

.preview-image {
  max-width: 90vw;
  max-height: 85vh;
  object-fit: contain;
  border-radius: 4px;
}

.preview-info {
  position: absolute;
  bottom: -40px;
  left: 0;
  right: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 8px 16px;
  background: rgba(0, 0, 0, 0.7);
  border-radius: 8px;
  color: white;
}

.preview-filename {
  font-size: 14px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: calc(100% - 80px);
}

.preview-download {
  border: 0;
  color: white;
  text-decoration: none;
  font-size: 14px;
  padding: 4px 12px;
  background: rgba(255, 255, 255, 0.2);
  border-radius: 4px;
  transition: background 0.2s;
  cursor: pointer;

  &:hover {
    background: rgba(255, 255, 255, 0.3);
  }
}

.preview-close {
  position: absolute;
  top: -50px;
  right: 0;
  width: 36px;
  height: 36px;
  border: none;
  background: rgba(255, 255, 255, 0.1);
  border-radius: 50%;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background 0.2s;

  &:hover {
    background: rgba(255, 255, 255, 0.2);
  }

  svg {
    width: 20px;
    height: 20px;
    color: white;
  }
}
</style>
