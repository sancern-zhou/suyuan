<!-- 判定依据：把脱敏后的证据分组渲染成中文卡片（概况、时间窗、记录表、序列表、来源状态），
     评分后再追加判定对照。卡片内容由展示口径模块派生，这里只负责呈现。 -->
<template>
  <div class="review-evidence" aria-label="判定依据">
    <p v-if="!cards.length" class="evidence-empty">本轮证据没有可展示的事实。</p>

    <section v-for="card in cards" :key="card.id" class="evidence-card">
      <div class="card-head">
        <h4>{{ card.title }}<span v-if="card.kind === 'table'" class="card-count">{{ card.rows.length }}</span></h4>
        <span v-if="card.hint" class="card-hint">{{ card.hint }}</span>
      </div>
      <p v-if="card.note" class="card-note">{{ card.note }}</p>

      <dl v-if="card.kind === 'facts'" class="value-grid">
        <div v-for="fact in card.facts" :key="fact.key" class="value-row">
          <dt>{{ fact.label }}</dt>
          <dd :class="fact.tone ? `tone-${fact.tone}` : ''">{{ fact.value }}</dd>
        </div>
      </dl>

      <template v-else-if="card.kind === 'table'">
        <div class="table-wrap">
          <table class="table" :class="{ compact: card.compact }">
            <thead>
              <tr>
                <th v-for="column in card.columns" :key="column.key" :class="{ num: column.numeric }">{{ column.label }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, index) in visibleRows(card)" :key="index">
                <td v-for="column in card.columns" :key="column.key"
                    :class="[{ num: column.numeric }, toneClass(column.key, row[column.key])]">
                  {{ valueText(row[column.key], column.key) }}
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <button v-if="card.collapsed" type="button" class="text-btn" :aria-expanded="isExpanded(card)" @click="toggle(card)">
          {{ isExpanded(card) ? '收起' : `展开全部 ${card.rows.length} 行` }}
        </button>
      </template>

      <div v-else-if="card.kind === 'status'" class="chip-row">
        <span v-for="item in card.items" :key="item.name" :class="['chip', `tone-${item.tone}`]">
          {{ item.label }}<b>{{ STATUS_TEXT[item.status] || item.status }}</b>
        </span>
      </div>

      <pre v-else class="json">{{ card.text }}</pre>
    </section>

    <section v-if="reveal" class="evidence-card outcome-card" :class="`is-${reveal.outcome.tone}`">
      <div class="card-head">
        <h4>判定对照</h4>
        <span class="card-hint">批次评分后揭示</span>
      </div>
      <p class="outcome-text">{{ reveal.outcome.text }}</p>
      <div class="compare-grid">
        <div class="compare-cell">
          <span class="compare-label">专家判定</span>
          <span>{{ labelText(reveal.expected) }}</span>
          <p v-if="reveal.note" class="compare-note">{{ reveal.note }}</p>
        </div>
        <div class="compare-cell">
          <span class="compare-label">AI 原始建议</span>
          <span>{{ reveal.prediction ? labelText(reveal.prediction) : '—' }}</span>
          <p v-if="!reveal.prediction" class="compare-note">证据不可用，未参与评分</p>
        </div>
      </div>
      <p v-if="reveal.hint" class="outcome-note">{{ reveal.hint }}</p>
    </section>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { evidenceCards, labelText, toneOf, valueText } from './jiangsuReviewEvaluationPresentation.js'

const props = defineProps({
  evidence: { type: Object, default: null },
  scene: { type: String, default: 'order' },
  // 评分后的对照：专家判定、AI 原始建议与对照结论；盲标期间为 null，不渲染。
  reveal: { type: Object, default: null },
})

const STATUS_TEXT = { success: '已取到', partial: '部分取到', empty: '无记录', skipped: '未采集', failed: '查询失败', unavailable: '不可用' }

const cards = computed(() => evidenceCards(props.evidence, props.scene))
const expanded = ref({})
const isExpanded = card => Boolean(expanded.value[card.id])
const visibleRows = card => (isExpanded(card) ? card.rows : card.rows.slice(0, card.limit))
const toggle = (card) => {
  expanded.value = { ...expanded.value, [card.id]: !expanded.value[card.id] }
}
const toneClass = (key, value) => {
  const tone = toneOf(key, value)
  return tone ? `tone-${tone}` : ''
}
// 换了案例就收起之前展开的长表。
watch(() => props.evidence, () => { expanded.value = {} })
</script>

<style scoped>
.review-evidence {
  --oa-line: var(--border-2, #e8e8e8);
  --oa-line-soft: var(--border-1, #f0f0f0);
  --oa-muted: var(--text-2, #666);
  --oa-accent: var(--color-primary, #1890ff);
  --oa-accent-bg: var(--color-primary-bg, #e6f7ff);
  --oa-accent-text: #0958a9;
  --oa-success: #106a49;
  --oa-success-bg: var(--color-success-bg, #f6ffed);
  --oa-warning: #8c5c08;
  --oa-warning-bg: var(--color-warning-bg, #fffbe6);
  --oa-danger: #a52e29;
  --oa-danger-bg: var(--color-danger-bg, #fff1f0);
  display: grid;
  gap: 12px;
  font-size: 13px;
  line-height: 1.6;
  color: var(--text-1, #333);
  min-width: 0;
}
.tone-success { color: var(--oa-success); }
.tone-danger { color: var(--oa-danger); font-weight: 600; }
.tone-warning { color: var(--oa-warning); font-weight: 600; }
.tone-info { color: #096dd9; }
.tone-muted { color: #767676; }
.evidence-empty { margin: 0; padding: 14px 4px; font-size: 13px; color: var(--oa-muted); }

.evidence-card { padding: 14px 16px; border: 1px solid var(--oa-line); border-radius: var(--radius-lg, 8px); background: var(--bg-container, #fff); min-width: 0; }
.card-head { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 10px; margin-bottom: 10px; }
.card-head h4 { display: inline-flex; align-items: center; gap: 6px; margin: 0; font-size: 14px; font-weight: 600; color: var(--text-1, #333); }
.card-count { padding: 0 7px; border-radius: var(--radius-pill, 999px); background: var(--bg-muted, #f2f3f5); font-size: 12px; font-weight: 500; color: var(--oa-muted); font-variant-numeric: tabular-nums; }
.card-hint { margin-left: auto; font-size: 12px; color: var(--oa-muted); }
.card-note { margin: -4px 0 8px; font-size: 12px; color: var(--oa-muted); }

/* 名字与值同行的两栏行：卡片窄时单列，证据区占满宽时才排成多列。 */
.value-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 0 24px; margin: 0; }
.value-row { display: grid; grid-template-columns: minmax(0, 42%) minmax(0, 1fr); column-gap: 12px; padding: 6px 0; border-top: 1px solid var(--oa-line-soft); }
.value-row:first-child { border-top: none; }
.value-row dt { min-width: 0; font-size: 13px; line-height: 1.5; color: var(--oa-muted); overflow-wrap: anywhere; }
.value-row dd { margin: 0; min-width: 0; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; font-weight: 600; }

.table-wrap { overflow-x: auto; max-width: 100%; }
.table { width: 100%; border-collapse: collapse; font-size: 12px; }
.table th, .table td { padding: 5px 8px; border-bottom: 1px solid var(--oa-line-soft); text-align: left; vertical-align: top; white-space: nowrap; }
.table th { background: var(--table-header-bg, #e3effc); color: var(--table-header-text, #124474); font-weight: 600; font-size: 12px; }
.table .num { text-align: right; font-variant-numeric: tabular-nums; }
/* 宽表（列数多）：缩小字号与留白，表头允许换行，尽量避免横向滚动。 */
.table.compact { font-size: 11px; }
.table.compact th, .table.compact td { padding: 4px 5px; }
.table.compact th { font-size: 11px; line-height: 1.3; white-space: normal; }
.table.compact th:first-child, .table.compact td:first-child { white-space: nowrap; }
.text-btn { margin-top: 6px; padding: 2px 8px; border: none; border-radius: var(--radius-sm, 4px); background: none; font: inherit; font-size: 13px; color: var(--oa-accent-text); cursor: pointer; }
.text-btn:hover { background: var(--oa-accent-bg); }
.text-btn:focus-visible { outline: none; box-shadow: 0 0 0 3px var(--color-primary-ring, rgba(24, 144, 255, 0.12)); }

.chip-row { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { display: inline-flex; align-items: center; gap: 6px; padding: 1px 10px; border-radius: var(--radius-pill, 999px); background: var(--bg-muted, #f2f3f5); font-size: 12px; color: var(--oa-muted); }
.chip b { font-weight: 600; }
.json { margin: 0; padding: 10px 12px; border-radius: var(--radius-md, 6px); background: var(--bg-muted, #f8fafc); font-family: var(--font-mono, ui-monospace, Consolas, monospace); font-size: 11px; line-height: 1.5; white-space: pre-wrap; overflow-wrap: anywhere; max-height: 320px; overflow: auto; }

.outcome-text { margin: 0 0 10px; font-size: 15px; font-weight: 600; color: var(--text-1, #333); }
.outcome-card.is-success .outcome-text { color: var(--oa-success); }
.outcome-card.is-danger .outcome-text { color: var(--oa-danger); }
.outcome-card.is-warning .outcome-text { color: var(--oa-warning); }
.compare-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px 18px; padding-top: 10px; border-top: 1px solid var(--oa-line-soft); }
.compare-cell { display: grid; gap: 2px; align-content: start; }
.compare-label { font-size: 12px; color: var(--oa-muted); }
.compare-cell > span:nth-child(2) { font-weight: 600; }
.compare-note { margin: 0; font-size: 12px; color: var(--oa-muted); overflow-wrap: anywhere; }
.outcome-note { margin: 10px 0 0; padding: 6px 10px; border-radius: var(--radius-md, 6px); background: var(--bg-muted, #f8fafc); color: var(--oa-muted); font-size: 12px; }
</style>
