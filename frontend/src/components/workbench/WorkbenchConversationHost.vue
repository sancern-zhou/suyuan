<template>
  <Teleport to="body">
    <div v-if="ready" class="workbench-floating-host">
      <FloatingWindow :open="open">
        <WorkbenchConversationPanel
          ref="panel"
          :agent-mode="conversation.agentMode"
          :title="conversation.title || '对话'"
          :item-title="itemTitle"
          :work-item="workItem"
          @close="close"
        />
      </FloatingWindow>
      <form v-if="!open" ref="composer" class="workbench-composer" :style="composerPosition" @submit.prevent="submit">
        <div class="composer-heading">
          <span class="composer-handle" aria-hidden="true" title="拖动对话输入框"
            @pointerdown="startDrag" @pointermove="moveDrag"
            @lostpointercapture="finishDrag"><GripVertical :size="16" /></span>
          <div class="composer-context">
            <strong>{{ title }}</strong>
            <span :title="itemTitle">{{ itemTitle }}</span>
          </div>
          <button type="button" class="expand" aria-label="展开工作台对话" title="展开对话" @click="open = true">
            <Maximize2 :size="15" />
          </button>
        </div>
        <div class="composer-row">
          <textarea ref="input" v-model="draft" rows="1" aria-label="向智能体提问"
            placeholder="就当前工作项提问" @keydown="onInputKey" />
          <button type="submit" class="submit" :disabled="!draft.trim()" aria-label="发送提问">
            <ArrowUp :size="17" />
          </button>
        </div>
      </form>
    </div>
  </Teleport>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { surfaceFor, surfaceContext, deliverSurfaceResult } from './workbenchSurface.js'
import { ArrowUp, GripVertical, Maximize2 } from 'lucide-vue-next'
import FloatingWindow from '@/components/floating/FloatingWindow.vue'
import { clampBallPosition, dragBallPosition, isSamePosition } from '@/components/floating/floatingBall.js'
import { useReactStore } from '@/stores/reactStore.js'
import { useWorkbenchContext } from './useWorkbench.js'
import WorkbenchConversationPanel from './WorkbenchConversationPanel.vue'
import { isSendKey, resolveConversationState, supportsConversationMode, toWorkItemContext } from './workbenchConversation.js'
import { postWorkbenchViewReceipt } from '@/services/workbenchViewReceiptApi.js'

const props = defineProps({
  definition: { type: Object, required: true }
})

const wb = useWorkbenchContext()
const store = useReactStore()
const conversation = computed(() => props.definition.conversation || null)
const supported = computed(() => Boolean(conversation.value) && supportsConversationMode(store, conversation.value.agentMode))
const ready = computed(() => supported.value && Boolean(wb.currentItem))
const title = computed(() => conversation.value?.title || '对话')
const itemTitle = computed(() => wb.currentItem?.title || wb.currentItem?.subjectId || '')
const surface = surfaceFor(wb)
const workItem = computed(() => surfaceContext(toWorkItemContext(props.definition, wb.currentItem), surface.value))
// Observe each newly appended result, including commands emitted in the same tick.
function asksWorkbenchRefresh(message) {
  if (message?.type !== 'tool_result') return false
  const { result, is_error } = message.data || {}
  if (is_error || !result?.success) return false
  const data = result.data && typeof result.data === 'object' ? result.data : {}
  const command = result.ui_command || data.ui_command
  if (command?.type !== 'workbench_refresh' || !command.subject) return false
  return command.subject === wb.currentItem?.subjectId
}
watch(() => resolveConversationState(store, conversation.value?.agentMode)?.messages?.at(-1),
  message => {
    void deliverSurfaceResult(surface.value, message)
    // 场景工具已把修改持久化到当前工作项后可请求刷新队列/详情；只认当前对象，不替代服务端校验。
    if (asksWorkbenchRefresh(message)) void wb.load({ retainSelection: true })
  }, { flush: 'sync' })
// 回执只提交到当前模式的会话；服务端按登记记录校验用户、会话、运行和业务对象。
watch([surface, () => resolveConversationState(store, conversation.value?.agentMode)?.sessionId],
  ([binding, sessionId]) => {
    if (!binding) return
    binding.reportReceipt = sessionId
      ? (command, receipt) => postWorkbenchViewReceipt(sessionId, {
          request_id: command.request,
          status: receipt?.status || 'failed',
          nodes: receipt?.nodes || [],
          window: receipt?.window || null,
          note_shown: receipt?.note_shown === true,
          reason: receipt?.reason || '',
          instance: receipt?.instance || '',
          revision: receipt?.revision || 0,
          version: receipt?.version || ''
        })
      : null
  }, { immediate: true, flush: 'sync' })

const open = ref(false)
const composer = ref(null)
const input = ref(null)
const panel = ref(null)
const draft = ref('')
const readyPosition = ref({ ...wb.layout.conversationBall })
const composerPosition = computed(() => ({
  right: readyPosition.value.x + 'px',
  bottom: readyPosition.value.y + 'px'
}))
let drag = null
let observer

function viewport() {
  return { width: window.innerWidth, height: window.innerHeight,
    ballWidth: composer.value?.offsetWidth, ballHeight: composer.value?.offsetHeight }
}
function savePosition() {
  wb.setLayout({ conversationBall: { ...readyPosition.value } })
}
function clampPosition() {
  if (!composer.value) return
  const { x, y } = readyPosition.value
  const next = clampBallPosition(x, y, viewport())
  if (isSamePosition(next, readyPosition.value)) return
  readyPosition.value = next
  savePosition()
}
function startDrag(event) {
  if (event.button !== 0 || drag) return
  const { x, y } = readyPosition.value
  drag = { id: event.pointerId, x: event.clientX, y: event.clientY, right: x, bottom: y, moved: false }
  event.currentTarget.setPointerCapture(event.pointerId)
}
function moveDrag(event) {
  if (drag?.id !== event.pointerId) return
  const next = dragBallPosition(drag, event, viewport())
  if (!next) return
  drag.moved = true
  readyPosition.value = next
}
function finishDrag(event) {
  if (drag?.id !== event.pointerId) return
  if (drag.moved) savePosition()
  drag = null
}
function onInputKey(event) {
  if (!isSendKey(event)) return
  event.preventDefault()
  void submit()
}
async function submit() {
  const query = draft.value.trim()
  if (!query || open.value) return
  open.value = true
  await nextTick()
  if (!panel.value) return
  draft.value = ''
  await panel.value.sendQuery(query)
}
async function close() {
  open.value = false
  await nextTick()
  input.value?.focus()
}
function handleKeydown(event) {
  if (!event.defaultPrevented && event.key === 'Escape' && open.value) void close()
}
watch(() => wb.layout.conversationBall, value => {
  readyPosition.value = { ...value }
  clampPosition()
})
watch(composer, element => {
  observer?.disconnect()
  if (element) {
    observer?.observe(element)
    clampPosition()
  }
}, { flush: 'post' })
onMounted(() => {
  if (typeof ResizeObserver !== 'undefined') {
    observer = new ResizeObserver(clampPosition)
    if (composer.value) observer.observe(composer.value)
  }
  window.addEventListener('resize', clampPosition)
  window.addEventListener('keydown', handleKeydown)
  clampPosition()
})
onBeforeUnmount(() => {
  observer?.disconnect()
  window.removeEventListener('resize', clampPosition)
  window.removeEventListener('keydown', handleKeydown)
})
</script>

<style scoped>
.workbench-floating-host { position: fixed; inset: 0; z-index: 700; pointer-events: none; }
.workbench-composer {
  pointer-events: auto;
  position: fixed;
  box-sizing: border-box;
  width: min(340px, calc(100vw - 16px));
  padding: 10px;
  border: 1px solid var(--border-color, #dfe7ef);
  border-radius: 12px;
  background: var(--bg-container, white);
  color: var(--text-1, #163047);
  box-shadow: 0 8px 26px #18334b2b;
}
.composer-heading, .composer-row { display: flex; align-items: center; gap: 8px; }
.composer-heading { margin-bottom: 7px; }
.composer-handle { cursor: grab; touch-action: none; display: grid; place-items: center; padding: 6px 2px; }
.composer-handle:active { cursor: grabbing; }
.composer-context { flex: 1; min-width: 0; display: flex; align-items: baseline; gap: 8px; font-size: 13px; }
.composer-context strong { flex: none; }
.composer-context span { color: var(--text-2, #526577); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.composer-row textarea {
  flex: 1;
  min-width: 0;
  padding: 7px 8px;
  resize: none;
  border: 1px solid var(--border-color, #dfe7ef);
  border-radius: 7px;
  color: inherit;
  background: var(--bg-hover, #f5f8fb);
  font: inherit;
}
.composer-heading button, .composer-row button { display: grid; place-items: center; border: 0; border-radius: 7px; cursor: pointer; }
.expand { background: transparent; color: inherit; padding: 5px; }
.submit { background: #176a65; color: white; width: 32px; height: 32px; }
.submit:disabled { opacity: .45; cursor: default; }
</style>
