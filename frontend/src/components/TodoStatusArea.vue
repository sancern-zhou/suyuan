<template>
  <details v-if="todos.length" class="todo-status-area">
    <summary>
      计划清单 <span class="todo-count">{{ completed }}/{{ todos.length }}</span>
      <span v-if="current" class="todo-current">进行中：{{ current.content }}</span>
    </summary>
    <ol>
      <li v-for="(todo, index) in todos" :key="index" :aria-current="todo.status === 'in_progress' ? 'step' : undefined">
        {{ todo.content }} <span class="todo-label">{{ labels[todo.status] }}</span>
      </li>
    </ol>
  </details>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  todos: { type: Array, default: () => [] }
})

const labels = { pending: '待处理', in_progress: '进行中', completed: '已完成' }
const completed = computed(() => props.todos.filter(todo => todo.status === 'completed').length)
const current = computed(() => props.todos.find(todo => todo.status === 'in_progress'))
</script>

<style scoped>
.todo-status-area {
  margin: 8px 0;
  border: 1px solid var(--border-color, #dce3eb);
  border-radius: 8px;
  color: var(--text-primary, #1f2d3d);
  font-size: 13px;
  line-height: 1.5;
}

summary { padding: 6px 10px; cursor: pointer; }

.todo-count, .todo-label { margin-inline-start: 4px; color: var(--text-secondary, #506176); }
.todo-count { font-variant-numeric: tabular-nums; }
.todo-current {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--text-secondary, #506176);
}

[open] .todo-current { display: none; }
ol { margin: 0; padding: 0 10px 7px 2rem; }
li { padding: 2px 0; overflow-wrap: anywhere; }
li[aria-current="step"] { font-weight: 600; }
</style>
