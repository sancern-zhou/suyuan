<template>
  <div class="js-collab" aria-live="polite">
    <div>
      <strong>协作</strong>
      <span>{{ status || '选中节点后，可在对话中要求定位或对照证据' }}</span>
      <button type="button" @click="toggle">{{ following ? '停止跟随' : '恢复跟随' }}</button>
      <button v-if="selection || note || previous" type="button" @click="clear">清除标注</button>
    </div>
    <p v-if="!live">当前项已移出队列或状态不可用，已停用协作动作</p>
    <p v-if="outcome">{{ outcome }}</p>
    <p v-if="selection">{{ selection }}</p>
    <p v-if="note"><b>待核对草稿</b> {{ note }}
      <button v-if="action" type="button" @click="carry">带入{{ action }}（不提交）</button>
    </p>
    <details v-if="previous"><summary>上一版草稿</summary>{{ previous }}</details>
  </div>
</template>
<script setup>
const props = defineProps({ collaboration: { type: Object, required: true } })
const { following, toggle, clear, note, previous, status, selection, action, carry, live, outcome } = props.collaboration
</script>
<style scoped>
.js-collab { flex: none; padding: 6px 12px; font-size: 12px; background: #eff8f7; color: #155e5a; max-height: 120px; overflow: auto; overflow-wrap: anywhere; }
.js-collab div { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.js-collab span { flex: 1; }
.js-collab button { font: inherit; background: white; color: inherit; border: 1px solid #98c9c2; border-radius: 5px; cursor: pointer; padding: 3px 7px; }
.js-collab p { margin: 5px 0 0; white-space: pre-wrap; }
</style>
