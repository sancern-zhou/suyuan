<template>
  <section class="review-summary" :class="{ 'is-collapsed': collapsed, 'is-strip': isStrip }" aria-label="AI 研判摘要">
    <header class="review-summary-header">
      <div class="review-summary-heading">
        <Sparkles :size="16" aria-hidden="true" />
        <strong>AI {{ isWorkOrder ? '审核' : '研判' }}摘要</strong>
        <span class="review-decision" :data-decision="decision">{{ decisionLabel }}</span>
        <span v-if="priorityLabel" class="review-priority">{{ priorityLabel }}</span>
      </div>
      <button v-if="!isStrip" type="button" :aria-expanded="!collapsed" @click="collapsed = !collapsed">
        {{ collapsed ? '展开摘要' : '收起摘要' }}
        <ChevronDown v-if="collapsed" :size="15" aria-hidden="true" />
        <ChevronUp v-else :size="15" aria-hidden="true" />
      </button>
    </header>
    <template v-if="!collapsed">
      <p class="review-summary-text" :title="summaryText">{{ summaryText }}</p>
      <dl class="review-summary-facts">
        <div v-for="fact in facts" :key="fact.label" :class="{ 'is-wide': fact.wide }">
          <dt>{{ fact.label }}</dt>
          <dd :title="fact.value">{{ fact.value }}</dd>
          <small v-if="fact.hint" :title="fact.hint">{{ fact.hint }}</small>
        </div>
      </dl>
    </template>
  </section>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ChevronDown, ChevronUp, Sparkles } from 'lucide-vue-next'

const props = defineProps({
  kind: { type: String, default: 'work-order' },
  // card：标题 + 两行摘要 + 四格事实；strip：压成一行，给以时间线为主的工作面让出高度
  variant: { type: String, default: 'card' },
  decision: { type: String, default: '' },
  comment: { type: String, default: '' },
  impacts: { type: Array, default: () => [] },
  basisCount: { type: Number, default: 0 },
  event: { type: Object, default: null }
})

const collapsed = ref(false)
const isWorkOrder = computed(() => props.kind === 'work-order')
const isStrip = computed(() => props.variant === 'strip')
const decisionLabels = {
  approve: '建议通过',
  reject: '建议退回',
  needs_evidence: '需要补证',
  needs_action: '需要处置'
}
const impactLabels = {
  keep: '保留',
  partial_exclude: '部分剔除',
  exclude: '剔除',
  missing_no_delete: '缺失无需剔除',
  not_applicable: '不适用',
  needs_evidence: '需要补证'
}

const decisionLabel = computed(() => decisionLabels[props.decision] || '待人工确认')
const priorityLabel = computed(() => ({
  reject: '优先核查退回原因',
  needs_evidence: '优先补齐证据',
  needs_action: '建议安排处置'
}[props.decision] || ''))
const summaryText = computed(() => props.comment || props.event?.ai_judgment?.final_response
  || '当前尚未形成完整 AI 结论，请结合证据进行人工核验。')
const firstImpact = computed(() => props.impacts[0] || null)
const impactSummary = computed(() => {
  if (firstImpact.value) {
    const pollutant = firstImpact.value.pollutant || firstImpact.value.station_code || '监测数据'
    const suffix = props.impacts.length > 1 ? ` 等 ${props.impacts.length} 项` : ''
    return `${pollutant} · ${impactLabels[firstImpact.value.decision] || firstImpact.value.decision || '待确认'}${suffix}`
  }
  if (!isWorkOrder.value && props.event) {
    return props.event.ai_data_impact || props.event.system_data_impact || '待确认'
  }
  return '未申报数据处置'
})
const shortTime = value => {
  if (!value) return ''
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false
  }).format(date)
}
const impactWindow = computed(() => {
  if (!firstImpact.value?.start && !firstImpact.value?.end) return '未提供剔除区间'
  return `${shortTime(firstImpact.value.start) || '起点待定'} – ${shortTime(firstImpact.value.end) || '终点待定'}`
})
const eventRounds = computed(() => {
  const history = Array.isArray(props.event?.judgment_history) ? props.event.judgment_history.length : 0
  return history + (props.event?.ai_judgment?.final_response ? 1 : 0)
})
const facts = computed(() => {
  if (!isWorkOrder.value) {
    return [
      { label: 'AI 事件类型', value: props.event?.ai_event_type || '待研判' },
      { label: '建议等级', value: props.event?.ai_suggested_level || '待研判' },
      { label: '数据影响', value: impactSummary.value, wide: true },
      { label: '研判轮次', value: eventRounds.value ? `${eventRounds.value} 轮` : '待研判' }
    ]
  }
  return [
    { label: '工单建议', value: decisionLabel.value },
    { label: '数据处置', value: impactSummary.value, wide: true },
    { label: '影响窗口', value: impactWindow.value, wide: true },
    { label: '审核依据', value: props.basisCount ? `${props.basisCount} 项` : '未列明' }
  ]
})
</script>

<style scoped>
.review-summary {
  flex: none;
  margin: 0 16px 12px;
  padding: 12px 14px;
  border: 1px solid #d7e5f5;
  border-radius: 8px;
  background: linear-gradient(135deg, #f5f9ff 0%, #ffffff 72%);
  color: #1f2937;
  box-shadow: 0 1px 2px rgba(31, 42, 68, 0.04);
}
.review-summary.is-collapsed { margin-bottom: 8px; padding-block: 8px; }

/* 单行形态：结论、一句话原因、关键事实排成一行 */
.review-summary.is-strip {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 5px 10px;
  background: var(--bg-container, #fff);
  box-shadow: none;
}
.review-summary.is-strip .review-summary-header { flex: none; }
.review-summary.is-strip .review-summary-text {
  flex: 1 1 0%;
  margin: 0;
  font-size: 12px;
  -webkit-line-clamp: 1;
}
.review-summary.is-strip .review-summary-facts {
  display: flex;
  flex: none;
  gap: 14px;
  padding: 0;
  border-top: 0;
}
.review-summary.is-strip .review-summary-facts > div {
  display: flex;
  align-items: baseline;
  gap: 4px;
  padding: 0;
  border-left: 0;
}
.review-summary.is-strip .review-summary-facts dt { margin: 0; font-size: 11px; }
.review-summary.is-strip .review-summary-facts dd { max-width: 220px; font-size: 12px; }
.review-summary-header,
.review-summary-heading {
  display: flex;
  align-items: center;
}
.review-summary-header { justify-content: space-between; gap: 12px; }
.review-summary-heading { min-width: 0; gap: 8px; color: #175cd3; }
.review-summary-heading > strong { color: #26364a; font-size: 14px; }
.review-summary-header > button {
  display: inline-flex;
  flex: none;
  align-items: center;
  gap: 3px;
  height: 26px;
  padding: 0 6px;
  border: 0;
  background: transparent;
  color: #64748b;
  font: 12px var(--font-family);
  cursor: pointer;
}
.review-summary-header > button:hover { color: var(--color-primary-active); }
.review-decision,
.review-priority {
  display: inline-flex;
  align-items: center;
  min-height: 22px;
  padding: 1px 8px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
}
.review-decision { background: #e6f4ff; color: #0958d9; }
.review-decision[data-decision="reject"] { background: #fff1f0; color: #cf1322; }
.review-decision[data-decision="needs_evidence"],
.review-decision[data-decision="needs_action"] { background: #fff7e6; color: #ad6800; }
.review-priority { background: transparent; color: #ad6800; font-weight: 500; }
.review-summary-text {
  display: -webkit-box;
  overflow: hidden;
  margin: 9px 0 11px;
  color: #475569;
  font-size: 13px;
  line-height: 1.6;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}
.review-summary-facts {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  margin: 0;
  padding-top: 10px;
  border-top: 1px solid #e8eff7;
}
.review-summary-facts > div {
  min-width: 0;
  padding: 0 14px;
  border-left: 1px solid #e8eff7;
}
.review-summary-facts > div:first-child { padding-left: 0; border-left: 0; }
.review-summary-facts dt { margin-bottom: 3px; color: #64748b; font-size: 12px; }
.review-summary-facts dd {
  overflow: hidden;
  margin: 0;
  color: #1f2937;
  font-size: 14px;
  font-weight: 600;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.review-summary-facts small { display: block; overflow: hidden; color: #64748b; text-overflow: ellipsis; white-space: nowrap; }
@media (max-width: 1100px) {
  .review-summary-facts { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 0; }
  .review-summary-facts > div:nth-child(3) { padding-left: 0; border-left: 0; }
}
@media (max-width: 680px) {
  .review-priority { display: none; }
  .review-summary-facts { grid-template-columns: 1fr 1fr; }
}
</style>
