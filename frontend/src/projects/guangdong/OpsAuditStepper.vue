<!-- 流程步骤条：每步两行（名称 + 事实），由连接线串成一条流程；窄屏折成两行。 -->
<template>
  <ol class="stepper" aria-label="图片识别评测流程">
    <li v-for="(step, index) in steps" :key="step.id" class="step" :class="`is-${step.state}`">
      <button type="button" class="step-btn" :aria-current="step.state === 'active' ? 'step' : null"
              :title="step.fact" @click="$emit('select', step)">
        <span class="step-marker" aria-hidden="true">
          <svg v-if="step.state === 'done'" viewBox="0 0 24 24"><path d="m5.5 12.5 4.2 4.2 8.8-9.4" /></svg>
          <template v-else>{{ index + 1 }}</template>
        </span>
        <span class="step-text">
          <span class="step-label">{{ step.label }}</span>
          <span class="step-fact">{{ step.fact }}</span>
        </span>
      </button>
    </li>
  </ol>
</template>

<script setup>
// 流程步骤条：只呈现父组件按事实推出的状态（done / active / todo），点击回到对应页签。
defineProps({
  steps: { type: Array, default: () => [] },
})
defineEmits(['select'])
</script>

<style scoped>
.stepper { display: flex; align-items: center; list-style: none; margin: 0; padding: 0; }
.step { display: flex; align-items: center; flex: 1 1 auto; min-width: 0; }
/* 连接线把相邻步骤连成一条流程（Uniform Connectedness），颜色随前一步是否完成。 */
.step:not(:last-child)::after { content: ""; flex: 1 1 auto; min-width: 6px; height: 2px; margin: 0 8px; border-radius: 1px; background: var(--border-3, #d9d9d9); }
.step.is-done:not(:last-child)::after { background: var(--color-success, #52c41a); }
.step-btn { display: flex; align-items: center; gap: 8px; flex: none; max-width: 100%; min-width: 0; padding: 3px 6px; border: none; border-radius: var(--radius-md, 6px); background: none; font: inherit; text-align: left; cursor: pointer; color: inherit; }
.step-btn:hover { background: var(--bg-hover, #f5f5f5); }
.step-btn:focus-visible { outline: none; box-shadow: 0 0 0 3px var(--color-primary-ring, rgba(24, 144, 255, 0.12)); }
.step-marker { display: inline-grid; place-items: center; flex: none; width: 22px; height: 22px; border-radius: 50%; border: 1px solid var(--border-3, #d9d9d9); background: var(--bg-container, #fff); font-size: 12px; font-weight: 600; color: var(--text-2, #666); font-variant-numeric: tabular-nums; }
.step-marker svg { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
.step.is-done .step-marker { border-color: var(--color-success, #52c41a); background: var(--color-success-bg, #f6ffed); color: #106a49; }
.step.is-active .step-marker { border-color: var(--color-primary, #1890ff); background: var(--color-primary, #1890ff); color: #fff; box-shadow: 0 0 0 4px var(--color-primary-ring, rgba(24, 144, 255, 0.12)); }
.step-text { display: grid; min-width: 0; line-height: 1.35; }
.step-label { font-size: 13px; font-weight: 600; color: var(--text-2, #666); white-space: nowrap; }
/* 13px 的当前步骤名用深蓝：#1890ff 在白底上只有 3.3:1。 */
.step.is-active .step-label { color: #0958a9; }
.step.is-done .step-label { color: var(--text-1, #333); }
/* 事实是一句话结果（"封存 88 张"）：放不下时省略，完整内容在悬停提示里。 */
.step-fact { font-size: 12px; color: var(--text-2, #666); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
@media (max-width: 1180px) {
  .stepper { flex-wrap: wrap; gap: 2px 0; }
  .step { flex: 1 1 34%; }
  .step:not(:last-child)::after { display: none; }
}
</style>
