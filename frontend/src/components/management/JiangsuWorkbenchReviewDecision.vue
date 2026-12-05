<template>
  <div class="wb-review-decision">
    <TaskReviewPanel :review-id="item.reviewId" compact @updated="emit('decided', $event)" />
  </div>
</template>

<script setup>
// 工作台决策栏：复用审核卡片的紧凑模式，只保留"人工处理"表单。
// 审核标题、AI 结论、依据与证据都在上方主工作面，这里不再重复一遍。
import TaskReviewPanel from '@/components/reviews/TaskReviewPanel.vue'

defineProps({ item: { type: Object, required: true } })
const emit = defineEmits(['decided'])
</script>

<style scoped>
/* 以下类名属于 TaskReviewPanel 的内部结构。P1 拆出独立的决策栏组件后，这段样式随之移除。 */
.wb-review-decision :deep(.task-review-panel) {
  padding: 12px 16px;
  background: transparent;
}

.wb-review-decision :deep(.review-header),
.wb-review-decision :deep(.review-reference),
.wb-review-decision :deep(.lean-hint),
.wb-review-decision :deep(.review-section:not(.human-record)) {
  display: none;
}

.wb-review-decision :deep(form) {
  margin-top: 0;
  padding: 0;
  border: 0;
  background: transparent;
}

.wb-review-decision :deep(footer) {
  margin-top: 10px;
  padding-top: 0;
  border-top: 0;
}
</style>
