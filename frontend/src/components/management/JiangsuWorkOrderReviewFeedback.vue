<template>
  <div class="order-feedback">
    <button v-if="judgmentReason" type="button" class="feedback-link" :aria-expanded="panel === 'reason'" @click="toggle('reason')">关键理由</button>
    <button v-if="entry.feedback_reason" type="button" class="feedback-link" :aria-expanded="panel === 'record'" @click="toggle('record')">反馈记录</button>
    <template v-if="target">
      <button type="button" class="feedback-pass" :disabled="busy" title="确认当前 AI 研判" @click="emit('submit', target, 'pass')">通过</button>
      <button ref="failButton" type="button" class="feedback-fail" :disabled="busy" :aria-expanded="panel === 'fail'" @click="openFail">不通过</button>
    </template>

    <div v-if="panel && (panel !== 'fail' || target)" class="feedback-pop" @keydown.esc.stop.prevent="close">
      <section v-if="panel === 'reason'" aria-label="AI 研判关键理由">
        <strong>AI 研判关键理由<span v-if="judgmentVersion != null"> · 版本 {{ judgmentVersion }}</span></strong>
        <p>{{ judgmentReason }}</p>
      </section>
      <section v-else-if="panel === 'record'" aria-label="人工反馈记录">
        <strong>不通过原因</strong>
        <p>{{ entry.feedback_reason }}</p>
      </section>
      <form v-else-if="failureTarget" @submit.prevent="emit('submit', failureTarget, 'fail', reason)">
        <label>
          不通过原因
          <textarea ref="reasonInput" v-model="reason" :disabled="busy" required maxlength="4000" rows="3" placeholder="说明需要补充的证据或修正的结论" />
        </label>
        <div class="feedback-actions">
          <button type="button" :disabled="busy" @click="close">取消</button>
          <button type="submit" class="feedback-fail" :disabled="busy || !reason.trim()">提交并增量研判</button>
        </div>
      </form>
    </div>
  </div>
</template>

<script setup>
import { nextTick, ref, watch } from 'vue'

const props = defineProps({
  entry: { type: Object, required: true },
  judgmentReason: { type: String, default: '' },
  judgmentVersion: { type: Number, default: null },
  target: { type: Object, default: null },
  busy: Boolean,
})
const emit = defineEmits(['submit'])
const panel = ref('')
const reason = ref('')
const failureTarget = ref(null)
const reasonInput = ref(null)
const failButton = ref(null)

function toggle(nextPanel) {
  panel.value = panel.value === nextPanel ? '' : nextPanel
}

async function openFail() {
  if (panel.value === 'fail') {
    close()
    return
  }
  failureTarget.value = props.target
  panel.value = 'fail'
  await nextTick()
  reasonInput.value?.focus()
}

function close() {
  if (panel.value === 'fail') {
    if (props.busy) return
    reason.value = ''
    failureTarget.value = null
    failButton.value?.focus()
  }
  panel.value = ''
}

// 工单与研判版本切换时清空原因草稿。
watch([
  () => props.entry.working_order_code,
  () => props.entry.review_id,
  () => props.entry.review_version,
  () => props.entry.review_state,
], () => {
  panel.value = ''
  failureTarget.value = null
  reason.value = ''
})
</script>

<style scoped>
.order-feedback { position: relative; display: inline-flex; align-items: center; gap: 5px; }
button { padding: 3px 8px; border: 1px solid var(--border-2, #cbd5e1); border-radius: 5px; color: var(--text-2, #334155); background: var(--bg-container, #fff); font: inherit; font-size: 12px; white-space: nowrap; cursor: pointer; }
button:disabled { cursor: default; opacity: .5; }
.feedback-link { border-color: transparent; color: var(--color-primary, #176a87); }
.feedback-pass { border-color: #98d3bd; color: #126348; background: #edf9f3; }
.feedback-fail { border-color: #e6b5ae; color: #9a332a; background: #fff5f3; }
.feedback-pop { position: absolute; z-index: 12; top: calc(100% + 6px); right: 0; box-sizing: border-box; width: min(320px, 65vw); max-height: 45vh; overflow: auto; padding: 12px; border: 1px solid var(--border-2, #cbd5e1); border-radius: 8px; color: var(--text-1, #1f2937); background: var(--bg-container, #fff); box-shadow: 0 6px 20px #26385722; font-size: 12px; }
.feedback-pop p { margin: 6px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.feedback-pop textarea { display: block; box-sizing: border-box; width: 100%; margin-top: 6px; padding: 6px 8px; border: 1px solid var(--border-2, #cbd5e1); border-radius: 5px; color: inherit; background: inherit; font: inherit; resize: vertical; }
.feedback-actions { display: flex; justify-content: flex-end; gap: 6px; margin-top: 8px; }
</style>
