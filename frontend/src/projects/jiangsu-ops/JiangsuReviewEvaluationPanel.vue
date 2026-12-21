<template>
  <div class="review-evaluation-panel" :class="{ 'embedded-mode': embedded }">
    <header class="panel-bar" :class="{ 'embedded-toolbar': embedded }">
      <div class="bar-main">
        <h2 v-if="!embedded" class="page-title">研判评测</h2>
        <template v-if="dataset">
          <span class="dataset-name" :title="dataset.name">{{ dataset.name || '未命名' }}</span>
          <span class="dataset-meta">{{ datasetMetaText }}</span>
        </template>
        <span v-else class="dataset-meta">选一批历史研判：专家先独立盲标，全部标注后评分，再揭示 AI 结论</span>
      </div>
      <div class="bar-tools">
        <label class="tool-label">场景
          <select v-model="scene" class="select scene-select" aria-label="评测场景" @change="changeScene">
            <option v-for="(meta, key) in SCENES" :key="key" :value="key">{{ meta.label }}</option>
          </select>
        </label>
        <select v-model="datasetId" class="select" aria-label="选择评测批次" @change="selectDataset">
          <option value="">选择评测批次…</option>
          <option :value="NEW_BATCH">＋ 新建盲标批次</option>
          <option v-for="entry in datasets" :key="entry.dataset_id" :value="entry.dataset_id">{{ datasetLabel(entry) }}</option>
        </select>
        <button type="button" class="icon-btn" :disabled="loading" title="刷新" aria-label="刷新" @click="refresh">
          <svg class="refresh-icon" :class="{ spinning: loading }" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M20 11a8 8 0 1 0-2.6 6" />
            <path d="M20 5v6h-6" />
          </svg>
        </button>
      </div>
    </header>

    <p v-if="error" class="alert" role="alert">
      <svg class="alert-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 8v5M12 16.5v.5M10.3 4.2 2.6 18a2 2 0 0 0 1.7 3h15.4a2 2 0 0 0 1.7-3L13.7 4.2a2 2 0 0 0-3.4 0z" /></svg>
      <span class="alert-text">{{ error }}</span>
      <button type="button" class="text-btn" aria-label="关闭提示" @click="error = ''">关闭</button>
    </p>

    <div class="flow-strip">
      <JiangsuReviewStepper class="pipeline" :steps="steps" @select="goStep" />
    </div>

    <nav class="tabs" role="tablist">
      <button v-for="item in TABS" :key="item.id" type="button" role="tab"
              :aria-selected="tab === item.id" :class="{ active: tab === item.id }"
              @click="switchTab(item.id)">
        {{ item.label }}<span v-if="item.id === 'labeling' && counts.pending" class="tab-count">{{ counts.pending }}</span>
      </button>
    </nav>

    <!-- 第一步：从历史研判里选样本，冻结成盲标批次 -->
    <section v-if="tab === 'sources'" class="tab-body">
      <div class="sources-layout">
        <aside class="card source-pick" aria-label="可选的历史研判">
          <div class="card-head">
            <h3>可选的历史研判</h3>
            <span class="card-hint">仅列已归档并有人工复核动作的版本；列表不含 AI 结论与原人工结论</span>
          </div>
          <input v-model.trim="sourceFilter" type="search" class="card-filter" :placeholder="`按${sceneMeta.subject}筛选`" aria-label="筛选历史研判" />
          <ul class="pick-list" role="list">
            <li v-for="source in filteredSources" :key="sourceKey(source)">
              <label class="pick-item" :class="{ checked: isSelected(source) }">
                <input type="checkbox" :checked="isSelected(source)" @change="toggleSource(source, $event)" />
                <span class="pick-main">
                  <span class="mono pick-subject">{{ source.subject_id }}</span>
                  <span class="pick-meta">版本 {{ source.version }} · {{ formatDate(source.updated_at) }}</span>
                </span>
              </label>
            </li>
          </ul>
          <p v-if="!filteredSources.length" class="empty-inline">{{ sources.length ? '没有匹配的历史研判。' : `没有已归档且含人工复核动作的「${sceneMeta.label}」记录；没有足够此类样本时，不能用这些统计评估业务准确率。` }}</p>
          <button v-if="!sourcesExhausted" type="button" class="btn" :disabled="sourceLoading" @click="loadMore">{{ sourceLoading ? '读取中…' : '加载更多' }}</button>
        </aside>

        <div class="source-side">
          <section class="card">
            <div class="card-head"><h3>冻结为盲标批次</h3><span class="card-hint">一批 1 到 {{ MAX_ITEMS }} 例</span></div>
            <p class="muted">冻结后证据按内容快照留存。标注时只看到脱敏后的结构化证据，AI 结论在整批评分后才揭示。</p>
            <label class="field">
              <span>批次名称</span>
              <input v-model="batchName" type="text" class="input wide" maxlength="80" aria-label="批次名称" />
            </label>
            <div class="action-row">
              <span class="muted">已选 {{ selected.length }} 例</span>
              <button type="button" class="btn btn-primary" :disabled="!canFreeze || freezing" @click="freeze">
                {{ freezing ? '冻结中…' : '冻结为盲标批次' }}
              </button>
            </div>
          </section>

          <section class="card">
            <div class="card-head"><h3>已有批次</h3><span class="card-hint">{{ datasets.length }} 个</span></div>
            <div v-if="datasets.length" class="table-wrap">
              <table class="table">
                <thead><tr><th>批次</th><th class="num">案例</th><th class="num">已标</th><th>状态</th><th></th></tr></thead>
                <tbody>
                  <tr v-for="entry in datasets" :key="entry.dataset_id">
                    <td class="wrap">{{ entry.name }}</td>
                    <td class="num">{{ entry.total }}</td>
                    <td class="num">{{ entry.labeled }}</td>
                    <td><span :class="['status-badge', `tone-${entryState(entry).tone}`]">{{ entryState(entry).label }}</span></td>
                    <td><button type="button" class="link" @click="openDataset(entry.dataset_id)">打开</button></td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-else class="empty-inline">这个场景还没有批次。</p>
          </section>
        </div>
      </div>
    </section>

    <!-- 第二步：左队列右工作台，吸底判定栏 -->
    <section v-else-if="tab === 'labeling'" class="tab-body">
      <div v-if="!dataset" class="case-empty">
        <h3 class="empty-title">先冻结一个盲标批次</h3>
        <p class="empty-text">从历史研判里选出样本并冻结后，才能逐例盲标。</p>
        <button type="button" class="btn" @click="switchTab('sources')">去选样本</button>
      </div>
      <div v-else class="labeling-layout">
        <aside id="jr-queue" class="queue" aria-label="标注队列">
          <div class="queue-head">
            <span class="queue-title">标注队列</span>
            <span class="queue-meta">已标 {{ dataset.labeled }} / {{ eligible }} 例</span>
          </div>
          <div class="chip-row" role="group" aria-label="按状态筛选">
            <button v-for="filter in QUEUE_FILTERS" :key="filter.id" type="button"
                    :class="['chip', { active: queueFilter === filter.id }]"
                    :aria-pressed="queueFilter === filter.id" @click="queueFilter = filter.id">
              {{ filter.label }}<span class="chip-count">{{ counts[filter.id] }}</span>
            </button>
          </div>
          <ul class="queue-list" role="list">
            <li v-for="item in visibleCases" :key="item.id">
              <button type="button" class="queue-item"
                      :class="{ active: item.id === activeCaseId, done: caseState(item).id === 'done' }"
                      :aria-current="item.id === activeCaseId ? 'true' : null" @click="openCase(item)">
                <span class="queue-item-top">
                  <span :class="['kind-badge', `tone-${caseState(item).tone}`]"><i aria-hidden="true"></i>{{ caseState(item).label }}</span>
                  <span class="queue-item-version">版本 {{ item.version }}</span>
                </span>
                <span class="queue-item-title mono">{{ item.subject_id }}</span>
                <span class="queue-item-reason">{{ item.station || sceneMeta.subject }}<template v-if="item.sop_id"> · {{ item.sop_id }}</template></span>
              </button>
            </li>
          </ul>
          <div v-if="!visibleCases.length" class="queue-empty">
            <template v-if="queueFilter === 'pending' && counts.done">
              <p class="queue-empty-title">待办已清空</p>
              <p class="queue-empty-text">全部可评样本已标注，可以提交评分；切到「已标注」可回看。</p>
            </template>
            <template v-else>
              <p class="queue-empty-title">这个状态下没有案例</p>
              <p class="queue-empty-text">换一个状态筛选。</p>
            </template>
          </div>
        </aside>

        <article class="case-pane">
          <template v-if="activeCase">
            <header class="case-head">
              <div class="case-head-top">
                <div class="case-kinds">
                  <span class="kind-badge tone-info"><i aria-hidden="true"></i>{{ sceneMeta.label }}</span>
                  <span v-if="activeCase.sop_id" class="case-tag mono">{{ activeCase.sop_id }}</span>
                  <span v-if="activeCase.expected" class="kind-badge tone-success"><i aria-hidden="true"></i>已标注：{{ labelText(activeCase.expected) }}</span>
                </div>
                <div class="case-nav">
                  <span class="case-position">第 <b>{{ activeIndex + 1 }}</b> / {{ visibleCases.length }} 例</span>
                  <button type="button" class="icon-btn" :disabled="activeIndex <= 0" title="上一例（←）" aria-label="上一例" @click="stepCase(-1)">
                    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m14.5 6-6 6 6 6" /></svg>
                  </button>
                  <button type="button" class="icon-btn" :disabled="activeIndex >= visibleCases.length - 1" title="下一例（→）" aria-label="下一例" @click="stepCase(1)">
                    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9.5 6 6 6-6 6" /></svg>
                  </button>
                </div>
              </div>
              <h3 class="case-title">
                <span class="mono">{{ activeCase.subject_id }}</span>
                <span v-if="activeCase.station" class="case-station">{{ activeCase.station }}</span>
              </h3>
              <p class="case-reason">
                {{ sceneMeta.subject }} · 版本 {{ activeCase.version }}<template v-if="activeCase.labeled_at"> · 标注于 {{ formatTime(activeCase.labeled_at) }}</template>
              </p>
            </header>

            <section class="question-card">
              <span class="eyebrow">要判断的问题</span>
              <p class="question-text">{{ sceneMeta.question }}</p>
            </section>

            <p v-if="caseError" class="alert" role="alert">
              <span class="alert-text">{{ caseError }}</span>
              <button type="button" class="text-btn" @click="loadCase">重试</button>
            </p>
            <p v-else-if="activeCase.error" class="alert" role="alert">
              <span class="alert-text">证据不可用，不能标注，也不计入指标：{{ activeCase.error }}</span>
            </p>
            <div v-if="caseLoading" class="case-skeleton" role="status" aria-label="正在读取判定依据">
              <span class="skeleton-line wide"></span>
              <span class="skeleton-line"></span>
              <span class="skeleton-block"></span>
              <span class="skeleton-line"></span>
              <span class="skeleton-line short"></span>
            </div>
            <JiangsuReviewEvidence v-else-if="evidence" :evidence="evidence" :scene="scene" :reveal="reveal" />

            <!-- 判定依据没读到时不给判定控件：没看过依据不能下结论。 -->
            <form v-if="!activeCase.error && !caseLoading && !caseError && evidence" class="verdict-form" @submit.prevent="submit">
              <div class="verdict-choices" role="radiogroup" aria-label="判定">
                <label v-for="option in sceneMeta.options" :key="option.value"
                       :class="['choice', `tone-${option.tone}`, { selected: verdict.expected === option.value, locked }]">
                  <input v-model="verdict.expected" type="radio" name="verdict" :value="option.value" :disabled="locked" />
                  <span class="choice-text">
                    <span class="choice-label">{{ option.label }}</span>
                    <span class="choice-hint">{{ option.hint }}</span>
                  </span>
                  <kbd>{{ option.key }}</kbd>
                </label>
              </div>
              <div class="verdict-foot">
                <textarea v-model.trim="verdict.note" class="verdict-note" rows="1" :disabled="locked"
                          aria-label="判定说明（选填）" title="Enter 提交，Shift+Enter 换行"
                          placeholder="判定说明（选填）：一句话写判断依据" @keydown="onNoteKeydown"></textarea>
                <div class="verdict-actions">
                  <button v-if="!locked" ref="submitBtn" type="submit" class="btn btn-primary" :disabled="submitting || !verdict.expected">
                    {{ submitting ? '提交中…' : (verdict.expected ? `判为${labelText(verdict.expected)}` : '请选择判定') }}
                  </button>
                  <button v-else type="button" class="btn btn-primary" :disabled="!canGoNext" title="下一例（→）" @click="stepCase(1)">
                    {{ nextLabel }}
                  </button>
                </div>
                <div class="verdict-status" role="status">
                  <span v-if="reveal" :class="['outcome-chip', `tone-${reveal.outcome.tone}`]">{{ reveal.outcome.text }}</span>
                  <span v-else-if="submitMessage">{{ submitMessage }}</span>
                  <span v-else-if="activeCase.expected" class="outcome-chip tone-success">已标注：{{ labelText(activeCase.expected) }}</span>
                  <span v-else>盲标中：整批评分后才揭示 AI 结论</span>
                  <button v-if="!counts.pending && canScore" type="button" class="text-btn" @click="switchTab('results')">去提交评分</button>
                </div>
              </div>
              <p class="sr-only">快捷键：数字键选择判定，Enter 提交，左右方向键切换案例，说明框内 Shift+Enter 换行。</p>
            </form>
          </template>
          <div v-else class="case-empty">
            <h3 class="empty-title">从左侧队列选择一例</h3>
            <p class="empty-text">先看「要判断的问题」，再核对工单、质控、告警与监测数据，然后给出独立结论。</p>
          </div>
        </article>
      </div>
    </section>

    <!-- 第三步：提交评分，揭示 AI 结论与指标 -->
    <section v-else class="tab-body">
      <div v-if="!dataset" class="case-empty">
        <h3 class="empty-title">先冻结并标注一个批次</h3>
        <p class="empty-text">评分对照的是专家标注与 AI 历史结论；没有标注就不会产生指标。</p>
        <button type="button" class="btn" @click="switchTab('sources')">去选样本</button>
      </div>
      <template v-else>
        <section id="jr-scoring" class="card">
          <div class="card-head"><h3>评分</h3><span class="card-hint">评分不调用模型，也不改动业务审核记录</span></div>
          <template v-if="!scored">
            <p class="muted">全部可评样本（{{ eligible }} 例）标注后才能提交评分；评分在后台执行，完成后统一揭示 AI 结论与指标，批次随即锁定。</p>
            <div class="action-row">
              <button type="button" class="btn btn-primary" :disabled="!canScore || scoring" @click="startScoring">{{ scoring ? '提交中…' : '提交评分' }}</button>
              <span v-if="!canScore && !job" class="muted">还有 {{ eligible - dataset.labeled }} 例未标注</span>
            </div>
            <div v-if="job" class="job-line" role="status">
              <span>{{ job.status === 'queued' ? '排队中' : '评分中' }} {{ Math.round(job.progress || 0) }}%</span>
              <div class="job-progress" :class="{ indeterminate: !job.progress }"><i :style="{ width: `${job.progress || 0}%` }"></i></div>
            </div>
          </template>
          <!-- 已评分却读不到结果（评分记录缺失或暂未同步）时给出提示，不读不存在的指标。 -->
          <p v-else-if="result.run_id" class="notice" role="status">已揭示：共 {{ result.accuracy?.denominator ?? '—' }} 例参与评分，AI 结论见下表。批次已锁定，如需复测请重新冻结。</p>
          <p v-else class="alert-inline" role="alert">批次已标记为已评分，但评分结果暂未读到。请点右上角刷新；仍读不到说明评分记录缺失，需重新冻结批次。</p>
        </section>

        <template v-if="result.run_id">
          <div class="stat-row">
            <div class="stat">
              <span class="stat-value">{{ ratio(result.accuracy) }}</span>
              <span class="stat-label">结论一致率</span>
              <span class="stat-sub">{{ result.accuracy?.denominator ? `${result.accuracy.numerator} / ${result.accuracy.denominator} 例一致` : '暂无可评样本' }}</span>
            </div>
            <div class="stat" :class="{ warn: result.risk?.numerator }">
              <span class="stat-value">{{ ratio(result.risk) }}</span>
              <span class="stat-label">{{ sceneMeta.riskLabel }}率</span>
              <span class="stat-sub">{{ riskSub }}</span>
            </div>
            <div class="stat">
              <span class="stat-value">{{ disagreements }}</span>
              <span class="stat-label">结论不一致</span>
              <span class="stat-sub">其中{{ sceneMeta.riskLabel }} {{ result.risk?.numerator ?? 0 }} 例</span>
            </div>
            <div class="stat">
              <span class="stat-value">{{ ineligibleCount }}</span>
              <span class="stat-label">证据不可用</span>
              <span class="stat-sub">不计入指标</span>
            </div>
          </div>

          <section class="card compare-card">
            <div class="card-head"><h3>逐例对照</h3><span class="card-hint">「回看证据」回到标注页查看判定依据</span></div>
            <div class="chip-row" role="group" aria-label="按对照结论筛选">
              <button v-for="filter in RESULT_FILTERS" :key="filter.id" type="button"
                      :class="['chip', { active: resultFilter === filter.id }]"
                      :aria-pressed="resultFilter === filter.id" @click="resultFilter = filter.id">
                {{ filter.label }}<span class="chip-count">{{ filterRows(result.rows, filter.id).length }}</span>
              </button>
            </div>
            <div v-if="filteredRows.length" class="table-wrap">
              <table class="table">
                <thead>
                  <tr><th>{{ sceneMeta.subject }}</th><th>站点</th><th>专家判定</th><th>AI 原始建议</th><th>对照</th><th>说明</th><th></th></tr>
                </thead>
                <tbody>
                  <tr v-for="row in filteredRows" :key="row.id">
                    <td class="mono wrap">{{ row.subject_id }}</td>
                    <td>{{ row.station || '—' }}</td>
                    <td>{{ row.expected ? labelText(row.expected) : '—' }}</td>
                    <td>{{ row.prediction ? labelText(row.prediction) : '—' }}</td>
                    <td><span :class="['status-badge', `tone-${outcomeOf(scene, row).tone}`]">{{ outcomeOf(scene, row).text }}</span></td>
                    <td class="muted wrap">{{ row.error ? `证据不可用：${row.error}` : (row.note || '—') }}</td>
                    <td><button type="button" class="link" @click="openScoredCase(row)">回看证据</button></td>
                  </tr>
                </tbody>
              </table>
            </div>
            <p v-else class="empty-inline">当前筛选没有案例。</p>
          </section>
        </template>
      </template>
    </section>

    <p v-if="embedded" class="boundary-note">评测只读历史业务记录：标注生成评测版本，不改写工单审核与事件研判结果。</p>
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import JiangsuReviewEvidence from './JiangsuReviewEvidence.vue'
import JiangsuReviewStepper from './JiangsuReviewStepper.vue'
import {
  freezeDataset, getDataset, getEvidence, getJob, getResult, listDatasets, listSources, submitLabel, submitScore,
} from './jiangsuReviewEvaluation.js'
import {
  QUEUE_FILTERS, RESULT_FILTERS, SCENES, caseCounts, caseState, datasetLabel, datasetMeta, defaultQueueFilter,
  filterCases, filterRows, flowSteps, formatDate, formatTime, labelText, nextPendingCase, outcomeOf,
} from './jiangsuReviewEvaluationPresentation.js'

const props = defineProps({
  embedded: { type: Boolean, default: false },
  active: { type: Boolean, default: true },
})
defineEmits(['close'])

const TABS = [
  { id: 'sources', label: '选样本冻结' },
  { id: 'labeling', label: '盲标' },
  { id: 'results', label: '评分结果' },
]
const NEW_BATCH = '__new__'
const MAX_ITEMS = 20
const SOURCE_PAGE = 50
// 数字键选择判定时焦点移到提交按钮，Enter 自然提交。
const EDITABLE_TAGS = new Set(['INPUT', 'TEXTAREA', 'SELECT'])

const loading = ref(false)
const error = ref('')
const scene = ref('order')
const datasets = ref([])
const datasetId = ref('')
const dataset = ref(null)
const tab = ref('sources')

// 选样本
const sources = ref([])
const sourcesExhausted = ref(false)
const sourceLoading = ref(false)
const sourceFilter = ref('')
const selected = ref([])
const batchName = ref('')
const freezing = ref(false)

// 盲标
const queueFilter = ref('pending')
const activeCaseId = ref('')
const evidence = ref(null)
const caseLoading = ref(false)
const caseError = ref('')
const verdict = ref({ expected: '', note: '' })
const submitting = ref(false)
const submitMessage = ref('')
const submitBtn = ref(null)

// 评分
const result = ref({ run_id: null })
const resultFilter = ref('all')
const scoring = ref(false)
const job = ref(null)

const sceneMeta = computed(() => SCENES[scene.value] || SCENES.order)
const cases = computed(() => dataset.value?.cases || [])
const counts = computed(() => caseCounts(cases.value))
// 可评样本 = 全部案例减去证据不可用的；它们全部标注后才能评分。
const eligible = computed(() => (dataset.value ? Math.max(0, dataset.value.total - dataset.value.ineligible) : 0))
const canScore = computed(() => Boolean(dataset.value) && !scored.value && eligible.value > 0
  && dataset.value.labeled >= eligible.value)
const visibleCases = computed(() => filterCases(cases.value, queueFilter.value))
const activeIndex = computed(() => visibleCases.value.findIndex(item => item.id === activeCaseId.value))
const activeCase = computed(() => visibleCases.value[activeIndex.value] || null)
// 是否已评分揭示：以读到的评分结果为准；批次详情的 scored 标记与结果任一成立即锁定，避免两边不一致时
// 一边显示评分表单、一边显示结果。
const scored = computed(() => Boolean(result.value?.run_id || dataset.value?.scored))
// 已标注或已评分的案例锁定：评测版本一经记录就不在该批次里改写。
const locked = computed(() => Boolean(scored.value || activeCase.value?.expected))
const canGoNext = computed(() => activeIndex.value < visibleCases.value.length - 1)
const nextLabel = computed(() => (canGoNext.value ? '下一例' : '已是最后一例'))
const scoreRows = computed(() => Object.fromEntries((result.value.rows || []).map(row => [row.id, row])))
// 揭示对照只在评分后、且当前案例有评分行时给出；盲标期间为 null。
const reveal = computed(() => {
  const row = activeCase.value ? scoreRows.value[activeCase.value.id] : null
  if (!scored.value || !result.value.run_id || !row) return null
  return {
    expected: row.expected, note: row.note, prediction: row.prediction, outcome: outcomeOf(scene.value, row),
    hint: row.risk ? sceneMeta.value.riskHint : '',
  }
})
const steps = computed(() => flowSteps({
  dataset: dataset.value ? { ...dataset.value, scored: scored.value } : null, job: job.value, result: result.value,
}))
const datasetMetaText = computed(() => (dataset.value
  ? datasetMeta(dataset.value, datasets.value.find(entry => entry.dataset_id === datasetId.value))
  : ''))
const queueFilters = computed(() => QUEUE_FILTERS)
const filteredSources = computed(() => {
  const keyword = sourceFilter.value.trim()
  return keyword ? sources.value.filter(source => String(source.subject_id || '').includes(keyword)) : sources.value
})
const canFreeze = computed(() => selected.value.length > 0 && selected.value.length <= MAX_ITEMS
  && Boolean(batchName.value.trim()) && !freezing.value)
const filteredRows = computed(() => filterRows(result.value.rows || [], resultFilter.value))
const disagreements = computed(() => (result.value.rows || []).filter(row => row.status === 'scored' && !row.correct).length)
const ineligibleCount = computed(() => (result.value.rows || []).filter(row => row.status !== 'scored').length)
// 风险率的分母随场景不同，写明是哪一类专家判定。
const riskSub = computed(() => {
  const metric = result.value.risk
  if (!metric || !metric.denominator) return '暂无可评样本'
  return scene.value === 'order'
    ? `专家判不通过 ${metric.denominator} 例中 AI 建议通过 ${metric.numerator} 例`
    : `专家判有数据影响 ${metric.denominator} 例中 AI 判无数据影响 ${metric.numerator} 例`
})

const sourceKey = source => `${source.review_id}:${source.version}`
const isSelected = source => selected.value.some(item => sourceKey(item) === sourceKey(source))
const ratio = metric => (metric && metric.denominator ? `${(100 * metric.numerator / metric.denominator).toFixed(1)}%` : '—')
const defaultBatchName = () => `${sceneMeta.value.label}评测 ${new Date().toLocaleDateString('zh-CN')}`
const entryState = entry => (entry.scored ? { label: '已揭示', tone: 'success' }
  : (entry.labeled >= entry.total - entry.ineligible ? { label: '待评分', tone: 'info' } : { label: '盲标中', tone: 'warning' }))

function fail(exc) {
  error.value = exc && exc.message ? exc.message : String(exc)
}

// 只读失败要提示，但不能让页面停在半截状态：每个动作自己收尾。
async function guarded(fn) {
  loading.value = true
  error.value = ''
  try {
    return await fn()
  } catch (exc) {
    fail(exc)
    return undefined
  } finally {
    loading.value = false
  }
}

async function loadDatasets() {
  datasets.value = (await listDatasets(scene.value)).items || []
}

async function reloadSources() {
  sourceLoading.value = true
  try {
    // 已翻过多页时按已加载的条数重读（接口单次上限 100），勾选只保留仍在列表里的。
    const limit = Math.max(SOURCE_PAGE, Math.min(100, sources.value.length))
    const items = (await listSources(scene.value, 0, limit)).items || []
    selected.value = selected.value.filter(item => items.some(source => sourceKey(source) === sourceKey(item)))
    sources.value = items
    sourcesExhausted.value = items.length < limit
  } finally {
    sourceLoading.value = false
  }
}

async function loadMore() {
  await guarded(async () => {
    sourceLoading.value = true
    try {
      const items = (await listSources(scene.value, sources.value.length, SOURCE_PAGE)).items || []
      sources.value = [...sources.value, ...items]
      sourcesExhausted.value = items.length < SOURCE_PAGE
    } finally {
      sourceLoading.value = false
    }
  })
}

function toggleSource(source, event) {
  const checked = Boolean(event.target && event.target.checked)
  if (!checked) {
    selected.value = selected.value.filter(item => sourceKey(item) !== sourceKey(source))
    return
  }
  if (selected.value.length < MAX_ITEMS) selected.value = [...selected.value, { review_id: source.review_id, version: source.version }]
}

async function changeScene() {
  // 换场景：清掉上一场景的批次、样本与勾选，再读这个场景；已有批次时直接进入最新一批。
  datasetId.value = ''
  dataset.value = null
  sources.value = []
  sourcesExhausted.value = false
  selected.value = []
  batchName.value = defaultBatchName()
  resetCase()
  await guarded(async () => {
    await Promise.all([loadDatasets(), reloadSources()])
    const first = datasets.value[0]
    if (first) await openDataset(first.dataset_id)
    else tab.value = 'sources'
  })
}

function resetCase() {
  activeCaseId.value = ''
  evidence.value = null
  caseError.value = ''
  caseLoading.value = false
  verdict.value = { expected: '', note: '' }
  submitMessage.value = ''
}

// 批次下拉：选「新建」回到选样本页，清空选择则不显示批次。
async function selectDataset() {
  const value = datasetId.value
  if (value === NEW_BATCH) {
    datasetId.value = ''
    dataset.value = null
    result.value = { run_id: null }
    job.value = null
    resetCase()
    tab.value = 'sources'
    return
  }
  if (value) {
    await openDataset(value)
    return
  }
  dataset.value = null
  result.value = { run_id: null }
  job.value = null
  resetCase()
  tab.value = 'sources'
}

async function openDataset(id) {
  await guarded(async () => {
    const [detail, summary] = await Promise.all([getDataset(id), getResult(id)])
    datasetId.value = id
    dataset.value = detail
    result.value = summary?.run_id ? summary : { run_id: null }
    job.value = null
    queueFilter.value = defaultQueueFilter(detail.cases || [])
    resetCase()
    tab.value = 'labeling'
    // 打开批次即进入第一条待标注，不必先点一次队列。
    const first = visibleCases.value.find(item => caseState(item).id === 'pending') || visibleCases.value[0]
    if (first) await openCase(first)
  })
}

async function freeze() {
  if (!canFreeze.value) return
  freezing.value = true
  error.value = ''
  try {
    const created = await freezeDataset({ scene: scene.value, name: batchName.value.trim(), items: selected.value })
    selected.value = []
    batchName.value = defaultBatchName()
    await loadDatasets()
    await openDataset(created.dataset_id)
  } catch (exc) {
    fail(exc)
  } finally {
    freezing.value = false
  }
}

// 刷新是原地重读：保持当前批次、页签与已打开的案例，不整页重置。
async function refresh() {
  await guarded(async () => {
    await Promise.all([loadDatasets(), reloadSources()])
    if (!datasetId.value) return
    const [detail, summary] = await Promise.all([getDataset(datasetId.value), getResult(datasetId.value)])
    dataset.value = detail
    result.value = summary?.run_id ? summary : { run_id: null }
    if (activeCaseId.value) await loadCase()
  })
}

function switchTab(id) {
  tab.value = id
}

// 流程步骤条：点哪一步就回到承载它的页签。
function goStep(step) {
  switchTab(step.tab)
}

async function openCase(item) {
  if (!item) return
  activeCaseId.value = item.id
  verdict.value = { expected: '', note: '' }
  submitMessage.value = ''
  await loadCase()
}

async function stepCase(delta) {
  const index = Math.min(Math.max(activeIndex.value + delta, 0), visibleCases.value.length - 1)
  const target = visibleCases.value[index]
  if (target && target.id !== activeCaseId.value) await openCase(target)
}

let caseGeneration = 0
async function loadCase() {
  const generation = ++caseGeneration
  const key = datasetId.value
  const id = activeCaseId.value
  evidence.value = null
  caseError.value = ''
  if (!key || !id) return
  caseLoading.value = true
  try {
    const payload = await getEvidence(key, id)
    // 用户已切到别的案例时，迟到的响应不得覆盖当前案例的证据。
    if (generation !== caseGeneration) return
    evidence.value = payload?.evidence || null
    if (!evidence.value) caseError.value = '本轮证据没有可展示的内容'
  } catch (exc) {
    if (generation === caseGeneration) caseError.value = exc.message || String(exc)
  } finally {
    if (generation === caseGeneration) caseLoading.value = false
  }
}

async function submit() {
  const item = activeCase.value
  const expected = verdict.value.expected
  if (!datasetId.value || !item || !expected || caseLoading.value || caseError.value || locked.value || submitting.value) return
  submitting.value = true
  error.value = ''
  try {
    const detail = await submitLabel(datasetId.value, { case_id: item.id, expected, note: verdict.value.note })
    // 标注生成新的批次版本，后续标注都落在最新版本上。只做定向刷新（批次、目录、当前案例），
    // 不走整页重载；目录读取失败只影响顶栏元数据，不推翻已提交成功的标注。
    dataset.value = detail
    datasetId.value = detail.dataset_id
    result.value = { run_id: null }
    listDatasets(scene.value).then(res => { datasets.value = res.items || [] }).catch(() => {})
    if (activeCaseId.value !== item.id) return
    const message = `已记录：${labelText(expected)}`
    const next = nextPendingCase(filterCases(detail.cases || [], queueFilter.value), item.id)
    if (next) {
      await openCase(next)
      submitMessage.value = message
    } else {
      // 没有下一条待标注：刚标注的案例会移出「待标注」筛选，切到「全部」让它留在工作台里，
      // 用户能看到已标注的确认与评分入口，而不是突然面对一个空的工作台。
      queueFilter.value = 'all'
      await loadCase()
      submitMessage.value = counts.value.pending ? message : '全部可评样本已标注，可以提交评分'
    }
  } catch (exc) {
    fail(exc)
  } finally {
    submitting.value = false
  }
}

async function openScoredCase(row) {
  const item = cases.value.find(candidate => candidate.id === row?.id)
  if (!item) return
  queueFilter.value = 'all'
  tab.value = 'labeling'
  await openCase(item)
}

// ---- 评分作业 ----

let disposed = false
let pollTimer = null
let pendingJob = null

function schedulePoll(jobId, key, attempt) {
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
  if (disposed || props.active === false) {
    // 页签不可见时暂停轮询，服务端照常执行；回到页签再续。
    pendingJob = { jobId, key, attempt }
    return
  }
  pollTimer = setTimeout(async () => {
    pollTimer = null
    try {
      const status = await getJob(jobId)
      if (status.status === 'completed') {
        pendingJob = null
        job.value = null
        result.value = await getResult(key)
        dataset.value = await getDataset(key)
        await loadDatasets()
        return
      }
      if (status.status === 'failed' || status.status === 'cancelled') {
        throw new Error(status.error || '评分作业未完成')
      }
      if (attempt >= 60) throw new Error('评分作业仍在后台执行，稍后刷新批次查看结果')
      job.value = status
      schedulePoll(jobId, key, attempt + 1)
    } catch (exc) {
      pendingJob = null
      job.value = null
      fail(exc)
    }
  }, 2000)
}

async function startScoring() {
  if (!datasetId.value || !canScore.value || scoring.value) return
  scoring.value = true
  error.value = ''
  try {
    const submitted = await submitScore(datasetId.value)
    job.value = { status: 'queued', progress: 0 }
    schedulePoll(submitted.job_id, datasetId.value, 0)
  } catch (exc) {
    job.value = null
    fail(exc)
  } finally {
    scoring.value = false
  }
}

watch(() => props.active, (active) => {
  if (active && pendingJob) {
    const { jobId, key, attempt } = pendingJob
    pendingJob = null
    schedulePoll(jobId, key, attempt)
  }
})

// ---- 快捷键 ----

// 快捷键只在焦点不在输入控件时生效：数字键选判定，←/→ 切换案例；Ctrl/⌘+Enter 随时提交。
async function onKeydown(event) {
  if (event.defaultPrevented || event.isComposing || props.active === false || tab.value !== 'labeling') return
  if (!activeCase.value || locked.value || caseLoading.value || caseError.value) return
  if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
    event.preventDefault()
    submit()
    return
  }
  const tag = event.target && event.target.tagName
  if ((tag && EDITABLE_TAGS.has(tag)) || event.ctrlKey || event.metaKey || event.altKey) return
  const option = sceneMeta.value.options.find(row => row.key === event.key)
  if (option) {
    verdict.value = { ...verdict.value, expected: option.value }
    // 提交按钮在选择之后才可点：等界面更新再把焦点移过去，Enter 自然提交。
    await nextTick()
    if (submitBtn.value) submitBtn.value.focus()
    return
  }
  if (event.key === 'Enter' && verdict.value.expected) {
    event.preventDefault()
    submit()
    return
  }
  if (event.key === 'ArrowLeft' && activeIndex.value > 0) {
    event.preventDefault()
    stepCase(-1)
  } else if (event.key === 'ArrowRight' && canGoNext.value) {
    event.preventDefault()
    stepCase(1)
  }
}

function onNoteKeydown(event) {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
    event.preventDefault()
    submit()
  }
}

onBeforeUnmount(() => {
  disposed = true
  if (pollTimer) {
    clearTimeout(pollTimer)
    pollTimer = null
  }
  pendingJob = null
  if (typeof window !== 'undefined') window.removeEventListener('keydown', onKeydown)
})

onMounted(() => {
  if (typeof window !== 'undefined') window.addEventListener('keydown', onKeydown)
  changeScene()
})
</script>

<style scoped>
.review-evaluation-panel {
  /* 本面板的展示变量：色调沿用全局 tokens，文字色用能在浅底上达到 4.5:1 的深色。 */
  --oa-line: var(--border-2, #e8e8e8);
  --oa-line-soft: var(--border-1, #f0f0f0);
  --oa-muted: var(--text-2, #666);
  --oa-accent: var(--color-primary, #1890ff);
  --oa-accent-hover: var(--color-primary-hover, #40a9ff);
  --oa-accent-bg: var(--color-primary-bg, #e6f7ff);
  --oa-accent-ring: var(--color-primary-ring, rgba(24, 144, 255, 0.12));
  /* 13px 的强调色文字用深一档的蓝：#1890ff 在白底上只有 3.3:1，#0958a9 有 5.9:1。 */
  --oa-accent-text: #0958a9;
  --oa-success: #106a49;
  --oa-success-bg: var(--color-success-bg, #f6ffed);
  --oa-warning: #8c5c08;
  --oa-warning-bg: var(--color-warning-bg, #fffbe6);
  --oa-danger: #a52e29;
  --oa-danger-bg: var(--color-danger-bg, #fff1f0);
  --oa-tabs-h: 43px;
  height: 100%;
  overflow-y: auto;
  background: var(--bg-container, #fff);
  color: var(--text-1, #333);
  font-size: 13px;
  line-height: 1.6;
}
.review-evaluation-panel.embedded-mode { height: auto; overflow: visible; }

.tone-danger { --tone: var(--oa-danger); --tone-bg: var(--oa-danger-bg); }
.tone-warning { --tone: var(--oa-warning); --tone-bg: var(--oa-warning-bg); }
.tone-success { --tone: var(--oa-success); --tone-bg: var(--oa-success-bg); }
.tone-info { --tone: #096dd9; --tone-bg: var(--oa-accent-bg); }
.tone-neutral { --tone: var(--text-1, #333); --tone-bg: var(--bg-hover, #f5f5f5); }
.tone-muted { --tone: #767676; --tone-bg: #f0f0f0; }

.mono { font-family: var(--font-mono, ui-monospace, Consolas, monospace); }
.muted { color: var(--oa-muted); }
.nowrap { white-space: nowrap; }
.wrap { overflow-wrap: anywhere; white-space: normal; }
.sr-only { position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; border: 0; }

/* ---- 顶栏：批次与场景 ---- */
.panel-bar { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px 16px; padding: 12px 18px; border-bottom: 1px solid var(--oa-line); }
.bar-main { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 12px; min-width: 0; }
.page-title { margin: 0; font-size: 16px; font-weight: 600; }
.dataset-name { max-width: 420px; font-size: 15px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dataset-meta { font-size: 12px; color: var(--oa-muted); }
.bar-tools { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.tool-label { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--oa-muted); }
.select { height: var(--control-h-md, 32px); max-width: 360px; padding: 0 28px 0 10px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); color: var(--text-1, #333); font: inherit; font-size: 13px; text-overflow: ellipsis; }
.select:focus { outline: none; border-color: var(--oa-accent); box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.scene-select { max-width: 150px; }
.icon-btn { display: inline-grid; place-items: center; width: var(--control-h-md, 32px); height: var(--control-h-md, 32px); padding: 0; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); color: var(--icon-1, #595959); cursor: pointer; transition: background var(--transition-fast, 0.15s ease), color var(--transition-fast, 0.15s ease); }
.icon-btn:hover:not(:disabled) { background: var(--bg-hover, #f5f5f5); color: var(--oa-accent); }
.icon-btn:disabled { cursor: default; opacity: 0.5; }
.icon-btn svg { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
.icon-btn:focus-visible, .btn:focus-visible, .chip:focus-visible, .text-btn:focus-visible, .link:focus-visible { outline: none; box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.refresh-icon { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
.spinning { animation: jr-spin 1s linear infinite; }
@keyframes jr-spin { to { transform: rotate(360deg); } }
.boundary-note { margin: 0; padding: 10px 18px 14px; border-top: 1px solid var(--oa-line-soft); font-size: 12px; color: var(--oa-muted); }

.alert { display: flex; align-items: flex-start; gap: 8px; margin: 10px 18px; padding: 9px 12px; border: 1px solid var(--oa-danger-bg); border-radius: var(--radius-md, 6px); background: var(--oa-danger-bg); color: var(--oa-danger); font-size: 13px; }
.alert-icon { flex: none; width: 16px; height: 16px; margin-top: 2px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; }
.alert-text { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; }
.alert .text-btn { color: inherit; }
.alert .text-btn:hover { background: rgba(165, 46, 41, 0.08); }
.notice { margin: 0; padding: 8px 12px; border-radius: var(--radius-md, 6px); background: var(--oa-accent-bg); color: #096dd9; font-size: 13px; overflow-wrap: anywhere; }
.alert-inline { margin: 0; padding: 8px 12px; border-radius: var(--radius-md, 6px); background: var(--oa-warning-bg); color: var(--oa-warning); font-size: 13px; overflow-wrap: anywhere; }

/* ---- 流程步骤条与页签 ---- */
.flow-strip { display: flex; align-items: center; flex-wrap: wrap; gap: 8px 28px; padding: 10px 18px; border-bottom: 1px solid var(--oa-line); }
.pipeline { flex: 1 1 auto; min-width: 0; }
.tabs { position: sticky; top: 0; z-index: 5; display: flex; gap: 4px; height: var(--oa-tabs-h); padding: 0 12px; border-bottom: 1px solid var(--oa-line); background: var(--bg-container, #fff); }
.tabs button { display: inline-flex; align-items: center; gap: 6px; padding: 0 12px; border: none; border-bottom: 2px solid transparent; background: none; font: inherit; font-size: 13px; color: var(--oa-muted); cursor: pointer; }
.tabs button:hover { color: var(--text-1, #333); }
.tabs button.active { color: var(--oa-accent-text); border-bottom-color: var(--oa-accent); font-weight: 600; }
.tab-count { min-width: 20px; padding: 0 6px; border-radius: var(--radius-pill, 999px); background: var(--oa-accent-bg); color: var(--oa-accent-text); font-size: 12px; font-weight: 600; line-height: 18px; text-align: center; font-variant-numeric: tabular-nums; }
.tabs button:not(.active) .tab-count { background: var(--bg-hover, #f0f0f0); color: var(--oa-muted); }
.tab-body { padding: 14px 18px 28px; scroll-margin-top: calc(var(--oa-tabs-h) + 8px); }

/* ---- 通用控件 ---- */
.btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; height: var(--control-h-md, 32px); padding: 0 14px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); color: var(--text-1, #333); font: inherit; font-size: 13px; cursor: pointer; white-space: nowrap; transition: background var(--transition-fast, 0.15s ease), border-color var(--transition-fast, 0.15s ease); }
.btn:hover:not(:disabled) { border-color: var(--oa-accent); color: var(--oa-accent); }
.btn.btn-primary { border-color: var(--oa-accent); background: var(--oa-accent); color: #fff; }
.btn.btn-primary:hover:not(:disabled) { border-color: var(--oa-accent-hover); background: var(--oa-accent-hover); color: #fff; }
.btn:disabled { opacity: 0.5; cursor: not-allowed; }
.text-btn { padding: 2px 8px; border: none; border-radius: var(--radius-sm, 4px); background: none; font: inherit; font-size: 13px; color: var(--oa-accent-text); cursor: pointer; }
.text-btn:hover { background: var(--oa-accent-bg); }
.link { padding: 2px 6px; border: none; background: none; font: inherit; font-size: 13px; color: var(--oa-accent-text); cursor: pointer; border-radius: var(--radius-sm, 4px); white-space: nowrap; }
.link:hover { background: var(--oa-accent-bg); }
.input { width: 96px; height: var(--control-h-md, 32px); padding: 0 10px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); color: var(--text-1, #333); font: inherit; font-size: 13px; }
.input.wide { width: 100%; box-sizing: border-box; }
.input:focus, .card-filter:focus { outline: none; border-color: var(--oa-accent); box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.field { display: grid; gap: 4px; font-size: 12px; color: var(--oa-muted); }
.card-filter { width: 100%; box-sizing: border-box; height: var(--control-h-md, 32px); margin-bottom: 8px; padding: 0 10px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); font: inherit; font-size: 13px; color: var(--text-1, #333); background: var(--bg-container, #fff); }

.kind-badge { display: inline-flex; align-items: center; gap: 6px; padding: 1px 10px; border-radius: var(--radius-pill, 999px); background: var(--tone-bg); color: var(--tone); font-size: 12px; font-weight: 600; white-space: nowrap; }
.kind-badge i { width: 6px; height: 6px; border-radius: 50%; background: var(--tone); }
.status-badge { display: inline-flex; align-items: center; padding: 1px 10px; border-radius: var(--radius-pill, 999px); background: var(--tone-bg); color: var(--tone); font-size: 12px; font-weight: 600; white-space: nowrap; }
.case-tag { display: inline-block; max-width: 100%; padding: 1px 8px; border: 1px solid var(--oa-line); border-radius: var(--radius-pill, 999px); font-size: 12px; color: var(--oa-muted); overflow-wrap: anywhere; }
.chip-row { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { display: inline-flex; align-items: center; gap: 6px; height: var(--control-h-sm, 28px); padding: 0 10px; border: 1px solid var(--oa-line); border-radius: var(--radius-pill, 999px); background: var(--bg-container, #fff); font: inherit; font-size: 12px; color: var(--text-1, #333); cursor: pointer; transition: background var(--transition-fast, 0.15s ease), border-color var(--transition-fast, 0.15s ease); }
.chip:hover { border-color: var(--oa-accent); color: var(--oa-accent); }
.chip.active { border-color: var(--oa-accent); background: var(--oa-accent-bg); color: var(--oa-accent-text); font-weight: 600; }
.chip-count { font-size: 12px; font-variant-numeric: tabular-nums; color: var(--oa-muted); }
.chip.active .chip-count { color: inherit; }

/* ---- 卡片、统计与表格 ---- */
.card { display: grid; gap: 12px; margin-bottom: 14px; padding: 14px 16px; border: 1px solid var(--oa-line); border-radius: var(--radius-lg, 8px); background: var(--bg-container, #fff); min-width: 0; scroll-margin-top: calc(var(--oa-tabs-h) + 8px); }
.card-head { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 12px; }
.card-head h3 { margin: 0; font-size: 15px; font-weight: 600; color: var(--text-1, #333); }
.card-hint { margin-left: auto; font-size: 12px; color: var(--oa-muted); }
.action-row { display: flex; align-items: center; flex-wrap: wrap; gap: 10px 12px; }
.action-row .muted { font-size: 12px; }
.table-wrap { overflow-x: auto; max-width: 100%; }
.table { width: 100%; border-collapse: collapse; font-size: 13px; }
.table th, .table td { padding: 8px 10px; border-bottom: 1px solid var(--oa-line-soft); text-align: left; vertical-align: top; }
.table th { background: var(--table-header-bg, #e3effc); color: var(--table-header-text, #124474); font-weight: 600; font-size: 12px; white-space: nowrap; }
.table .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.stat-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 10px; margin-bottom: 14px; }
/* 结果表右端是「回看证据」入口，表格滚到底时正落在智能体浮球下方，同样让出右侧。 */
.card.compare-card { padding-right: 112px; }
.stat { display: grid; gap: 2px; padding: 12px 14px; border: 1px solid var(--oa-line); border-radius: var(--radius-lg, 8px); background: var(--bg-container, #fff); min-width: 0; }
.stat-value { font-size: 22px; font-weight: 600; line-height: 1.2; font-variant-numeric: tabular-nums; }
.stat-label { font-size: 13px; color: var(--text-1, #333); }
.stat-sub { font-size: 12px; color: var(--oa-muted); }
.stat.warn .stat-value { color: var(--oa-warning); }
.job-line { display: flex; align-items: center; gap: 10px; font-size: 12px; color: var(--oa-muted); font-variant-numeric: tabular-nums; }
.job-progress { width: 160px; height: 6px; border-radius: var(--radius-pill, 999px); background: var(--bg-hover, #f0f0f0); overflow: hidden; }
.job-progress i { display: block; height: 100%; border-radius: inherit; background: var(--oa-accent); }
.job-progress.indeterminate i { width: 40% !important; animation: jr-slide 1.2s ease-in-out infinite; }
@keyframes jr-slide { from { transform: translateX(-100%); } to { transform: translateX(260%); } }
.empty-title { margin: 0; font-size: 16px; font-weight: 600; color: var(--text-1, #333); }
.empty-text { margin: 0; font-size: 13px; color: var(--oa-muted); text-align: center; max-width: 52ch; }
.empty-inline { margin: 0; padding: 10px 4px; font-size: 13px; color: var(--oa-muted); }
.case-empty { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 10px; min-height: 320px; padding: 40px 20px; text-align: center; }

/* ---- 选样本 ---- */
.sources-layout { display: grid; grid-template-columns: minmax(0, 1.4fr) minmax(300px, 1fr); gap: 16px; align-items: start; }
.source-pick, .source-side { margin-bottom: 0; }
.source-side .card:last-child { margin-bottom: 0; }
.pick-list { list-style: none; margin: 0 -4px; padding: 0 4px; display: grid; gap: 6px; max-height: calc(100vh - 330px); overflow-y: auto; }
.pick-item { display: flex; align-items: center; gap: 10px; padding: 9px 12px; border: 1px solid transparent; border-radius: var(--radius-md, 6px); cursor: pointer; }
.pick-item:hover { background: var(--bg-hover, #f5f5f5); }
.pick-item.checked { border-color: var(--oa-accent-ring); background: var(--oa-accent-bg); }
.pick-item input { flex: none; width: 15px; height: 15px; margin: 0; accent-color: var(--oa-accent); cursor: pointer; }
.pick-main { display: grid; gap: 2px; min-width: 0; }
.pick-subject { font-size: 13px; font-weight: 600; overflow-wrap: anywhere; }
.pick-meta { font-size: 12px; color: var(--oa-muted); }

/* ---- 盲标：队列 ---- */
.labeling-layout { display: grid; grid-template-columns: minmax(260px, 300px) minmax(0, 1fr); gap: 16px; align-items: start; }
.queue { position: sticky; top: var(--oa-tabs-h); display: grid; gap: 10px; align-content: start; max-height: calc(100vh - 190px); padding: 12px; border: 1px solid var(--oa-line); border-radius: var(--radius-lg, 8px); background: var(--bg-container, #fff); }
.queue-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 6px; }
.queue-title { font-size: 14px; font-weight: 600; }
.queue-meta { font-size: 12px; color: var(--oa-muted); font-variant-numeric: tabular-nums; }
.queue-list { list-style: none; margin: 0 -4px; padding: 0 4px; display: grid; gap: 6px; overflow-y: auto; }
.queue-item { display: grid; gap: 4px; width: 100%; padding: 10px 12px; border: 1px solid transparent; border-radius: var(--radius-md, 6px); background: none; font: inherit; text-align: left; cursor: pointer; color: inherit; transition: background var(--transition-fast, 0.15s ease), border-color var(--transition-fast, 0.15s ease); }
.queue-item:hover { background: var(--bg-hover, #f5f5f5); }
.queue-item.active { border-color: var(--oa-accent-ring); background: var(--oa-accent-bg); }
.queue-item.active:hover { background: var(--color-primary-bg-hover, #bae7ff); }
.queue-item:focus-visible { outline: none; box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.queue-item.done .queue-item-title, .queue-item.done .queue-item-reason { color: var(--oa-muted); }
.queue-item-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.queue-item-version { font-size: 12px; color: var(--oa-muted); font-variant-numeric: tabular-nums; }
.queue-item-title { font-size: 13px; font-weight: 600; line-height: 1.45; overflow-wrap: anywhere; }
.queue-item-reason { font-size: 12px; color: var(--oa-muted); line-height: 1.5; overflow-wrap: anywhere; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.queue-empty { padding: 18px 8px; text-align: center; }
.queue-empty-title { margin: 0; font-size: 13px; font-weight: 600; }
.queue-empty-text { margin: 2px 0 0; font-size: 12px; color: var(--oa-muted); }

/* ---- 盲标：案例 ---- */
.case-pane { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; min-width: 0; }
.case-head { display: grid; gap: 6px; min-width: 0; }
.case-head-top { display: flex; align-items: center; justify-content: space-between; gap: 8px 12px; }
.case-kinds { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; min-width: 0; }
.case-title { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 12px; margin: 0; font-size: 16px; font-weight: 600; line-height: 1.45; overflow-wrap: anywhere; }
.case-station { color: var(--text-2, #666); }
.case-nav { display: flex; align-items: center; flex: none; gap: 6px; }
.case-position { margin-right: 4px; font-size: 13px; color: var(--oa-muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
.case-position b { color: var(--text-1, #333); font-size: 15px; }
.case-reason { margin: 0; font-size: 12px; color: var(--oa-muted); }
.question-card { padding: 12px 16px; border: 1px solid var(--oa-accent-ring); border-radius: var(--radius-lg, 8px); background: var(--oa-accent-bg); }
.eyebrow { display: block; margin-bottom: 2px; font-size: 12px; font-weight: 600; color: #096dd9; letter-spacing: 0.02em; }
.question-text { margin: 0; font-size: 15px; font-weight: 600; line-height: 1.6; }
.case-skeleton { display: grid; gap: 10px; padding: 14px 16px; border: 1px solid var(--oa-line); border-radius: var(--radius-lg, 8px); }
.skeleton-line, .skeleton-block { display: block; border-radius: var(--radius-sm, 4px); background: var(--bg-hover, #f0f0f0); animation: skeleton-pulse 1.4s ease-in-out infinite; }
.skeleton-line { height: 12px; width: 55%; }
.skeleton-line.wide { width: 88%; height: 16px; }
.skeleton-line.short { width: 30%; }
.skeleton-block { height: 220px; }
@keyframes skeleton-pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.55; } }

/* ---- 盲标：判定栏（滚动时停在底部） ---- */
.verdict-form { position: sticky; bottom: 0; z-index: 3; display: grid; gap: 8px; margin: 0 0 -28px; padding: 12px 96px 12px 0; border-top: 1px solid var(--oa-line); background: var(--bg-container, #fff); box-shadow: 0 -2px 12px rgba(31, 42, 68, 0.06); }
/* 右侧留白给常驻的智能体浮球，判定选项与提交按钮不被它压住。 */
.verdict-choices { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 8px; }
.choice { position: relative; display: flex; align-items: center; gap: 10px; min-width: 0; padding: 8px 10px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); cursor: pointer; transition: border-color var(--transition-fast, 0.15s ease), background var(--transition-fast, 0.15s ease); }
.choice:hover { border-color: var(--tone); }
.choice.selected { border-color: var(--tone); background: var(--tone-bg); }
.choice:focus-within { box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.choice.locked { cursor: default; opacity: 0.75; }
.choice input { flex: none; width: 16px; height: 16px; margin: 0; appearance: none; border: 1.5px solid var(--border-3, #d9d9d9); border-radius: 50%; cursor: pointer; }
.choice.locked input { cursor: default; }
.choice input:checked { border-color: var(--tone); background: radial-gradient(circle, var(--tone) 0 42%, transparent 50%); }
.choice:focus-within input { border-color: var(--oa-accent); }
.choice-text { display: grid; min-width: 0; line-height: 1.35; }
.choice-label { font-size: 14px; font-weight: 600; }
.choice-hint { font-size: 12px; color: var(--oa-muted); overflow-wrap: anywhere; }
.choice kbd { margin-left: auto; flex: none; min-width: 20px; padding: 0 5px; border: 1px solid var(--oa-line); border-radius: var(--radius-sm, 4px); background: var(--bg-muted, #f8fafc); font: inherit; font-size: 12px; line-height: 18px; text-align: center; color: var(--oa-muted); }
.verdict-foot { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 8px; }
.verdict-note { flex: 1 1 240px; min-width: 0; min-height: 34px; max-height: 96px; padding: 7px 10px; border: 1px solid var(--border-3, #d9d9d9); border-radius: var(--radius-md, 6px); background: var(--bg-container, #fff); color: var(--text-1, #333); font: inherit; font-size: 13px; line-height: 1.5; resize: none; }
.verdict-note:focus { outline: none; border-color: var(--oa-accent); box-shadow: 0 0 0 3px var(--oa-accent-ring); }
.verdict-note::placeholder { color: #767676; }
.verdict-actions { display: inline-flex; flex: none; align-items: center; gap: 8px; }
.verdict-form .btn-primary { min-width: 112px; }
/* 状态靠右；空间不够时整块换到下一行，不挤压按钮，也不被裁切。 */
.verdict-status { display: inline-flex; flex: 0 1 auto; min-width: 0; align-items: center; flex-wrap: wrap; justify-content: flex-end; gap: 4px 8px; margin-left: auto; font-size: 12px; color: var(--oa-muted); text-align: right; }
.outcome-chip { padding: 1px 10px; border-radius: var(--radius-pill, 999px); background: var(--tone-bg); color: var(--tone); font-weight: 600; }

@media (max-width: 1180px) {
  .sources-layout, .labeling-layout { grid-template-columns: minmax(0, 1fr); }
  /* 窄屏队列排在案例上方；判定栏不再吸底，窄屏首屏就会被它盖住案例标题。 */
  .queue { position: static; max-height: none; }
  .queue-list { max-height: 320px; }
  .pick-list { max-height: 320px; }
  .verdict-form { position: static; padding-right: 0; box-shadow: none; }
  .card.compare-card { padding-right: 16px; }
}

@media (max-width: 820px) {
  .verdict-choices { grid-template-columns: minmax(0, 1fr); }
}
</style>
