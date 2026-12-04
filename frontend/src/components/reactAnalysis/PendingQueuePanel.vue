<template>
  <div
    v-if="items.length > 0"
    class="pending-queue-panel"
    data-testid="pending-queue-panel"
    :data-queue-count="items.length"
    :data-queue-paused="paused ? 'true' : 'false'"
  >
    <!-- 暂停提示条：用户中断或响应出错时出现，可手动继续 -->
    <div v-if="paused" class="queue-paused-bar" role="status">
      <span class="queue-paused-text">{{ pausedText }}</span>
      <button
        type="button"
        class="queue-paused-resume"
        title="继续按顺序自动发送队列中的内容"
        @click="$emit('resume')"
      >继续</button>
    </div>

    <div class="queue-panel-header">
      <span class="queue-panel-title">待发送消息（{{ items.length }}）</span>
      <span class="queue-panel-hint">拖拽排序</span>
    </div>

    <ul class="queue-list">
      <li
        v-for="(item, index) in items"
        :key="item.clientMessageId"
        class="queue-item"
        :class="{ dragging: dragIndex === index, 'drop-target': dropIndex === index }"
        :data-queue-item-id="item.clientMessageId"
        :data-index="index"
        draggable="true"
        @dragstart="handleDragStart(index, $event)"
        @dragover.prevent="handleDragOver(index)"
        @dragend="handleDragEnd"
        @drop.prevent="handleDrop(index)"
      >
        <span class="queue-drag-handle" aria-hidden="true" title="拖拽排序">
          <svg viewBox="0 0 24 24"><path d="M9 6h.01M9 12h.01M9 18h.01M15 6h.01M15 12h.01M15 18h.01" /></svg>
        </span>

        <span class="queue-item-text" :title="item.query">{{ displayText(item) }}</span>

        <span v-if="attachmentCount(item) > 0" class="queue-item-attachments">
          {{ attachmentCount(item) }} 个附件
        </span>

        <span class="queue-item-actions">
          <button
            type="button"
            class="queue-action queue-action-now"
            :title="sendNowTitle"
            @click="$emit('send-now', item.clientMessageId)"
          >立发</button>
          <button
            type="button"
            class="queue-action"
            title="编辑这条待发送消息"
            @click="$emit('edit', item.clientMessageId)"
          >编辑</button>
          <button
            type="button"
            class="queue-action queue-action-remove"
            title="移除待发送消息"
            @click="$emit('remove', item.clientMessageId)"
          >删除</button>
        </span>
      </li>
    </ul>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { queuePausedText } from '@/components/followupDelivery.js'

const props = defineProps({
  items: {
    type: Array,
    default: () => []
  },
  paused: {
    type: Boolean,
    default: false
  },
  pauseReason: {
    type: String,
    default: ''
  },
  canSteerNow: {
    type: Boolean,
    default: false
  }
})

const emit = defineEmits(['move', 'remove', 'send-now', 'edit', 'resume'])

const dragIndex = ref(-1)
const dropIndex = ref(-1)

const pausedText = computed(() => queuePausedText(props.pauseReason))
const sendNowTitle = computed(() => (
  props.canSteerNow ? '立即引导到运行中的任务' : '立即发送这条消息'
))

const displayText = (item) => {
  const text = String(item?.query || '').replace(/\s+/g, ' ').trim()
  if (text) return text
  const structured = [...(item?.options?.skillIds || []), ...(item?.options?.contextRefs || [])]
  return structured.length > 0 ? '（技能/文件选择）' : '（空消息）'
}

const attachmentCount = (item) => {
  const attachments = item?.options?.messageAttachments
  return Array.isArray(attachments) ? attachments.length : 0
}

const handleDragStart = (index, event) => {
  dragIndex.value = index
  try {
    event.dataTransfer.effectAllowed = 'move'
    event.dataTransfer.setData('text/plain', String(index))
  } catch {
    // 某些浏览器在合成事件下不允许写 dataTransfer，拖拽仍可用本地状态完成
  }
}

const handleDragOver = (index) => {
  if (dragIndex.value === -1) return
  dropIndex.value = index
}

const handleDragEnd = () => {
  dragIndex.value = -1
  dropIndex.value = -1
}

// 拖放到 index 上表示把该条移到 index 之前；拖到自身不处理。
const handleDrop = (index) => {
  const from = dragIndex.value
  handleDragEnd()
  if (from === -1 || from === index) return
  const moved = props.items[from]
  if (!moved) return
  const anchor = props.items[index]
  emit('move', moved.clientMessageId, anchor?.clientMessageId || null)
}
</script>

<style scoped>
.pending-queue-panel {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 8px 10px 10px;
  border: 1px solid #e6eaf0;
  border-radius: 12px;
  background: #fafbfc;
}

.queue-paused-bar {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 6px 10px;
  border-radius: 8px;
  background: #fff7e8;
  border: 1px solid #f3ddb4;
  font-size: 12px;
  color: #8a6321;
}

.queue-paused-text {
  flex: 1;
  min-width: 0;
}

.queue-paused-resume {
  flex-shrink: 0;
  padding: 3px 10px;
  border: 1px solid #e0b878;
  border-radius: 6px;
  background: #fff;
  color: #8a6321;
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.queue-paused-resume:hover {
  background: #fffbf2;
}

.queue-panel-header {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  padding: 0 4px;
}

.queue-panel-title {
  font-size: 12px;
  font-weight: 600;
  color: #4a5568;
}

.queue-panel-hint {
  font-size: 11px;
  color: #98a2b3;
}

.queue-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  max-height: 180px;
  overflow-y: auto;
}

.queue-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 4px 6px;
  border-radius: 8px;
  background: #fff;
  border: 1px solid transparent;
  font-size: 12px;
  color: #3f4756;
}

.queue-item:hover {
  border-color: #e6eaf0;
}

.queue-item.dragging {
  opacity: 0.55;
}

.queue-item.drop-target {
  border-color: #9db7de;
  background: #f4f8ff;
}

.queue-drag-handle {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  color: #b3bcc9;
  cursor: grab;
}

.queue-drag-handle svg {
  width: 14px;
  height: 14px;
  fill: none;
  stroke: currentColor;
  stroke-width: 2.4;
  stroke-linecap: round;
}

.queue-item-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.queue-item-attachments {
  flex-shrink: 0;
  font-size: 11px;
  color: #8b95a5;
}

.queue-item-actions {
  flex-shrink: 0;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  opacity: 0;
  transition: opacity 0.15s ease;
}

.queue-item:hover .queue-item-actions,
.queue-item:focus-within .queue-item-actions {
  opacity: 1;
}

.queue-action {
  padding: 2px 7px;
  border: 1px solid #e0e5ec;
  border-radius: 6px;
  background: #fff;
  color: #526173;
  font: inherit;
  font-size: 11px;
  cursor: pointer;
}

.queue-action:hover {
  background: #f5f8fd;
  border-color: #c3d2e8;
}

.queue-action-now {
  color: #2f6fd0;
  border-color: #c3d5f2;
}

.queue-action-remove:hover {
  color: #c0392b;
  border-color: #f0c4bd;
  background: #fdf4f3;
}
</style>
