<template>
  <JiangsuSmartEventCenterPanel
    :key="revision"
    :initial-event-id="item.subjectId"
    :workspace-command="command"
    :show-list-actions="false"
    :review-context="item.review"
    @open-task="openTaskTab"
  />
</template>

<script setup>
// 智能事件工作台的主工作面：用事件详情视图呈现当前事件（证据分区、AI 研判与派单 / 反馈等处置）。
// 骨架按工作项重建本组件，这里只把工作项翻译成面板的定位命令。
import JiangsuSmartEventCenterPanel from './JiangsuSmartEventCenterPanel.vue'
import { useWorkbenchContext } from '@/components/workbench/useWorkbench.js'
import { useRevisionAfterDecision } from './jiangsuWorkbenchSurface.js'

const props = defineProps({ item: { type: Object, required: true } })

// initial-event-id 让面板一挂载就停在详情视图，命令负责实际加载该事件。
const command = { type: 'open_event_detail', event_id: props.item.subjectId }
const revision = useRevisionAfterDecision()

// "关联任务"的卡片：在右区页签里打开这一轮的执行详情，不离开工作台。
const wb = useWorkbenchContext()
const openTaskTab = task => wb.openTab('tasks', task)
</script>
