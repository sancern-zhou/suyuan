<template>
  <div v-if="floating.enabled" class="assistant-floating-host" :class="{ 'is-yielded': yielded }">
    <FloatingWindow :open="floating.open">
      <AssistantFloatingPanel @close="floating.closePanel()" @open-workspace="openWorkspace" />
    </FloatingWindow>
    <FloatingBall
      v-if="!floating.open"
      :position="floating.position"
      :label="assistantName"
      :title="ballTitle"
      :running="!!floating.state?.isAnalyzing"
      @update:position="floating.position = $event"
      @moved="floating.savePosition(floating.position)"
      @activate="floating.openPanel()"
    >
      <template #badge>
        <span v-if="floating.unread" class="ball-badge">{{ floating.unread > 99 ? '99+' : floating.unread }}</span>
        <span v-else-if="floating.notificationUnread" class="notification-dot"></span>
      </template>
    </FloatingBall>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import FloatingBall from '@/components/floating/FloatingBall.vue'
import FloatingWindow from '@/components/floating/FloatingWindow.vue'
import { useAssistantFloatingStore } from '@/stores/assistantFloating.js'
import AssistantFloatingPanel from './AssistantFloatingPanel.vue'
import { FLOATING_YIELD_SELECTOR, findFloatingYieldMarker } from './assistantFloatingPolicy.js'

// 助手是面向环境监测分析和运维管理的智能体，不使用可配置人设名。
const assistantName = '智能体'
const ballTitle = `打开${assistantName}（可拖动）`
const floating = useAssistantFloatingStore()
const router = useRouter()
watch(() => floating.visible, value => { if (!value) floating.closePanel() })
async function openWorkspace(sessionId, attachment = null) {
  floating.closePanel()
  if (sessionId) await router.push({ name: 'session', params: { id: sessionId }, query: attachment ? { preview_resource: attachment.resourceId, workspace: 'full' } : { workspace: 'full' } })
  else await router.push({ name: 'analysis', query: { assistant: '1', workspace: 'full' } })
}
function handleKeydown(event) {
  if (event.key === 'Escape' && floating.open) floating.closePanel()
}
// 让位界面（data-workbench-active）在屏时整个宿主隐藏，与 App.vue 的 :has 规则同一判定；
// 那条规则在 Chrome 105 以前的内核不生效，这里按 DOM 变更维护，旧内核同样让位。
const yielded = ref(false)
let yieldMarker = null
let yieldObserver = null
onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
  yieldMarker = document.querySelector(FLOATING_YIELD_SELECTOR)
  yielded.value = Boolean(yieldMarker)
  yieldObserver = new MutationObserver(records => {
    yieldMarker = findFloatingYieldMarker(records, yieldMarker)
    yielded.value = Boolean(yieldMarker)
  })
  yieldObserver.observe(document.body, { childList: true, subtree: true })
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  yieldObserver?.disconnect()
})
</script>

<style scoped>
.assistant-floating-host { position: fixed; inset: 0; z-index: 800; pointer-events: none; }
.assistant-floating-host.is-yielded { display: none; }
.ball-badge { position: absolute; top: -4px; right: -5px; min-width: 20px; height: 20px; box-sizing: border-box; border: 2px solid white; background: #e45555; border-radius: 11px; padding: 0 4px; font-size: 10px; line-height: 16px; } .notification-dot { position: absolute; width: 11px; height: 11px; border-radius: 50%; border: 2px solid white; background: #e45555; top: 1px; right: 2px; }
</style>
