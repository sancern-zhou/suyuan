<template>
  <Transition name="floating-panel">
    <div v-if="open" class="floating-window"><slot /></div>
  </Transition>
</template>

<script setup>
// 右侧固定浮窗的外壳：位置、边框、阴影与出入场过渡。内容由持有方放入。
defineProps({ open: { type: Boolean, default: false } })
</script>

<style scoped>
.floating-window { pointer-events: auto; position: fixed; right: 24px; top: 24px; bottom: 24px; width: min(430px, calc(100vw - 32px)); border: 1px solid var(--border-color, #dfe7ef); border-radius: 14px; box-shadow: 0 16px 50px #18334b2b; overflow: hidden; }
.floating-panel-enter-active, .floating-panel-leave-active { transition: opacity .18s, transform .18s; }
.floating-panel-enter-from, .floating-panel-leave-to { opacity: 0; transform: translateX(18px); }
@media (max-width: 600px) { .floating-window { inset: 8px; width: auto; border-radius: 10px; } }
</style>
