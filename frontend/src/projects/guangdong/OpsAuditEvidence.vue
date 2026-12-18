<template>
  <section class="eval-evidence" aria-label="判定依据">
    <div class="evidence-order">
      <strong>{{ order.working_order_code || '—' }}</strong>
      <span v-if="order.station_name">{{ order.station_name }}</span>
      <span v-if="order.operation_unit" class="muted">{{ order.operation_unit }}</span>
      <span v-if="order.order_type" class="muted">{{ order.order_type }}</span>
      <span v-if="order.finish_time" class="muted">完成 {{ order.finish_time }}</span>
    </div>

    <!-- 图片识别：先给照片、规则问题与表单填写值，判定提交后才揭晓识别与复核结论。 -->
    <div v-if="ruleQuestion" class="evidence-block">
      <h4>要判断的问题</h4>
      <p class="question">{{ ruleQuestion }}</p>
    </div>

    <div v-if="images.length" class="evidence-block">
      <h4>现场照片（{{ images.length }}）</h4>
      <div class="photo-grid">
        <figure v-for="photo in images" :key="photo.sha256" class="photo">
          <button v-if="photo.url" type="button" class="photo-btn" :title="photo.filename || '点击放大'"
                  @click="zoomed = photo">
            <img :src="photo.url" :alt="photo.filename || '现场照片'" loading="lazy" />
          </button>
          <div v-else class="photo-missing">照片加载失败（{{ (photo.sha256 || '').slice(0, 8) }}…）</div>
          <figcaption class="muted">{{ photo.filename || '现场照片' }}</figcaption>
        </figure>
      </div>
      <p v-if="imageMissingCount" class="muted">{{ imageMissingCount }} 张照片未封存，无法显示。</p>
    </div>

    <div v-if="formEntries.length" class="evidence-block">
      <h4>表单填写值</h4>
      <dl class="evidence-grid">
        <div v-for="entry in formEntries" :key="entry.key">
          <dt>{{ entry.label }}</dt><dd class="mono">{{ entry.value }}</dd>
        </div>
      </dl>
    </div>

    <div v-if="field" class="evidence-block">
      <h4>表单字段</h4>
      <dl class="evidence-grid">
        <div><dt>表单</dt><dd>{{ field.form_name || field.table }}</dd></div>
        <div><dt>字段</dt><dd>{{ field.field_label || field.field }}（{{ field.field }}）</dd></div>
        <div><dt>实测值</dt><dd class="mono">{{ display(field.raw_value) }}</dd></div>
        <div>
          <dt>配置量程</dt>
          <dd class="mono">{{ field.expected_range ? rangeText(field.expected_range) : '未配置（不做阈值比对）' }}</dd>
        </div>
        <div><dt>判定</dt><dd :class="['verdict', field.check_status]">{{ statusLabel(field.check_status) }}</dd></div>
        <div><dt>设备</dt><dd>{{ field.device_model || '—' }} / {{ field.brand || '—' }}</dd></div>
      </dl>
    </div>

    <div v-if="remarks && remarks.length" class="evidence-block">
      <h4>表单填写说明</h4>
      <ul class="evidence-list">
        <li v-for="note in remarks" :key="note.field">
          <span class="muted">{{ note.label }}</span>：{{ note.value }}
        </li>
      </ul>
    </div>

    <!-- 以下区块在抽检模式下由父组件判定提交后才显示（reveal=true）。 -->
    <template v-if="reveal">
      <div v-if="ruleHits && ruleHits.length" class="evidence-block">
        <h4>规则命中（{{ ruleHits.length }}）</h4>
        <ul class="evidence-list">
          <li v-for="(hit, index) in ruleHits" :key="index">
            <span class="tag">{{ hit.rule_id }}</span>
            <span class="tag soft">{{ hit.assessment || '未分类' }}</span>
            <span v-if="hit.severity" class="tag soft">{{ hit.severity }}</span>
            <div class="hit-message">{{ hit.message }}</div>
            <dl v-if="hitEntries(hit).length" class="evidence-grid compact">
              <div v-for="entry in hitEntries(hit)" :key="entry.key">
                <dt>{{ entry.label }}</dt><dd class="mono">{{ entry.value }}</dd>
              </div>
            </dl>
            <ul v-if="hit.evidence && hit.evidence.remarks" class="evidence-list inline">
              <li v-for="note in hit.evidence.remarks" :key="note.field">{{ note.label }}：{{ note.value }}</li>
            </ul>
          </li>
        </ul>
      </div>

      <div v-if="diagnostics && diagnostics.length" class="evidence-block">
        <h4>技术诊断（不计入工单问题）</h4>
        <ul class="evidence-list">
          <li v-for="(hit, index) in diagnostics" :key="index">
            <span class="tag">{{ hit.rule_id }}</span>{{ hit.message }}
          </li>
        </ul>
      </div>

      <div v-if="finalItems && finalItems.length" class="evidence-block">
        <h4>生产审核结论</h4>
        <ul class="evidence-list">
          <li v-for="(item, index) in finalItems" :key="index">
            <span :class="['tag', item.status === 'reported' ? 'ok' : 'warn']">
              {{ item.status === 'reported' ? '进入最终清单' : '被语义复核清除' }}
            </span>
            <span class="muted">{{ item.rule_id }}</span>
            <div class="hit-message">{{ item.message }}</div>
            <div v-if="item.semantic_reason" class="muted">清除理由：{{ item.semantic_reason }}</div>
            <div v-if="item.human_decision" class="muted">人工裁决：{{ item.human_decision === 'include' ? '纳入' : '排除' }}</div>
          </li>
        </ul>
      </div>
    </template>

    <p v-if="label" class="evidence-label">
      当前标签：<strong>{{ labelText(label.label) }}</strong>
      <span v-if="label.source === 'human_feedback'" class="muted">（人工判定 {{ label.recorded_at }}）</span>
      <span v-if="label.note" class="muted"> · {{ label.note }}</span>
    </p>

    <!-- 页内放大：不跳转、不新开标签页；点空白处或"关闭"退出。 -->
    <div v-if="zoomed" class="lightbox" role="dialog" aria-label="照片放大" @click.self="zoomed = null">
      <img :src="zoomed.url" :alt="zoomed.filename || '现场照片'" />
      <div class="lightbox-bar">
        <span class="muted">{{ zoomed.filename || '现场照片' }}</span>
        <button type="button" class="lightbox-close" @click="zoomed = null">关闭</button>
      </div>
    </div>
  </section>
</template>

<script setup>
import { computed, ref, watch, onBeforeUnmount } from 'vue'

const props = defineProps({
  evidence: { type: Object, default: () => ({}) },
  // 抽检模式：判定提交前只显示照片、规则问题与表单值，之后才揭晓识别与复核结论。
  reveal: { type: Boolean, default: true }
})

// 页内放大：点击缩略图打开遮罩层，Esc 或点击空白/关闭退出，不发生页面跳转。
const zoomed = ref(null)
function onKeydown(event) {
  if (event.key === 'Escape') zoomed.value = null
}
watch(zoomed, value => {
  if (value) window.addEventListener('keydown', onKeydown)
  else window.removeEventListener('keydown', onKeydown)
})
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))

// 广东工单专用的字段口径都收在这里，页面其余部分与具体业务无关。
const field = computed(() => props.evidence.field || null)
const order = computed(() => props.evidence.order || {})
const remarks = computed(() => props.evidence.remarks || [])
const ruleHits = computed(() => props.evidence.rule_hits || [])
const diagnostics = computed(() => props.evidence.diagnostics || [])
const finalItems = computed(() => props.evidence.final_items || [])
const label = computed(() => props.evidence.label || null)
const ruleQuestion = computed(() => props.evidence.rule_question || '')
// 照片地址由父组件按封存哈希取回后传进来：组件自己不请求，也不使用附件原始地址。
const images = computed(() => (props.evidence.images || []).map(photo => ({
  ...photo,
  url: (props.evidence.image_urls || {})[photo.sha256] || ''
})))
const imageMissingCount = computed(() => props.evidence.image_missing_count || 0)
const FORM_LABELS = {
  maintenance_windows: '维护时段',
  check_step: '检查步骤',
  pollutant: '污染物',
  unit: '单位',
  form_concentrations: '表单浓度点'
}
const formEntries = computed(() => Object.entries(props.evidence.form_values || {}).map(([key, value]) => ({
  key,
  label: FORM_LABELS[key] || key.split('.').pop(),
  value: Array.isArray(value)
    ? value.join('、')
    : (typeof value === 'object' && value !== null ? JSON.stringify(value) : String(value))
})))

const HIT_LABELS = {
  expected_range: '量程',
  observed_value: '实测',
  brand: '品牌',
  rf_table: '表单',
  field: '字段',
  reason: '原因',
  device_model: '型号',
  violations: '违规项'
}

const display = value => (value === null || value === undefined || value === '' ? '（空）' : String(value))
const statusLabel = status => ({ issue: '规则判为越界', no_issue: '规则判为正常' }[status] || '未比对')
const labelText = value => ({ issue: '问题', no_issue: '非问题', unknown: '待定' }[value] || '未标注')
const rangeText = range => {
  if (!range) return '—'
  if (range.text) return `${range.text}${range.unit ? ` ${range.unit}` : ''}`
  if (range.min != null && range.max != null) return `${range.min}–${range.max} ${range.unit || ''}`.trim()
  return `${range.min ?? range.max} ${range.unit || ''}`.trim()
}
const hitEntries = hit => Object.entries(hit.evidence || {})
  .filter(([key, value]) => value !== null && value !== undefined && value !== '' && key !== 'remarks')
  .map(([key, value]) => ({
    key,
    label: HIT_LABELS[key] || key,
    value: typeof value === 'object' ? JSON.stringify(value) : String(value)
  }))
  .slice(0, 8)
</script>

<style scoped>
.eval-evidence { display: grid; gap: 12px; font-size: 12px; color: var(--text-1, #333); }
.evidence-order { display: flex; flex-wrap: wrap; gap: 8px; align-items: baseline; }
.evidence-block h4 { margin: 0 0 6px; font-size: 12px; font-weight: 600; color: var(--text-2, #666); }
.evidence-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 6px 12px; margin: 0; }
.evidence-grid.compact { margin-top: 4px; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); }
.evidence-grid dt { color: var(--text-3, #999); font-size: 11px; }
.evidence-grid dd { margin: 0; word-break: break-all; }
.evidence-list { margin: 0; padding-left: 16px; display: grid; gap: 6px; }
.evidence-list.inline { padding-left: 0; list-style: none; margin-top: 4px; }
.question { margin: 0; line-height: 1.6; }
.photo-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(140px, 1fr)); gap: 8px; }
.photo { margin: 0; display: grid; gap: 4px; }
.photo-btn { border: none; padding: 0; background: none; cursor: zoom-in; }
.photo-btn img { width: 100%; max-height: 220px; object-fit: contain; border: 1px solid var(--border-2, #e8e8e8); border-radius: 4px; background: var(--bg-muted, #f7f7f7); }
.photo-missing { padding: 18px 8px; border: 1px dashed var(--border-2, #e8e8e8); border-radius: 4px; text-align: center; color: var(--text-3, #999); }
.lightbox { position: fixed; inset: 0; z-index: 1000; display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 8px; padding: 24px; background: rgba(0, 0, 0, 0.62); }
.lightbox img { max-width: min(1100px, 92vw); max-height: 82vh; object-fit: contain; background: #fff; border-radius: 6px; }
.lightbox-bar { display: flex; align-items: center; gap: 12px; color: #eee; font-size: 12px; }
.lightbox-close { border: 1px solid rgba(255, 255, 255, 0.5); background: rgba(0, 0, 0, 0.3); color: #fff; border-radius: 4px; padding: 4px 12px; font: inherit; font-size: 12px; cursor: pointer; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.muted { color: var(--text-3, #999); }
.tag { display: inline-block; padding: 0 6px; margin-right: 6px; border-radius: 3px; background: var(--bg-muted, #f2f3f5); font-size: 11px; }
.tag.soft { color: var(--text-2, #666); }
.tag.ok { background: var(--color-success-bg, #eaf8f1); color: #106a49; }
.tag.warn { background: var(--color-warning-bg, #fff7e5); color: #8c5c08; }
.verdict.issue { color: var(--color-danger, #a52e29); font-weight: 600; }
.verdict.no_issue { color: var(--color-success, #16845b); }
.hit-message { margin-top: 2px; }
.evidence-label { margin: 0; padding-top: 8px; border-top: 1px dashed var(--border-2, #e8e8e8); }
</style>
