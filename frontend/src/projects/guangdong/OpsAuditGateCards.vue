<template>
  <div v-if="summary" class="gates">
    <div class="gates-head">
      <!-- 全部达标是绿色；有规则因指标不达标是警示色；只是抽检不足时保持中性，不读成"规则不行"。 -->
      <div class="gates-score" :class="scoreState">
        <span class="gates-score-value">{{ summary.passed }}<small> / {{ summary.total }}</small></span>
        <span class="gates-score-label">条规则达到上线门槛</span>
      </div>
      <dl class="gates-facts">
        <div v-if="summary.notPassed">
          <dt>未达标构成</dt>
          <dd>人工抽检不足 {{ summary.pendingChecks }} 条 · 指标未达标 {{ summary.failed }} 条</dd>
        </div>
        <div>
          <dt>调用成功率</dt>
          <dd class="mono">{{ percent(summary.callSuccess) }}</dd>
        </div>
        <div>
          <dt>门槛</dt>
          <dd>
            抽检 ≥ {{ summary.thresholds.min_human_checks ?? '—' }} 条 · 预标一致 ≥ {{ percent(summary.thresholds.prelabel_agreement) }}
            · 查准 ≥ {{ percent(summary.thresholds.precision) }} · 不确定率 ≤ {{ percent(summary.thresholds.uncertain_rate) }}
            · 调用成功 ≥ {{ percent(summary.thresholds.call_success_rate) }}
          </dd>
        </div>
      </dl>
    </div>
    <p class="gates-note">逐条规则达标才上线；比率类门槛样本不足时记为"不适用"，不等于达标。</p>

    <div class="gate-grid">
      <article v-for="(row, rule) in result.gates.by_rule" :key="rule" class="gate-card"
               :class="row.passed ? 'is-passed' : 'is-failed'">
        <header class="gate-card-head">
          <span class="rule-id mono">{{ rule }}</span>
          <span :class="['badge', row.passed ? 'ok' : 'warn']">{{ row.passed ? '达标' : '未达标' }}</span>
        </header>
        <ul class="gate-checks">
          <li v-for="check in checksOf(row)" :key="check.key" :class="`is-${check.state}`">
            <span class="check-icon" aria-hidden="true">
              <svg viewBox="0 0 24 24">
                <path v-if="check.state === 'pass'" d="m5.5 12.5 4.2 4.2 8.8-9.4" />
                <path v-else-if="check.state === 'fail'" d="m7 7 10 10M17 7 7 17" />
                <path v-else d="M7 12h10" />
              </svg>
            </span>
            <span class="check-label">{{ check.label }}</span>
            <span class="check-value">{{ check.value }}<small v-if="check.detail">{{ check.detail }}</small></span>
            <span class="check-target">{{ check.target }}</span>
          </li>
        </ul>
      </article>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { gateChecks, gateSummary, percent } from './opsAuditEvaluationPresentation.js'

const props = defineProps({
  // 图片识别回放的结果（漏斗、门槛与用量），由父组件在打开某次运行结果时传入。
  result: { type: Object, default: null },
})

const summary = computed(() => gateSummary(props.result))
const checksOf = row => gateChecks(row, summary.value?.thresholds || {})
const scoreState = computed(() => {
  const row = summary.value
  if (!row || !row.total) return ''
  return row.passed === row.total ? 'ok' : (row.failed ? 'warn' : 'pending')
})
</script>

<style scoped>
.gates { display: grid; gap: 10px; min-width: 0; }
.gates-head { display: flex; align-items: center; flex-wrap: wrap; gap: 12px 24px; padding: 12px 16px; border: 1px solid var(--border-2, #e8e8e8); border-radius: var(--radius-lg, 8px); background: var(--bg-container, #fff); }
.gates-score { display: flex; align-items: baseline; gap: 8px; }
.gates-score-value { font-size: 24px; font-weight: 600; line-height: 1.2; color: var(--color-warning-text, #d48806); font-variant-numeric: tabular-nums; }
.gates-score-value small { font-size: 14px; font-weight: 500; color: var(--text-2, #666); }
.gates-score.ok .gates-score-value { color: #106a49; }
.gates-score.pending .gates-score-value { color: var(--text-1, #333); }
.gates-score-label { font-size: 13px; color: var(--text-2, #666); }
.gates-facts { display: flex; flex-wrap: wrap; gap: 6px 24px; margin: 0; font-size: 13px; }
.gates-facts div { display: flex; gap: 6px; }
.gates-facts dt { color: var(--text-2, #666); }
.gates-facts dd { margin: 0; font-weight: 600; }
.gates-note { margin: 0; font-size: 12px; color: var(--text-2, #666); }
.gate-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 12px; }
.gate-card { display: grid; gap: 8px; padding: 12px 14px; border: 1px solid var(--border-2, #e8e8e8); border-radius: var(--radius-lg, 8px); background: var(--bg-container, #fff); min-width: 0; }
.gate-card-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px; }
.rule-id { font-size: 12px; font-weight: 600; overflow-wrap: anywhere; }
.badge { flex: none; padding: 1px 10px; border-radius: var(--radius-pill, 999px); font-size: 12px; font-weight: 600; }
.badge.ok { background: var(--color-success-bg, #f6ffed); color: #106a49; }
.badge.warn { background: var(--color-warning-bg, #fffbe6); color: #8c5c08; }
.gate-checks { list-style: none; margin: 0; padding: 0; display: grid; gap: 0; }
.gate-checks li { display: grid; grid-template-columns: 16px 72px 1fr auto; align-items: baseline; gap: 8px; padding: 6px 0; border-top: 1px solid var(--border-1, #f0f0f0); font-size: 13px; }
.check-icon { display: inline-flex; align-self: center; width: 16px; height: 16px; color: var(--text-3, #999); }
.check-icon svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
.is-pass .check-icon { color: #106a49; }
.is-fail .check-icon { color: #a52e29; }
.check-label { color: var(--text-2, #666); }
.check-value { font-weight: 600; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.check-value small { margin-left: 4px; font-weight: 400; font-size: 12px; color: var(--text-2, #666); }
.check-target { font-size: 12px; color: var(--text-2, #666); font-variant-numeric: tabular-nums; white-space: nowrap; }
.mono { font-family: var(--font-mono, ui-monospace, Consolas, monospace); }
</style>
