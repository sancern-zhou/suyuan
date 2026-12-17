<template>
  <section class="floating-conversation" :aria-label="title">
    <header class="floating-header">
      <div class="floating-title">
        <span class="status-dot" :class="{ running: state.isAnalyzing }"></span>
        <div class="floating-titles">
          <strong>{{ title }}</strong>
          <span v-if="subtitle" class="floating-subtitle" :title="subtitle">{{ subtitle }}</span>
        </div>
      </div>
      <div class="header-actions">
        <button type="button" title="新建对话" aria-label="新建对话" @click="$emit('new-conversation')"><Plus :size="18" /></button>
        <button v-if="expandable" type="button" title="展开主工作区" aria-label="展开主工作区" @click="$emit('expand')"><Maximize2 :size="17" /></button>
        <button type="button" title="收起（Esc）" aria-label="收起对话" @click="$emit('close')"><ChevronDown :size="19" /></button>
      </div>
    </header>
    <div v-if="error" class="floating-error" role="alert">{{ error }}<button type="button" @click="error = ''">知道了</button></div>
    <div v-if="state.backgroundDelegation" class="delegation-banner" :class="state.backgroundDelegation.phase">
      {{ state.backgroundDelegation.phase === 'completed' ? '后台任务已完成' : '后台任务运行中，可直接追问进展' }}
    </div>
    <div v-if="notice" class="floating-notice" role="status">{{ notice }}</div>
    <!-- 空会话：给了 emptyText 就显示它（如工作台按当前对象引导提问），否则由消息列表显示该智能体的欢迎块 -->
    <p v-if="emptyText && !hasConversation" class="floating-empty">{{ emptyText }}</p>
    <ReActMessageList
      v-else
      :messages="state.messages || []"
      :todos="state.todos"
      :is-analyzing="!!state.isAnalyzing"
      :show-reflexion="!!state.showReflexion"
      :reflexion-count="state.reflexionCount || 0"
      :use-markdown="true"
      :agent-mode="agentMode"
      :session-id="state.sessionId || ''"
      :has-more-messages="!!state.pagination?.hasMoreMessages"
      :total-message-count="state.pagination?.totalMessageCount || 0"
      :loading-more="!!state.pagination?.loadingMore"
      :hide-welcome="Boolean(emptyText)"
      @load-more="store.loadMoreMessages(state)"
      @preview-message-attachment="payload => $emit('preview-attachment', payload)"
    />
    <div v-if="!policy.readOnly && quickPrompts.length && !state.isAnalyzing && !hasConversation" class="floating-quick-prompts" aria-label="快捷提问">
      <button v-for="prompt in quickPrompts" :key="prompt.label" type="button" :title="prompt.prompt" @click="send({ query: prompt.prompt })">{{ prompt.label }}</button>
    </div>
    <div v-if="policy.readOnly" class="read-only-notice">{{ policy.notice }}</div>
    <AgentInteractionDialog
      :interaction="state.pendingInteraction"
      :resolving="interactionResolving"
      @resolve="resolveInteraction"
      @close="resolveInteraction({ decision: 'reject' })"
    />
    <InputBox
      v-model="state.currentMessage"
      :session-id="state.sessionId || ''"
      :disabled="policy.readOnly"
      :is-analyzing="!!state.isAnalyzing"
      :pending-steering-inputs="state.pendingSteeringInputs || []"
      :pending-queue="state.pendingUserInputs || []"
      :queue-paused="state.queuePaused === true"
      :queue-pause-reason="state.queuePauseReason || ''"
      :background-runs="state.backgroundDelegation?.runs || []"
      :hide-quick-prompts="hasConversation"
      :agent-mode="agentMode"
      :placeholder="inputPlaceholder"
      @send="send"
      @pause="store.pauseAnalysis(state)"
      @queue-move="({ clientMessageId, beforeClientMessageId }) => store.moveQueuedInput(clientMessageId, beforeClientMessageId, state)"
      @queue-remove="clientMessageId => store.removeQueuedInput(clientMessageId, state)"
      @queue-send-now="clientMessageId => store.sendQueuedInputNow(clientMessageId, state)"
      @queue-edit="({ clientMessageId, text }) => store.editQueuedInput(clientMessageId, text, state)"
      @queue-resume="store.resumeQueue(state)"
    />
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ChevronDown, Maximize2, Plus } from 'lucide-vue-next'
import ReActMessageList from '@/components/ReActMessageList.vue'
import InputBox from '@/components/InputBox.vue'
import AgentInteractionDialog from '@/components/reactAnalysis/dialogs/AgentInteractionDialog.vue'
import { restoredConversationPolicy } from '@/components/socialHistoryReadOnly.js'
import { useReactStore } from '@/stores/reactStore.js'

// 浮窗对话的公共呈现：助手浮窗与工作台对话浮窗共用这一个组件、这一份样式。
// 持有方决定跟哪份会话状态对话、发送时带什么上下文（send）；消息列表、输入框、排队、
// 待答交互与只读提示都在这里统一处理。
const props = defineProps({
  state: { type: Object, required: true },
  agentMode: { type: String, required: true },
  title: { type: String, required: true },
  // 标题下的当前对象（如工作台的工作项），只用于展示
  subtitle: { type: String, default: '' },
  emptyText: { type: String, default: '' },
  // 需要在浮窗里可见的提示（如排队目标已变化）
  notice: { type: String, default: '' },
  send: { type: Function, required: true },
  quickPrompts: { type: Array, default: () => [] },
  inputPlaceholder: { type: String, default: '输入您的问题' },
  // 没有路由器时（端到端测试直接挂载骨架）没有可以展开到的对话区，不提供这个入口
  expandable: { type: Boolean, default: true }
})
const emit = defineEmits(['close', 'expand', 'new-conversation', 'preview-attachment'])

const store = useReactStore()
const error = ref('')
const interactionResolving = ref(false)
const policy = computed(() => restoredConversationPolicy(props.state?.conversationAccess || {}))
const hasConversation = computed(() => Boolean(props.state?.messages?.length || props.state?.todos?.length))

// 发送失败要在浮窗里说出来：输入框、快捷提问与持有方转来的提交（如悬浮输入框）都走这里。
async function send(payload) {
  error.value = ''
  try { await props.send(payload) }
  catch (failure) { error.value = failure?.message || '发送失败，请稍后重试' }
}
defineExpose({ send })

async function resolveInteraction(resolution) {
  if (interactionResolving.value) return
  interactionResolving.value = true
  try {
    // resolve 必须作用于浮窗对话的那份状态：全局 currentMode 可能停在别的模式
    // （浮窗不切换全局模式），缺省的 currentState 里没有这份待答交互。
    await store.resolvePendingInteraction({ ...resolution, targetState: props.state })
  } catch (failure) { error.value = failure?.message || '操作失败' }
  finally { interactionResolving.value = false }
}
</script>

<style scoped>
.floating-conversation { position: relative; display: flex; flex-direction: column; height: 100%; min-height: 0; background: var(--bg-container, #fff); color: var(--text-primary, #1f2d3d); overflow: hidden; }
.floating-header { display: flex; align-items: center; justify-content: space-between; padding: 8px 10px 8px 14px; border-bottom: 1px solid var(--border-color, #e4eaf0); flex-shrink: 0; }
.floating-title { display: flex; align-items: center; gap: 8px; min-width: 0; } .floating-title strong { font-size: 15px; }
.floating-titles { display: grid; min-width: 0; gap: 1px; overflow: hidden; }
.floating-subtitle { overflow: hidden; color: var(--text-3, #999); font-size: 12px; text-overflow: ellipsis; white-space: nowrap; }
.status-dot { width: 9px; height: 9px; border-radius: 50%; background: #36a778; box-shadow: 0 0 0 4px #36a77815; flex-shrink: 0; } .status-dot.running { background: #4386e8; animation: pulse 1.4s infinite; }
.header-actions { display: flex; gap: 2px; } button { font: inherit; } .header-actions button { position: relative; border: 0; background: transparent; color: inherit; padding: 6px; cursor: pointer; border-radius: 6px; display: flex; } .header-actions button:hover { background: var(--bg-hover, #f0f4f8); }
.delegation-banner { padding: 6px 14px; font-size: 12px; background: #edf5ff; color: #34638d; flex-shrink: 0; } .delegation-banner.completed { background: #eaf7f0; color: #26754d; }
.floating-quick-prompts { display: flex; flex-wrap: wrap; gap: 6px; padding: 6px 10px 0; flex-shrink: 0; }
.floating-quick-prompts button { padding: 5px 10px; border: 1px solid var(--border-color, #dfe7ef); border-radius: 999px; background: var(--bg-container, #fff); color: var(--text-secondary, #5a6b7d); font-size: 12px; cursor: pointer; }
.floating-quick-prompts button:hover { border-color: #4386e8; color: #2a5da8; }
.floating-conversation :deep(.message-viewport) { min-height: 0; flex: 1; }
.floating-conversation :deep(.message-list-content) { padding: 12px 10px; }
.floating-conversation :deep(.agent-message.final) { background: transparent; padding: 2px 2px; }
.floating-conversation :deep(.welcome-message) { padding: 14px 6px; } .floating-conversation :deep(.welcome-message h2) { font-size: 18px; } .floating-conversation :deep(.welcome-capabilities) { display: none; }
.floating-conversation :deep(.input-area) { padding: 6px 8px 8px; }
.floating-conversation :deep(.input-wrapper) { flex-direction: row; align-items: flex-end; gap: 4px; }
.floating-conversation :deep(.input-field) { flex: 1; min-width: 0; min-height: 40px; max-height: 110px; padding: 10px 4px 10px 12px; font-size: 14px; }
.floating-conversation :deep(.input-footer) { min-height: 40px; align-items: flex-end; padding: 2px 2px 4px 0; border-top: none; }
.floating-conversation :deep(.action-group) { padding: 2px; }
.floating-conversation :deep(.pending-steering-indicator) { position: absolute; top: -22px; left: 10px; padding: 0; }
.floating-conversation :deep(.input-box), .floating-conversation :deep(.input-area) { flex-shrink: 0; }
.floating-error { padding: 6px 14px; background: #fff0f0; color: #b73838; font-size: 12px; display: flex; justify-content: space-between; gap: 8px; } .floating-error button { border: 0; color: inherit; background: transparent; cursor: pointer; }
.floating-notice, .read-only-notice { font-size: 12px; padding: 6px 14px; color: #78612c; background: #fff9e7; flex-shrink: 0; }
.floating-empty { flex: 1; display: grid; place-content: center; margin: 0; padding: 18px 14px; color: var(--text-secondary, #5a6b7d); font-size: 13px; line-height: 1.7; text-align: center; }
@keyframes pulse { 50% { opacity: .45; } }
</style>
