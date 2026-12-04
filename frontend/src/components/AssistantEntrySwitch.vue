<template>
  <div
    v-if="entries.length"
    class="assistant-entry-switch"
    :class="variant === 'hero' ? 'assistant-entry-switch--hero' : ''"
    role="tablist"
    aria-label="助手入口"
  >
    <button
      v-for="entry in options"
      :key="entry.id"
      type="button"
      role="tab"
      class="entry-pill"
      :class="{ active: entry.id === currentEntry }"
      :aria-selected="entry.id === currentEntry"
      :disabled="disabled || switching"
      :title="entry.description || '切换后下一轮对话生效'"
      @click="select(entry.id)"
    >{{ entry.name }}</button>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import {
  assistantEntryStore,
  chooseAssistantEntry,
  loadAssistantEntries
} from '../stores/assistantEntryStore.js'

const props = defineProps({
  disabled: { type: Boolean, default: false },
  // compact：输入区上方的紧凑胶囊；hero：新对话页居中的大号 APP 风格胶囊。
  variant: { type: String, default: 'compact' }
})
const emit = defineEmits(['changed'])

const switching = ref(false)
const entries = computed(() => assistantEntryStore.entries)
const currentEntry = computed(() => assistantEntryStore.currentEntry)
// 综合是内置入口：项目声明的聚焦入口之外始终保留全部已开放能力。
const options = computed(() => [
  { id: 'general', name: '综合', description: '当前项目开放的全部能力' },
  ...entries.value
])

onMounted(() => {
  loadAssistantEntries()
})

async function select(entryId) {
  if (switching.value || entryId === currentEntry.value) return
  switching.value = true
  try {
    await chooseAssistantEntry(entryId)
    emit('changed', entryId)
  } finally {
    switching.value = false
  }
}
</script>

<style scoped>
.assistant-entry-switch {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 3px;
  margin: 0 auto 10px;
  background: var(--bg-secondary, #f1f2f4);
  border-radius: 999px;
  width: fit-content;
}
.entry-pill {
  border: none;
  background: transparent;
  padding: 6px 18px;
  border-radius: 999px;
  font-size: 13px;
  line-height: 20px;
  color: var(--text-secondary, #6b7280);
  cursor: pointer;
  transition: background 0.15s ease, color 0.15s ease;
  white-space: nowrap;
}
.entry-pill:hover:not(:disabled) {
  color: var(--text-primary, #111827);
}
.entry-pill.active {
  background: var(--bg-primary, #ffffff);
  color: var(--text-primary, #111827);
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.12);
}
.entry-pill:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

/* 新对话页居中的大号胶囊：参考 APP 首屏场景入口，第一视觉即可注意到入口选择。 */
.assistant-entry-switch--hero {
  gap: 12px;
  padding: 6px;
  margin: 0;
  background: transparent;
}
.assistant-entry-switch--hero .entry-pill {
  padding: 12px 32px;
  font-size: 15px;
  line-height: 22px;
  background: var(--bg-secondary, #f1f2f4);
  color: var(--text-primary, #374151);
  transition: background 0.15s ease, color 0.15s ease, box-shadow 0.15s ease, transform 0.15s ease;
}
.assistant-entry-switch--hero .entry-pill:hover:not(:disabled) {
  background: #e8eaee;
  transform: translateY(-1px);
}
.assistant-entry-switch--hero .entry-pill.active {
  background: #24324a;
  color: #ffffff;
  box-shadow: 0 4px 14px rgba(36, 50, 74, 0.28);
}
</style>
