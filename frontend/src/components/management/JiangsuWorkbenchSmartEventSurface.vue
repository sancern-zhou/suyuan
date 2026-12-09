<template>
  <JiangsuSmartEventWorkbenchPanel
    :key="revision"
    :initial-event-id="item.subjectId"
    :workspace-command="command"
    :show-list-actions="false"
    :review-context="item.review"
  />
</template>

<script setup>
// 智能事件工作台的主工作面：时间线版事件面板（JiangsuSmartEventWorkbenchPanel，仍在开发）。
// 研判中心与任务调度中心「查看详情」继续使用原版 JiangsuSmartEventCenterPanel，两版并存。
// 骨架按工作项重建本组件，这里只把工作项翻译成面板的定位命令。
import JiangsuSmartEventWorkbenchPanel from './JiangsuSmartEventWorkbenchPanel.vue'
import { useRevisionAfterDecision } from './jiangsuWorkbenchSurface.js'

const props = defineProps({ item: { type: Object, required: true } })

// initial-event-id 让面板一挂载就停在详情视图，命令负责实际加载该事件。
const command = { type: 'open_event_detail', event_id: props.item.subjectId }
const revision = useRevisionAfterDecision()
</script>
