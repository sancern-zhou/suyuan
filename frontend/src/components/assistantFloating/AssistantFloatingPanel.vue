<template>
  <FloatingConversationPanel
    :state="state"
    agent-mode="assistant"
    :title="assistantName"
    :send="send"
    :quick-prompts="quickPrompts"
    input-placeholder="描述要分析的监测数据或要处理的运维问题"
    @new-conversation="floating.newConversation()"
    @expand="openWorkspace"
    @preview-attachment="preview"
    @close="emit('close')"
  />
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import FloatingConversationPanel from '@/components/floating/FloatingConversationPanel.vue'
import { projectConfig } from '@/config/projectConfig.js'
import { getCoordinatorQuickPrompts } from '@/api/coordinatorConfig.js'
import { useReactStore } from '@/stores/reactStore.js'
import { useAssistantFloatingStore } from '@/stores/assistantFloating.js'
import { useConversationActions } from '@/composables/reactAnalysis/useConversationActions.js'
import { buildAssistantPageContext } from '@/services/assistantPageContext.js'

// 助手浮窗：呈现交给公共的浮窗对话组件（与工作台对话浮窗同一个组件、同一份样式），
// 这里只决定跟助手会话对话、发送时带上页面上下文，以及常用问题。
const emit = defineEmits(['close', 'open-workspace'])
const store = useReactStore()
const floating = useAssistantFloatingStore()
const route = useRoute()
const { handleSend } = useConversationActions(store, {
  getState: () => floating.state,
  preserveCurrentMode: true,
  onSettled: () => floating.refresh()
})
const state = computed(() => floating.state)
// 助手是面向环境监测分析和运维管理的智能体，不再有可配置的人设名。
const assistantName = '环境监测与运维智能体'
// 常用问题：运行时配置优先（管理端可配、无需重建），失败回落项目内置配置。
const runtimeQuickPrompts = ref(null)
const quickPrompts = computed(() => Array.isArray(runtimeQuickPrompts.value)
  ? runtimeQuickPrompts.value
  : (Array.isArray(projectConfig.coordinator?.quickPrompts) ? projectConfig.coordinator.quickPrompts : []))

onMounted(() => {
  getCoordinatorQuickPrompts().then(data => {
    const items = Array.isArray(data?.items) ? data.items : []
    runtimeQuickPrompts.value = items.filter(item => item?.label && item?.prompt)
  }).catch(() => { runtimeQuickPrompts.value = null })
})

function send(payload) {
  return handleSend({ ...payload, agentMode: 'assistant', pageContext: buildAssistantPageContext(route) })
}
function openWorkspace() { emit('open-workspace', state.value.sessionId) }
function preview(payload) { emit('open-workspace', payload.sessionId, payload) }
</script>
