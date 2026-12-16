<template>
  <FloatingConversationPanel
    ref="conversation"
    :state="state"
    :agent-mode="agentMode"
    :title="title"
    :subtitle="itemTitle"
    :empty-text="emptyText"
    :notice="notice"
    :send="send"
    :expandable="canExpand"
    input-placeholder="就当前工作项提问"
    @new-conversation="newConversation"
    @expand="expand"
    @preview-attachment="expand"
    @close="$emit('close')"
  />
</template>

<script setup>
import { computed, getCurrentInstance, ref, watch } from 'vue'
import FloatingConversationPanel from '@/components/floating/FloatingConversationPanel.vue'
import { useReactStore } from '@/stores/reactStore.js'
import { useSessionResourceStore } from '@/stores/sessionResourceStore.js'
import { useConversationActions } from '@/composables/reactAnalysis/useConversationActions.js'
import { prepareConversationState, resolveConversationState } from './workbenchConversation.js'

// 工作台对话浮窗：呈现直接复用助手浮窗（公共的浮窗对话组件），这里只决定跟场景声明的
// 那个智能体对话、每条消息带上当前工作项（workItem，由宿主算好传入），以及展开到对话区。
// 对话跨工作项延续；会话是该模式的当前会话（与助手浮窗同一机制）。
const props = defineProps({
  agentMode: { type: String, required: true },
  title: { type: String, default: '对话' },
  // 当前工作项的标题，只用于展示。
  itemTitle: { type: String, default: '' },
  workItem: { type: Object, default: null }
})
const emit = defineEmits(['close'])

const store = useReactStore()
const resources = useSessionResourceStore()
prepareConversationState(store, props.agentMode)
const state = computed(() => resolveConversationState(store, props.agentMode))
const { handleSend } = useConversationActions(store, {
  getState: () => state.value,
  preserveCurrentMode: true,
  onSettled: () => { void refreshResources() }
})
const conversation = ref(null)
const emptyText = '可以直接提问，例如：这个事件的研判结论是怎么得出的？依据是哪些？'
// 目标失效导致队列暂停：浮窗内必须可见，不能只留在内部状态里。
const notice = computed(() => (
  state.value?.queuePaused && state.value?.queuePausedReason === 'work_item_changed'
    ? '目标工作项或审核版本已变化，排队消息已暂停；请核对当前对象后重新确认。'
    : ''
))
// 没有路由器时（端到端测试直接挂载骨架）没有可以展开到的对话区，不提供这个入口。
const router = getCurrentInstance()?.appContext.config.globalProperties.$router
const canExpand = computed(() => Boolean(router && state.value?.sessionId))

// 消息里的内联图表按会话资源目录解析：换会话或一轮回答结束后同步一次目录。
// 目录取不到只影响内联图表的显示，对话本身照常进行。
async function refreshResources() {
  const sessionId = state.value?.sessionId
  if (!sessionId) return
  try { await resources.loadCatalog(sessionId) }
  catch (failure) { console.warn('[workbench-conversation] 会话资源读取失败:', failure) }
}

function send(payload) {
  return handleSend({ ...payload, agentMode: props.agentMode, workItem: props.workItem })
}
// 悬浮输入框的提交走浮窗同一个发送入口，失败提示显示在浮窗里。
function sendQuery(query) { return conversation.value?.send({ query }) }
function newConversation() { store.resetModeConversation(props.agentMode) }
// 展开到对话区；带附件时在该会话里直接预览这份资源。
async function expand(payload) {
  if (!canExpand.value) return
  emit('close')
  const sessionId = payload?.sessionId || state.value.sessionId
  const query = payload?.resourceId ? { preview_resource: payload.resourceId, workspace: 'full' } : { workspace: 'full' }
  await router.push({ name: 'session', params: { id: sessionId }, query })
}

defineExpose({ sendQuery })
watch(() => state.value?.sessionId, () => { void refreshResources() }, { immediate: true })
// 把当前工作项登记到该模式的会话状态：队列出队/立即发送前用它核验提交时的目标。
// 会话对象可能在首轮 start 事件后切换（新 sessionId → 新状态），必须随状态一起同步。
watch([() => state.value, () => props.workItem], ([current, value]) => {
  if (current) current.workbenchWorkItem = value
}, { immediate: true, flush: 'sync' })
</script>
