<template>
  <JiangsuSmartEventReviewPanel :event-id="item.subjectId" :item="item" />
</template>

<script setup>
// 智能事件研判工作台的主工作面：左栏事件档案、右栏「事件脉络」时序图（与故障工单工作台同一版式）。
// 骨架按工作项重建本组件，这里只把工作项翻译成面板的事件定位参数。
import { bindEventConversation } from './jiangsuEventConversation.js'
import { watch } from 'vue'
import { useReactStore } from '@/stores/reactStore.js'
import JiangsuSmartEventReviewPanel from './JiangsuSmartEventReviewPanel.vue'

const props = defineProps({ item: { type: Object, required: true } })
const store = useReactStore()
watch(() => props.item.subjectId, subject => {
  bindEventConversation(store, subject)
}, { immediate: true, flush: 'sync' })
</script>
