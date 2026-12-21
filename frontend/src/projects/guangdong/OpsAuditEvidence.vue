<template>
  <section class="eval-evidence" :class="{ 'has-photo': hasImages }" aria-label="判定依据">
    <div class="case-side">
      <header class="case-meta">
        <div class="case-meta-main">
          <span class="order-code">{{ order.working_order_code || '—' }}</span>
          <span v-if="order.station_name" class="case-meta-strong">{{ order.station_name }}</span>
          <span v-if="caseTable" class="case-meta-strong" :title="caseTable">{{ tableLabel(caseTable) }}</span>
          <span v-for="text in metaItems" :key="text" class="case-meta-text">{{ text }}</span>
        </div>
        <span v-if="caseTag" class="case-tag" :title="caseTag">{{ caseTag }}</span>
      </header>

      <!-- 要判断的问题放在依据上方：图片识别用随案例下发的规则问题，规则类清单按类别给出。
           图片案例的对照与审核结论在判定提交后才揭晓。 -->
      <section v-if="question" class="question-card">
        <span class="eyebrow">要判断的问题</span>
        <p class="question-text">{{ question }}</p>
      </section>
    </div>

    <section v-if="photoSection" class="evidence-card photo-card">
      <div class="card-head">
        <h4>现场照片<span class="card-count">{{ imageTotal }}</span></h4>
        <span v-if="hasImages" class="card-hint">点击放大 · 滚轮缩放</span>
      </div>
      <!-- 多点校准没有曲线截图时，下面的照片不是规则要读的曲线图：接口给一句说明，写明它们是什么。 -->
      <p v-if="attachment && attachment.notice" class="card-notice">{{ attachment.notice }}</p>
      <div v-if="activePhoto" class="photo-stage">
        <button type="button" class="photo-main"
                :disabled="!activePhoto.url" :title="activePhoto.url ? (activePhoto.filename || '点击放大') : undefined"
                @click="openLightbox(activeIndex)">
          <img v-if="activePhoto.url" :src="activePhoto.url" :alt="activePhoto.filename || '现场照片'" />
          <span v-else-if="activePhoto.url === ''" class="photo-missing">照片加载失败（{{ shortSha(activePhoto.sha256) }}…）</span>
          <span v-else class="photo-loading" role="status" aria-label="正在加载照片"></span>
        </button>
        <div class="photo-caption">
          <span>{{ activePhoto.filename || '现场照片' }}</span>
          <span v-if="images.length > 1" class="case-meta-text">{{ activeIndex + 1 }} / {{ images.length }}</span>
        </div>
        <div v-if="images.length > 1" class="photo-thumbs">
          <button v-for="(photo, index) in images" :key="photo.sha256" type="button" class="photo-thumb"
                  :class="{ active: index === activeIndex }"
                  :aria-label="`第 ${index + 1} 张：${photo.filename || '现场照片'}`"
                  :aria-pressed="index === activeIndex" @click="activeIndex = index">
            <img v-if="photo.url" :src="photo.url" alt="" loading="lazy" />
            <span v-else class="photo-thumb-blank" aria-hidden="true"></span>
          </button>
        </div>
      </div>
      <div v-else class="no-photo">
        <svg class="empty-icon" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M4 8a2 2 0 0 1 2-2h3l1.6 2H18a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z" />
          <path d="m9.6 11.4 4.8 4.8M14.4 11.4l-4.8 4.8" />
        </svg>
        <!-- 照片有、只是还没取回来时，标题要这么说：写成"没有照片"会让人以为工单没传图。 -->
        <p class="no-photo-title">{{ imageMissingCount ? '照片尚未封存' : '该案例没有可用的照片' }}</p>
        <p class="no-photo-text">{{ noPhotoText }}</p>
      </div>
      <p v-if="imageMissingCount" class="card-note">
        {{ imageMissingCount }} 张照片尚未封存，无法显示：在「评分结果」页的图片识别评测里点「封存照片」，完成后重新打开本条。
      </p>
    </section>

    <div class="case-side">
      <section v-if="field" class="evidence-card">
        <div class="card-head">
          <h4>量程比对</h4>
          <span class="card-hint">{{ field.form_name || field.table }} · {{ field.field_label || field.field }}</span>
        </div>
        <div class="range-row">
          <div class="range-cell">
            <span class="range-label">实测值</span>
            <span class="range-value mono">{{ display(field.raw_value) }}</span>
          </div>
          <div class="range-cell">
            <span class="range-label">配置量程</span>
            <span class="range-value mono">{{ field.expected_range ? rangeText(field.expected_range) : '未配置（不做阈值比对）' }}</span>
          </div>
          <span :class="['verdict-badge', field.check_status]">{{ statusLabel(field.check_status) }}</span>
          <span class="range-device">设备 {{ field.device_model || '—' }} / {{ field.brand || '—' }}</span>
        </div>
      </section>

      <section v-if="formRows.length" class="evidence-card">
        <div class="card-head">
          <h4>表单填写值<span class="card-count">{{ formRows.length }}</span></h4>
          <!-- 表名已在上方元信息里给出时不重复；只有跨表字段才在这里再标一次。 -->
          <span v-if="singleTable && singleTable !== evidence.case?.table" class="case-tag" :title="singleTable">{{ tableLabel(singleTable) }}</span>
          <template v-if="otherRows.length > FORM_LIMIT">
            <input v-model.trim="formFilter" type="search" class="card-filter" aria-label="筛选表单字段" placeholder="筛选字段" />
            <button type="button" class="text-btn" :aria-expanded="formExpanded" @click="formExpanded = !formExpanded">
              {{ formExpanded ? '收起' : `展开其余 ${otherRows.length - FORM_LIMIT} 项` }}
            </button>
          </template>
        </div>
        <!-- 规则要比对的字段单列成组、不折叠：判断时先看它们（说法由规则自己给出，如"示值流量 · 85% 点"）。 -->
        <div v-if="visibleFocusRows.length" class="focus-block">
          <span class="block-title">规则要比对的字段</span>
          <dl class="value-grid">
            <div v-for="row in visibleFocusRows" :key="row.key" class="value-row is-focus">
              <dt>
                <span class="value-name">{{ row.label || row.name }}</span>
                <small v-if="rowCode(row)" class="value-code mono">{{ rowCode(row) }}</small>
              </dt>
              <dd class="mono">{{ row.value }}</dd>
            </div>
          </dl>
        </div>
        <template v-if="visibleOtherRows.length">
          <span v-if="visibleFocusRows.length" class="block-title block-title-plain">其他字段</span>
          <dl class="value-grid">
            <!-- 名字与值同行，原始列名单独一行小字：看得懂，也能和源系统的列对上；没有登记的列只显示原名。 -->
            <div v-for="row in visibleOtherRows" :key="row.key" class="value-row">
              <dt>
                <span class="value-name">{{ row.label || row.name }}</span>
                <small v-if="rowCode(row)" class="value-code mono">{{ rowCode(row) }}</small>
              </dt>
              <dd class="mono">{{ row.value }}</dd>
            </div>
          </dl>
        </template>
        <p v-else-if="formFilter" class="card-note">没有匹配「{{ formFilter }}」的字段</p>
      </section>

      <section v-if="remarks && remarks.length" class="evidence-card">
        <div class="card-head"><h4>表单填写说明<span class="card-count">{{ remarks.length }}</span></h4></div>
        <dl class="value-grid">
          <div v-for="note in remarks" :key="note.field" class="value-row">
            <dt :title="fieldLabels[note.field] ? note.field : null">{{ fieldLabels[note.field] || note.label }}</dt>
            <dd>{{ note.value }}</dd>
          </div>
        </dl>
      </section>

      <!-- 以下区块在抽检模式下由父组件判定提交后才显示（reveal=true）。 -->
      <template v-if="reveal">
        <section v-if="outcome" class="evidence-card outcome-card" :class="`is-${outcome.tone}`">
          <div class="card-head"><h4>判定对照</h4><span class="card-hint">自动审核结论取自该项清单的输出去向</span></div>
          <p class="outcome-text">{{ outcome.text }}</p>
          <div class="compare-grid">
            <div class="compare-cell">
              <span class="compare-label">自动审核</span>
              <span>{{ auditConclusion(kind) }}</span>
            </div>
            <div v-if="prelabel && prelabel.prelabel" class="compare-cell">
              <span class="compare-label">盲评预标</span>
              <span>{{ labelText(prelabel.prelabel.label) }}</span>
              <p v-if="prelabel.prelabel.reason" class="compare-note">{{ prelabel.prelabel.reason }}</p>
            </div>
            <div class="compare-cell">
              <span class="compare-label">你的判定</span>
              <span>{{ labelText(label.label) }}</span>
              <p v-if="label.note" class="compare-note">{{ label.note }}</p>
            </div>
          </div>
          <p v-if="prelabel && prelabel.prelabel" class="outcome-note" :class="{ disagree: prelabel.agree === false }">
            预标{{ prelabel.agree === null ? '为待定，与你的判定无可比结论'
              : (prelabel.agree ? '与你的判定一致' : '与你的判定不一致') }}
          </p>
        </section>

        <section v-if="ruleHits && ruleHits.length" class="evidence-card">
          <div class="card-head"><h4>规则命中<span class="card-count">{{ ruleHits.length }}</span></h4></div>
          <ul class="hit-list">
            <li v-for="(hit, index) in ruleHits" :key="index">
              <div class="hit-head">
                <span class="case-tag mono">{{ hit.rule_id }}</span>
                <span class="tag soft">{{ hit.assessment || '未分类' }}</span>
                <span v-if="hit.severity" class="tag soft">严重度 {{ hit.severity }}</span>
              </div>
              <p class="hit-message">{{ hit.message }}</p>
              <dl v-if="hitEntries(hit).length" class="value-grid compact">
                <div v-for="entry in hitEntries(hit)" :key="entry.key" class="value-row">
                  <dt>{{ entry.label }}</dt><dd class="mono" :title="entry.title">{{ entry.title ? tableLabel(entry.title) : entry.value }}</dd>
                </div>
              </dl>
              <ul v-if="hit.evidence && hit.evidence.remarks" class="inline-list">
                <li v-for="note in hit.evidence.remarks" :key="note.field">{{ note.label }}：{{ note.value }}</li>
              </ul>
            </li>
          </ul>
        </section>

        <section v-if="diagnostics && diagnostics.length" class="evidence-card">
          <div class="card-head"><h4>技术诊断</h4><span class="card-hint">不计入工单问题</span></div>
          <ul class="hit-list">
            <li v-for="(hit, index) in diagnostics" :key="index">
              <span class="case-tag mono">{{ hit.rule_id }}</span>{{ hit.message }}
            </li>
          </ul>
        </section>

        <section v-if="finalItems && finalItems.length" class="evidence-card">
          <div class="card-head"><h4>生产审核结论<span class="card-count">{{ finalItems.length }}</span></h4></div>
          <ul class="hit-list">
            <li v-for="(item, index) in finalItems" :key="index">
              <div class="hit-head">
                <span :class="['tag', item.status === 'reported' ? 'ok' : 'warn']">
                  {{ item.status === 'reported' ? '进入最终清单' : '被语义复核清除' }}
                </span>
                <span class="case-tag mono">{{ item.rule_id }}</span>
              </div>
              <p class="hit-message">{{ item.message }}</p>
              <p v-if="item.semantic_reason" class="compare-note">清除理由：{{ item.semantic_reason }}</p>
              <p v-if="item.human_decision" class="compare-note">人工裁决：{{ item.human_decision === 'include' ? '纳入' : '排除' }}</p>
            </li>
          </ul>
        </section>
      </template>

      <p v-if="label" class="evidence-label">
        当前标签：<strong>{{ labelText(label.label) }}</strong>
        <span v-if="label.source === 'human_feedback'" class="case-meta-text">（人工判定 {{ label.recorded_at }}）</span>
        <span v-if="label.note" class="case-meta-text"> · {{ label.note }}</span>
      </p>
    </div>

    <!-- 页内放大：复用共享灯箱（滚轮缩放、拖动、左右切图），不跳转、不新开标签页。 -->
    <ImageLightbox v-model:visible="lightboxVisible" :images="lightboxImages" :start-index="activeIndex" />
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import ImageLightbox from '@/components/ImageLightbox.vue'
import {
  auditAgreement, auditConclusion, formValueRows, kindQuestion, labelText,
} from './opsAuditEvaluationPresentation.js'

const props = defineProps({
  evidence: { type: Object, default: () => ({}) },
  // 抽检模式：判定提交前只显示照片、规则问题与表单值，之后才揭晓识别与复核结论。
  reveal: { type: Boolean, default: true },
  // 清单类别与预标结论：用于判定后的对照（自动审核、盲评预标、人工判定）。
  kind: { type: String, default: '' },
  prelabel: { type: Object, default: null },
})

// 规则要比对的字段始终显示；其余字段超过这个数就折叠：原始 RF 表单常有几十列。
const FORM_LIMIT = 8

const field = computed(() => props.evidence.field || null)
const order = computed(() => props.evidence.order || {})
const remarks = computed(() => props.evidence.remarks || [])
const ruleHits = computed(() => props.evidence.rule_hits || [])
const diagnostics = computed(() => props.evidence.diagnostics || [])
const finalItems = computed(() => props.evidence.final_items || [])
const label = computed(() => props.evidence.label || null)
const ruleQuestion = computed(() => props.evidence.rule_question || '')
// 规则类清单的案例不带规则问题：按清单类别给出要判断的问题，否则依据上方没有一句话说明要核对什么。
const question = computed(() => ruleQuestion.value || kindQuestion(props.kind))
const attachment = computed(() => props.evidence.attachment || null)
const photoSection = computed(() => Array.isArray(props.evidence.images))
// 照片地址由父组件按封存哈希取回后挂进 image_urls：组件自己不请求，也不使用附件原始地址。
// 值未到（undefined）表示仍在取图，空串表示取图失败。
const imageUrlsOf = sha256 => {
  const urls = props.evidence.image_urls || {}
  return Object.hasOwn(urls, sha256) ? urls[sha256] : undefined
}
const images = computed(() => (props.evidence.images || []).map(photo => ({
  ...photo,
  url: imageUrlsOf(photo.sha256),
})))
const hasImages = computed(() => images.value.length > 0)
const imageTotal = computed(() => images.value.length + (props.evidence.image_missing_count || 0))
const imageMissingCount = computed(() => props.evidence.image_missing_count || 0)
const activeIndex = ref(0)
watch(images, () => { activeIndex.value = 0 })
const activePhoto = computed(() => images.value[activeIndex.value] || images.value[0] || null)

// 表单与字段的中文名由接口按字典给出（键是原始名称）；没有登记的保持原名，不自行推断。
const tableLabels = computed(() => props.evidence.table_labels || {})
const fieldLabels = computed(() => props.evidence.field_labels || {})
const tableLabel = table => tableLabels.value[table] || table
const caseTable = computed(() => (props.evidence.case?.table ? tableLabel(props.evidence.case.table) : ''))
const metaItems = computed(() => [order.value.operation_unit, order.value.order_type,
  order.value.maintenance_type, order.value.finish_time ? `完成 ${order.value.finish_time}` : ''].filter(Boolean))
const caseTag = computed(() => {
  if (attachment.value) {
    // 照片卡片已标出文件名：有照片可看时这里不再重复一遍。
    if (hasImages.value && attachment.value.filename) return ''
    // 没有曲线截图的多点案例没有文件名：写明情况，不把"表名:(无曲线图片)"这样的内部标识直接给用户看。
    return attachment.value.filename || attachment.value.label || attachment.value.identity || ''
  }
  const source = props.evidence.case || {}
  return source.field ? `${source.table}.${source.field}` : (source.rule_id || '')
})
const noPhotoText = computed(() => {
  const info = attachment.value
  if (info?.notice) {
    // 补存入口写在照片卡片下方的提示里（见 imageMissingCount），这里只说明为什么没有照片。
    return imageMissingCount.value
      ? '这张表单下上传的照片尚未封存。'
      : '这张表单下没有上传图片附件。请依据规则问题与表单填写值判断；无法判断时选「待定」。'
  }
  const identity = info?.identity
  return `附件记录：${identity || '（未记录附件）'}。没有照片可核对，请依据规则问题与表单填写值判断；无法判断时选「待定」。`
})

const formRows = computed(() => formValueRows(props.evidence.form_values, fieldLabels.value,
  (props.evidence.form_focus || []).map(entry => entry.key)))
const focusRows = computed(() => formRows.value.filter(row => row.focus))
const otherRows = computed(() => formRows.value.filter(row => !row.focus))
const formFilter = ref('')
const formExpanded = ref(false)
const tables = computed(() => [...new Set(formRows.value.map(row => row.table).filter(Boolean))])
const singleTable = computed(() => (tables.value.length === 1 ? tables.value[0] : ''))
// 原始列名单独一行：有中文名时才写出原名；跨表的字段带上中文表名，便于和源系统的列对上。
const rowCode = row => [row.table && !singleTable.value ? tableLabel(row.table) : '', row.label ? row.name : '']
  .filter(Boolean).join(' · ')
const matchesFilter = (row, keyword) => !keyword || row.key.toLowerCase().includes(keyword)
  || row.value.toLowerCase().includes(keyword) || row.label.includes(keyword)
// 筛选时两组都按关键词过滤；折叠只收起其余字段，要比对的字段始终显示。
const visibleFocusRows = computed(() => {
  const keyword = formFilter.value.toLowerCase()
  return keyword ? focusRows.value.filter(row => matchesFilter(row, keyword)) : focusRows.value
})
const visibleOtherRows = computed(() => {
  const keyword = formFilter.value.toLowerCase()
  const rows = otherRows.value.filter(row => matchesFilter(row, keyword))
  return keyword || formExpanded.value ? rows : rows.slice(0, FORM_LIMIT)
})

// 人工给出明确判定后才有对照：未判定不下结论。
const humanDecided = computed(() => label.value && label.value.source === 'human_feedback'
  && ['issue', 'no_issue', 'unknown'].includes(label.value.label))
const outcome = computed(() => (humanDecided.value && props.kind ? auditAgreement(props.kind, label.value.label) : null))

const lightboxVisible = ref(false)
const lightboxImages = computed(() => images.value.filter(photo => photo.url)
  .map(photo => ({ src: photo.url, alt: photo.filename || '现场照片' })))
const openLightbox = index => {
  if (!images.value[index]?.url) return
  activeIndex.value = index
  lightboxVisible.value = true
}

// 规则命中证据里的常见键用中文名，其余保留原始键名；布尔值与已知的状态枚举也写成可读文案。
const HIT_LABELS = {
  expected_range: '量程', observed_value: '实测', brand: '品牌', rf_table: '表单', field: '字段',
  reason: '原因', device_model: '型号', violations: '违规项',
  severity: '严重度', field_label: '字段名称', measured: '实测值', needs_semantic_review: '需语义复核',
  pollutant_type: '污染物', table: '表单', status: '状态',
}
const HIT_VALUES = { candidate_issue: '候选问题' }

const display = value => (value === null || value === undefined || value === '' ? '（空）' : String(value))
const statusLabel = status => ({ issue: '规则判为越界', no_issue: '规则判为正常' }[status] || '未比对')
const rangeText = range => {
  if (!range) return '—'
  if (range.text) return `${range.text}${range.unit ? ` ${range.unit}` : ''}`
  if (range.min != null && range.max != null) return `${range.min}–${range.max} ${range.unit || ''}`.trim()
  // 单边量程带运算符（如采样管温度 <=50 ℃）：上下限哪个有用哪个；只写一个数会让人分不清是上限还是目标值。
  if (range.operator && (range.min != null || range.max != null)) {
    return `${range.operator} ${range.min ?? range.max} ${range.unit || ''}`.trim()
  }
  return `${range.min ?? range.max ?? '—'} ${range.unit || ''}`.trim()
}
const shortSha = value => String(value || '').slice(0, 8)
const hitValueText = value => {
  if (value === true) return '是'
  if (value === false) return '否'
  if (typeof value === 'object') return JSON.stringify(value)
  return HIT_VALUES[value] || String(value)
}
const hitEntries = hit => Object.entries(hit.evidence || {})
  .filter(([key, value]) => value !== null && value !== undefined && value !== '' && key !== 'remarks')
  .map(([key, value]) => ({ key, label: HIT_LABELS[key] || key,
    // 规则证据里的表名同样显示中文表单名（原始表名放在悬停提示里）。
    value: hitValueText(value), title: key === 'rf_table' ? hitValueText(value) : null }))
  .slice(0, 8)
</script>

<style scoped>
.eval-evidence {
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
}
/* 宽屏且有照片：照片在左、规则问题与表单值在右，照片随右侧内容滚动而停在原处。 */
@media (min-width: 1400px) {
  .eval-evidence.has-photo {
    grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr);
    grid-template-areas: "photo head" "photo tail";
    align-items: start;
  }
  .eval-evidence.has-photo > .photo-card { grid-area: photo; position: sticky; top: calc(var(--oa-tabs-h, 43px) + 8px); }
  .eval-evidence.has-photo > .case-side:first-child { grid-area: head; }
  .eval-evidence.has-photo > .case-side:last-of-type { grid-area: tail; }
}
.case-side { display: grid; gap: 12px; min-width: 0; align-content: start; grid-template-columns: minmax(0, 1fr); }
.case-meta { display: flex; align-items: flex-start; justify-content: space-between; gap: 8px 12px; flex-wrap: wrap; }
.case-meta-main { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 12px; min-width: 0; }
.order-code { font-family: var(--font-mono, ui-monospace, Consolas, monospace); font-size: 14px; font-weight: 600; letter-spacing: 0.01em; }
.case-meta-strong { font-weight: 600; }
.case-meta-text { color: var(--oa-muted); font-size: 12px; }
.case-tag { display: inline-block; max-width: 100%; padding: 1px 8px; border: 1px solid var(--oa-line); border-radius: var(--radius-pill, 999px); font-size: 12px; color: var(--oa-muted); overflow-wrap: anywhere; }
.mono { font-family: var(--font-mono, ui-monospace, Consolas, monospace); }

.question-card { padding: 12px 16px; border: 1px solid var(--color-primary-ring, rgba(24, 144, 255, 0.12)); border-radius: var(--radius-lg, 8px); background: var(--oa-accent-bg); }
.eyebrow { display: block; margin-bottom: 2px; font-size: 12px; font-weight: 600; color: #096dd9; letter-spacing: 0.02em; }
.question-text { margin: 0; font-size: 16px; font-weight: 600; line-height: 1.6; }

.evidence-card { padding: 14px 16px; border: 1px solid var(--oa-line); border-radius: var(--radius-lg, 8px); background: var(--bg-container, #fff); min-width: 0; }
.card-head { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; margin-bottom: 10px; }
.card-head h4 { display: inline-flex; align-items: center; gap: 6px; margin: 0; font-size: 13px; font-weight: 600; color: var(--text-1, #333); }
.card-count { padding: 0 7px; border-radius: var(--radius-pill, 999px); background: var(--bg-muted, #f2f3f5); font-size: 12px; font-weight: 500; color: var(--oa-muted); font-variant-numeric: tabular-nums; }
.card-hint { margin-left: auto; font-size: 12px; color: var(--oa-muted); }
.card-note { margin: 8px 0 0; font-size: 12px; color: var(--oa-warning); }
.card-notice { margin: 0 0 10px; padding: 8px 12px; border: 1px solid var(--color-primary-ring, rgba(24, 144, 255, 0.12)); border-radius: var(--radius-md, 6px); background: var(--oa-accent-bg); font-size: 13px; line-height: 1.6; }
.card-filter { height: var(--control-h-md, 32px); margin-left: auto; padding: 0 10px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); font: inherit; font-size: 13px; color: var(--text-1, #333); background: var(--bg-container, #fff); }
.card-filter:focus { outline: none; border-color: var(--oa-accent); box-shadow: 0 0 0 3px var(--color-primary-ring, rgba(24, 144, 255, 0.12)); }
.text-btn { border: none; background: none; padding: 4px 6px; font: inherit; font-size: 13px; color: var(--oa-accent-text); cursor: pointer; border-radius: var(--radius-sm, 4px); }
.text-btn:hover { background: var(--oa-accent-bg); }

.photo-stage { display: grid; gap: 8px; }
.photo-main { display: grid; place-items: center; width: 100%; min-height: 240px; padding: 0; overflow: hidden; border: 1px solid var(--oa-line); border-radius: var(--radius-md, 6px); background: var(--bg-muted, #f8fafc); cursor: zoom-in; }
.photo-main:disabled { cursor: default; }
.photo-main img { display: block; max-width: 100%; max-height: max(280px, calc(100vh - 340px)); object-fit: contain; }
.photo-missing { padding: 32px; color: var(--oa-muted); font-size: 13px; }
.photo-loading { display: block; width: 70%; height: 200px; border-radius: var(--radius-md, 6px); background: var(--bg-hover, #f0f0f0); animation: evidence-pulse 1.4s ease-in-out infinite; }
.photo-caption { display: flex; align-items: center; justify-content: space-between; gap: 12px; font-size: 12px; color: var(--oa-muted); overflow-wrap: anywhere; }
.photo-thumbs { display: flex; flex-wrap: wrap; gap: 8px; }
.photo-thumb { width: 72px; height: 54px; padding: 0; overflow: hidden; border: 2px solid transparent; border-radius: var(--radius-md, 6px); background: var(--bg-muted, #f8fafc); cursor: pointer; }
.photo-thumb img { display: block; width: 100%; height: 100%; object-fit: cover; }
.photo-thumb-blank { display: block; width: 100%; height: 100%; background: var(--bg-hover, #f0f0f0); }
.photo-thumb.active { border-color: var(--oa-accent); }
.photo-thumb:focus-visible, .photo-main:focus-visible { outline: none; box-shadow: 0 0 0 3px var(--color-primary-ring, rgba(24, 144, 255, 0.12)); }
.no-photo { display: grid; justify-items: start; gap: 4px; padding: 18px; border: 1px dashed var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-muted, #f8fafc); }
.empty-icon { width: 28px; height: 28px; margin-bottom: 4px; fill: none; stroke: var(--text-3, #999); stroke-width: 1.5; stroke-linecap: round; stroke-linejoin: round; }
.no-photo-title { margin: 0; font-size: 14px; font-weight: 600; }
.no-photo-text { margin: 0; font-size: 13px; color: var(--oa-muted); overflow-wrap: anywhere; }
@keyframes evidence-pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.55; } }

/* 名字与值同行的两栏行：卡片窄时单列，证据区占满宽时才排成多列。 */
.value-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 0 24px; margin: 0; }
.value-grid.compact { grid-template-columns: repeat(auto-fill, minmax(200px, 1fr)); gap: 0 18px; }
.value-row { display: grid; grid-template-columns: minmax(0, 46%) minmax(0, 1fr); column-gap: 12px; padding: 7px 0; border-top: 1px solid var(--oa-line-soft); }
.value-row:first-child { border-top: none; }
.value-row dt { min-width: 0; font-size: 13px; line-height: 1.5; color: var(--text-1, #333); overflow-wrap: anywhere; }
.value-row dd { margin: 0; min-width: 0; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
.value-code { display: block; margin-top: 1px; font-size: 12px; font-weight: 400; color: var(--oa-muted); overflow-wrap: anywhere; }

/* 规则要比对的字段：浅色底的一组，值加重，与其余字段分开。 */
.focus-block { margin-bottom: 4px; padding: 8px 12px 4px; border: 1px solid var(--color-primary-ring, rgba(24, 144, 255, 0.12)); border-radius: var(--radius-md, 6px); background: var(--oa-accent-bg); }
.focus-block .value-row { padding: 5px 0; }
.focus-block .value-row dd { font-size: 14px; font-weight: 600; }
.block-title { display: block; margin-bottom: 2px; font-size: 12px; font-weight: 600; color: var(--oa-accent-text); }
.block-title-plain { margin: 10px 0 0; font-weight: 500; color: var(--oa-muted); }

.range-row { display: flex; align-items: center; flex-wrap: wrap; gap: 12px 20px; }
.range-cell { display: grid; gap: 2px; }
.range-label { font-size: 12px; color: var(--oa-muted); }
.range-value { font-size: 16px; font-weight: 600; }
.verdict-badge { padding: 2px 10px; border-radius: var(--radius-pill, 999px); font-size: 12px; font-weight: 600; }
.verdict-badge.issue { background: var(--oa-danger-bg); color: var(--oa-danger); }
.verdict-badge.no_issue { background: var(--oa-success-bg); color: var(--oa-success); }
.range-device { font-size: 12px; color: var(--oa-muted); }

.outcome-text { margin: 0 0 10px; font-size: 15px; font-weight: 600; }
.outcome-card.is-success .outcome-text { color: var(--oa-success); }
.outcome-card.is-danger .outcome-text { color: var(--oa-danger); }
.compare-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px 18px; padding-top: 10px; border-top: 1px solid var(--oa-line-soft); }
.compare-cell { display: grid; gap: 2px; align-content: start; }
.compare-label { font-size: 12px; color: var(--oa-muted); }
.compare-cell > span:nth-child(2) { font-weight: 600; }
.compare-note { margin: 0; font-size: 12px; color: var(--oa-muted); overflow-wrap: anywhere; }
.outcome-note { margin: 10px 0 0; padding: 6px 10px; border-radius: var(--radius-md, 6px); background: var(--oa-success-bg); color: var(--oa-success); font-size: 13px; }
.outcome-note.disagree { background: var(--oa-warning-bg); color: var(--oa-warning); }

.hit-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; }
.hit-list > li + li { padding-top: 10px; border-top: 1px solid var(--oa-line-soft); }
.hit-head { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.hit-message { margin: 4px 0; }
.inline-list { margin: 6px 0 0; padding: 0; list-style: none; display: grid; gap: 2px; font-size: 12px; color: var(--oa-muted); }
.tag { display: inline-block; padding: 1px 8px; border-radius: var(--radius-pill, 999px); background: var(--bg-muted, #f2f3f5); font-size: 12px; color: var(--oa-muted); }
.tag.soft { background: var(--bg-muted, #f2f3f5); }
.tag.ok { background: var(--oa-success-bg); color: var(--oa-success); }
.tag.warn { background: var(--oa-warning-bg); color: var(--oa-warning); }

.evidence-label { margin: 0; padding-top: 10px; border-top: 1px dashed var(--oa-line); font-size: 13px; }
</style>
