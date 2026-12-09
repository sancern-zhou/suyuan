<template>
  <JiangsuWorkOrderReviewCenterPanel
    :key="revision"
    :workspace-command="command"
    :show-list-actions="false"
    :archived-review-id="item.review?.status === 'archived' ? item.reviewId : ''"
  />
</template>

<script setup>
// 故障工单审核工作台的主工作面：用证据包的详情视图呈现当前工单。
// 骨架按工作项重建本组件，这里只把工作项翻译成面板的定位命令。
import JiangsuWorkOrderReviewCenterPanel from './JiangsuWorkOrderReviewCenterPanel.vue'
import { WORK_ORDER_REVIEW_COMMANDS } from '@/services/jiangsuWorkOrderReviewWorkspace.js'
import { useRevisionAfterDecision } from './jiangsuWorkbenchSurface.js'

const props = defineProps({ item: { type: Object, required: true } })

const command = { type: WORK_ORDER_REVIEW_COMMANDS.OPEN, working_order_code: props.item.subjectId }
const revision = useRevisionAfterDecision()
</script>
