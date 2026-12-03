<template>
  <div v-if="entries.length" class="assistant-entry-switch" role="tablist" aria-label="助手入口">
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
  disabled: { type: Boolean, default: false }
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
</style>
