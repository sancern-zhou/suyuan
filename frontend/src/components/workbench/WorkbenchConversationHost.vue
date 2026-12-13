<template>
  <Teleport to="body">
    <div v-if="ready" class="workbench-floating-host">
      <FloatingWindow :open="open">
        <WorkbenchConversationPanel
          :agent-mode="conversation.agentMode"
          :title="conversation.title || '对话'"
          :item-title="itemTitle"
          :work-item="workItem"
          @close="close"
        />
      </FloatingWindow>
      <FloatingBall
        v-if="!open"
        ref="ballRef"
        :position="ballPosition"
        label="对话"
        :title="ballTitle"
        :running="running"
        @update:position="ballPosition = $event"
        @moved="saveBallPosition"
        @activate="openPanel"
      />
    </div>
  </Teleport>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { surfaceFor, surfaceContext, deliverSurfaceResult } from './workbenchSurface.js'
import FloatingBall from '@/components/floating/FloatingBall.vue'
import FloatingWindow from '@/components/floating/FloatingWindow.vue'
import { clampBallPosition, isSamePosition } from '@/components/floating/floatingBall.js'
import { useReactStore } from '@/stores/reactStore.js'
import { useWorkbenchContext } from './useWorkbench.js'
import WorkbenchConversationPanel from './WorkbenchConversationPanel.vue'
import { resolveConversationState, supportsConversationMode, toWorkItemContext } from './workbenchConversation.js'

// 工作台自己的对话浮球与浮窗：场景在定义里声明 conversation 后出现，有当前工作项时才显示。
// 传送到 body 下，免得布局壳里某个祖先的变换把固定定位带走；层级低于助手浮窗，两者并存时助手在上。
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
watch(() => resolveConversationState(store, conversation.value?.agentMode)?.messages?.at(-1),
  message => deliverSurfaceResult(surface.value, message), { flush: 'sync' })

const open = ref(false)
const ballRef = ref(null)
const ballTitle = computed(() => `打开${title.value}对话（可拖动）`)
const running = computed(() => Boolean(resolveConversationState(store, conversation.value?.agentMode)?.isAnalyzing))

// 拖动过程中只改本地位置，松手（moved）才写回布局并持久化，与助手浮球一致。
const ballPosition = ref({ ...wb.layout.conversationBall })
watch(() => wb.layout.conversationBall, value => { ballPosition.value = { ...value } })
function saveBallPosition() {
  wb.setLayout({ conversationBall: { ...ballPosition.value } })
}
function openPanel() {
  open.value = true
}
function close() {
  open.value = false
}
function handleKeydown(event) {
  if (event.key === 'Escape' && open.value) {
    close()
    ballRef.value?.$el?.focus()
  }
}

onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
  // 记忆的位置可能落在更小的视口之外（换了屏幕、缩放变了），进来时先夹回可见范围。
  const next = clampBallPosition(ballPosition.value.x, ballPosition.value.y)
  if (!isSamePosition(next, ballPosition.value)) {
    ballPosition.value = next
    saveBallPosition()
  }
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
})
</script>

<style scoped>
.workbench-floating-host { position: fixed; inset: 0; z-index: 700; pointer-events: none; }
</style>
