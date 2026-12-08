<template>
  <div class="wb-review-decision">
    <TaskReviewPanel :review-id="item.reviewId" compact @updated="emit('decided', $event)" />
  </div>
</template>

<script setup>
// 工作台决策栏：复用审核卡片的数据、版本校验与提交逻辑，只调整工作台内的信息层级。
import TaskReviewPanel from '@/components/reviews/TaskReviewPanel.vue'

defineProps({ item: { type: Object, required: true } })
const emit = defineEmits(['decided'])
</script>

<style scoped>
.wb-review-decision { width: 100%; min-height: 0; }
.wb-review-decision :deep(.task-review-panel) {
  display: flex;
  width: 100%;
  height: auto;
  min-height: 0;
  max-height: min(340px, 46vh);
  box-sizing: border-box;
  flex-direction: column;
  overflow: hidden;
  padding: 12px 16px;
  background: var(--bg-container);
  font-size: 13px;
}

.wb-review-decision :deep(.review-header),
.wb-review-decision :deep(.review-reference),
.wb-review-decision :deep(.lean-hint),
.wb-review-decision :deep(.review-section:not(.human-record):not(.data-impact-section)) {
  display: none;
}

.wb-review-decision :deep([role="alert"]) {
  margin-bottom: 8px;
  padding: 7px 10px;
  font-size: 12px;
}

.wb-review-decision :deep(.data-impact-section) {
  flex: none;
  min-height: 34px;
  box-sizing: border-box;
  margin: 0 0 10px;
  padding: 0;
  border: 1px solid #e2e8f0;
  border-radius: 6px;
  background: #f8fafc;
}
.wb-review-decision :deep(.data-impact-section[open]) {
  flex: 1 1 auto;
  min-height: 80px;
  overflow: auto;
}
.wb-review-decision :deep(.data-impact-section > summary) {
  position: sticky;
  top: 0;
  z-index: 1;
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 34px;
  background: #f8fafc;
  padding: 6px 10px;
  color: #334155;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  list-style-position: inside;
}
.wb-review-decision :deep(.data-impact-section > summary small) {
  overflow: hidden;
  margin-left: auto;
  color: #64748b;
  font-weight: 400;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.wb-review-decision :deep(.data-impact-section fieldset) { margin: 0 10px 10px; padding: 10px 12px; }
.wb-review-decision :deep(.data-impact-section label) { margin: 8px 0; font-size: 12px; }
.wb-review-decision :deep(.data-impact-section input),
.wb-review-decision :deep(.data-impact-section select) { padding: 6px 9px; }
.wb-review-decision :deep(.data-impact-section p) { margin: 8px 0 0; color: #64748b; font-size: 12px; }

.wb-review-decision :deep(form) {
  display: grid;
  flex: none;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: end;
  gap: 7px 16px;
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
}
.wb-review-decision :deep(form h3) { display: none; }
.wb-review-decision :deep(form > label:first-of-type) {
  grid-column: 1;
  margin: 0;
  color: #475569;
  font-size: 12px;
  font-weight: 500;
}
.wb-review-decision :deep(form > label:first-of-type textarea) {
  min-height: 42px;
  height: 42px;
  max-height: 84px;
  margin-top: 5px;
  padding: 7px 10px;
  border-color: #cbd5e1;
  font-size: 13px;
  line-height: 20px;
  resize: vertical;
}
.wb-review-decision :deep(form > .interval-confirmation) {
  display: flex;
  grid-column: 1;
  align-items: center;
  gap: 6px;
  margin: 0;
  color: #ad6800;
  font-size: 12px;
  font-weight: 400;
}
.wb-review-decision :deep(form > .interval-confirmation input) { margin: 0; }
.wb-review-decision :deep(footer) {
  display: flex;
  grid-column: 2;
  grid-row: 1 / span 2;
  align-self: end;
  align-items: center;
  gap: 8px;
  margin: 0;
  padding: 0;
  border: 0;
  background: var(--bg-container);
}
.wb-review-decision :deep(footer button) {
  min-width: 96px;
  height: 36px;
  box-sizing: border-box;
  margin: 0;
  padding: 0 14px;
  border-radius: 6px;
  font-size: 13px;
  font-weight: 500;
}
.wb-review-decision :deep(footer .confirm-button) {
  order: 2;
  border-color: #1677ff;
  background: #1677ff;
  color: #fff;
}
.wb-review-decision :deep(footer .confirm-button:hover:not(:disabled)) { border-color: #0958d9; background: #0958d9; }
.wb-review-decision :deep(footer .reject-button) {
  order: 1;
  border-color: #ffccc7;
  background: #fff;
  color: #cf1322;
}
.wb-review-decision :deep(footer .reject-button:hover:not(:disabled)) { border-color: #ffa39e; background: #fff1f0; }
.wb-review-decision :deep(.human-record) { margin: 0; }

@media (max-width: 900px) {
  .wb-review-decision :deep(form) { grid-template-columns: 1fr; }
  .wb-review-decision :deep(footer) { grid-column: 1; grid-row: auto; justify-content: flex-end; }
}
</style>
