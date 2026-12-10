<template>
  <div class="order-feedback">
    <!-- 详情页只展示研判信息与反馈记录；通过/不通过统一在审核队列的操作列提交 -->
    <button v-if="judgmentReason" type="button" class="feedback-link" :aria-expanded="panel === 'reason'" @click="toggle('reason')">关键理由</button>
    <button v-if="entry.feedback_reason" type="button" class="feedback-link" :aria-expanded="panel === 'record'" @click="toggle('record')">反馈记录</button>

    <div v-if="panel" class="feedback-pop" @keydown.esc.stop.prevent="close">
      <section v-if="panel === 'reason'" aria-label="AI 研判关键理由">
        <strong>AI 研判关键理由<span v-if="judgmentVersion != null"> · 版本 {{ judgmentVersion }}</span></strong>
        <p>{{ judgmentReason }}</p>
      </section>
      <section v-else-if="panel === 'record'" aria-label="人工反馈记录">
        <strong>不通过原因</strong>
        <p>{{ entry.feedback_reason }}</p>
      </section>
    </div>
  </div>
</template>

<script setup>
import { ref, watch } from 'vue'

const props = defineProps({
  entry: { type: Object, required: true },
  judgmentReason: { type: String, default: '' },
  judgmentVersion: { type: Number, default: null },
})
const panel = ref('')

function toggle(nextPanel) {
  panel.value = panel.value === nextPanel ? '' : nextPanel
}

function close() {
  panel.value = ''
}

// 工单与研判版本切换时关闭面板。
watch([
  () => props.entry.working_order_code,
  () => props.entry.review_id,
  () => props.entry.review_version,
  () => props.entry.review_state,
], () => {
  panel.value = ''
})
</script>

<style scoped>
.order-feedback { position: relative; display: inline-flex; align-items: center; gap: 5px; }
button { padding: 3px 8px; border: 1px solid var(--border-2, #cbd5e1); border-radius: 5px; color: var(--text-2, #334155); background: var(--bg-container, #fff); font: inherit; font-size: 12px; white-space: nowrap; cursor: pointer; }
.feedback-link { border-color: transparent; color: var(--color-primary, #176a87); }
.feedback-pop { position: absolute; z-index: 12; top: calc(100% + 6px); right: 0; box-sizing: border-box; width: min(320px, 65vw); max-height: 45vh; overflow: auto; padding: 12px; border: 1px solid var(--border-2, #cbd5e1); border-radius: 8px; color: var(--text-1, #1f2937); background: var(--bg-container, #fff); box-shadow: 0 6px 20px #26385722; font-size: 12px; }
.feedback-pop p { margin: 6px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; }
</style>
