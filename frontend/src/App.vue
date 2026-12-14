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
#app:has([data-workbench-active]) > .assistant-floating-host {
  display: none;
}

#app {
  min-height: 100vh;
  background: var(--bg-hover);
}
</style>
