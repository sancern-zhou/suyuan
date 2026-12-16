<template>
  <div id="app">
    <router-view :key="accountRevision" />
    <AssistantFloatingHost />
  </div>
</template>

<script setup>
import { ref, onBeforeUnmount } from 'vue'
import { accountGeneration, onAccountChanged } from './auth/accountSession.js'
import AssistantFloatingHost from './components/assistantFloating/AssistantFloatingHost.vue'

const accountRevision = ref(accountGeneration())
const stop = onAccountChanged(() => { accountRevision.value = accountGeneration() })
onBeforeUnmount(stop)
</script>

<style lang="scss">
// 带让位标记的界面在屏时隐藏全局助手浮球。:has 在 Chrome 105 以前的内核不生效，
// AssistantFloatingHost.vue 按同一标记用 JS 维护 is-yielded，两处要一起改。
#app:has([data-workbench-active]) > .assistant-floating-host {
  display: none;
}

#app {
  min-height: 100vh;
  background: var(--bg-hover);
}
</style>
