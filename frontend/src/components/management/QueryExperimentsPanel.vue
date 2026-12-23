<template>
  <section class="evaluation-subpanel query-experiments-panel">
    <p v-if="error" class="alert" role="alert">{{ error }}</p>

    <h3 class="section-title">问数评测实验<span class="hint">反馈阶段离线回放工具至模型可见消息；回答阶段评分已有录制/合成回答，不重新调用模型</span></h3>
    <div class="toolbar">
      <label class="field">
        <span>选择问数数据集</span>
        <select v-model="selectDatasetId" class="select" :disabled="datasetLoading || submitting" @change="loadSelectedDataset">
          <option value="">从本人冻结集选择…</option>
          <option v-for="item in queryDatasets" :key="item.dataset_id" :value="item.dataset_id">
            {{ item.name }}（{{ stageLabel(item.stage) }} · {{ item.case_count }} 例）
          </option>
        </select>
      </label>
      <input v-model.trim="datasetIdInput" type="text" class="select search" maxlength="64"
             placeholder="或粘贴问数数据集 ID" :disabled="datasetLoading || submitting"
             @keyup.enter="loadDatasetById" />
      <button type="button" class="ghost"
              :disabled="datasetLoading || submitting || !datasetIdInput" @click="loadDatasetById">
        {{ datasetLoading ? '读取中…' : '载入数据集' }}
      </button>
    </div>
    <p v-if="datasetError" class="inline-error">{{ datasetError }}</p>
    <p v-if="datasetNotice" class="muted">{{ datasetNotice }}</p>

    <div v-if="selectedDataset" class="dataset-context">
      <p class="muted break">
        当前数据集 <span class="mono">{{ shortId(selectedDataset.dataset_id, 16) }}</span>
        · {{ selectedDataset.name }} · {{ stageLabel(selectedDataset.stage) }} · {{ num(selectedDataset.case_count) }} 例
        · 来源 {{ sourceLabel(selectedDataset.source_type) }}
        <button type="button" class="link" @click="openSourceDataset(selectedDataset.dataset_id)">查看来源数据集</button>
      </p>
      <div class="toolbar">
        <label class="field">
          <span>阶段</span>
          <span class="readonly-value">{{ stageLabel(selectedDataset.stage) }}</span>
        </label>
        <label class="field">
          <span>评分器</span>
          <span class="readonly-value">{{ evaluator ? `${evaluator.name} v${evaluator.version}（${evaluator.method}）` : '未加载' }}</span>
        </label>
        <label class="field">
          <span>变体{{ selectedDataset.stage === 'query_answer' ? '（数据集交集）' : '（服务端 variants）' }}</span>
          <select v-model="selectedVariant" class="select" :disabled="!variantOptions.length || submitting">
            <option v-if="!variantOptions.length" value="">无可用版本</option>
            <option v-for="variant in variantOptions" :key="variant" :value="variant">{{ variant }}</option>
          </select>
        </label>
        <button type="button" class="primary"
                :disabled="submitting || !evaluator || !selectedVariant || !variantOptions.length"
                @click="submitExperiment">
          {{ submitting ? '提交中…' : '提交单侧实验' }}
        </button>
      </div>
      <p v-if="selectedDataset.stage === 'query_answer' && !variantOptions.length" class="alert" role="alert">
        回答版本交集为空：没有所有案例都提供的回答变体，禁止运行。
      </p>
      <p v-if="sourceNotice" class="muted">{{ sourceNotice }}</p>
      <p v-if="submitError" class="inline-error">{{ submitError }}</p>
      <p v-if="lastSubmittedJobId" class="inline-list">
        最近提交作业 <span class="mono">{{ lastSubmittedJobId }}</span>
        <button type="button" class="link" @click="openJob(lastSubmittedJobId)">查看该作业</button>
      </p>
    </div>
    <p v-else class="empty-hint">从数据集页点击「运行」带入数据集与阶段，或在上方选择/粘贴本人的问数数据集 ID。</p>

    <h4 class="sub-title">实验记录<span class="hint">每次只提交一侧；选择两个已完成作业作为基线和候选；时间按秒值换算</span></h4>
    <div class="toolbar">
      <button type="button" class="ghost" :disabled="listLoading" @click="loadExperiments">刷新实验记录</button>
      <span class="muted">共 {{ num(totalJobs) }} 条 · 每页 {{ jobLimit }} 条</span>
      <button type="button" class="ghost" :disabled="offset <= 0 || listLoading" @click="pageExperiments(-1)">上一页</button>
      <button type="button" class="ghost" :disabled="offset + jobLimit >= totalJobs || listLoading" @click="pageExperiments(1)">下一页</button>
    </div>
    <p v-if="listError" class="alert" role="alert">{{ listError }}</p>
    <p v-if="listLoading && !jobs.length" class="muted">正在读取实验记录…</p>
    <div v-else-if="jobs.length" class="table-wrap">
      <table class="table">
        <thead>
          <tr>
            <th>时间</th><th>阶段</th><th>数据集</th><th>变体 / 来源</th><th>评分器</th>
            <th class="num">进度</th><th>状态</th><th>运行</th><th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="job in jobs" :key="job.job_id" :class="{ active: currentJobId === job.job_id }">
            <td class="muted nowrap">{{ localTime(job.created_at) }}</td>
            <td>{{ stageLabel(job.stage) }}</td>
            <td class="mono" :title="job.dataset_id">{{ shortId(job.dataset_id, 12) }}</td>
            <td>
              <span class="tag soft">{{ job.variant || '未记录变体' }}</span>
              <span class="tag">{{ sourceLabel(job.source) }}</span>
            </td>
            <td class="muted">{{ job.evaluator.name }} v{{ job.evaluator.version }}</td>
            <td class="num">{{ num(job.progress) }}%</td>
            <td><span class="tag" :class="job.status === 'completed' ? 'ok' : job.status === 'failed' ? 'warn' : 'soft'">{{ jobStatusLabel(job.status) }}</span></td>
            <td class="mono muted" :title="job.evaluation_run_id || ''">{{ job.evaluation_run_id ? shortId(job.evaluation_run_id, 10) : '—' }}</td>
            <td class="nowrap">
              <button type="button" class="link" @click="openJob(job.job_id)">查看</button>
              <button v-if="['queued', 'running'].includes(job.status)" type="button" class="link"
                      @click="cancelJob(job.job_id)">取消</button>
              <template v-if="job.status === 'completed'">
                <button type="button" class="link" @click="setCompareSide('baseline', job)">设为基线</button>
                <button type="button" class="link" @click="setCompareSide('candidate', job)">设为候选</button>
              </template>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else class="empty-hint">还没有问数评测实验；选择数据集并提交一侧版本后在此找回记录。</p>

    <div v-if="compareBaselineId || compareCandidateId" class="toolbar">
      <span class="chip">基线 {{ compareSelectionText(compareBaselineId) }}</span>
      <span class="chip">候选 {{ compareSelectionText(compareCandidateId) }}</span>
      <button type="button" class="link" :disabled="comparing || !compareBaselineId || !compareCandidateId" @click="swapCompareSides">交换基线/候选</button>
      <button type="button" class="primary"
              :disabled="comparing || !compareBaselineId || !compareCandidateId || Boolean(compareSelectionHint)"
              @click="runCompare">
        {{ comparing ? '比较中…' : '比较两次运行' }}
      </button>
    </div>
    <p v-if="compareSelectionHint" class="muted">{{ compareSelectionHint }}</p>
    <p v-if="compareError" class="alert" role="alert">{{ compareError }}</p>
    <p v-if="compareError && (compareBaselineId || compareCandidateId)" class="muted">
      已知事实：基线 {{ compareSelectionText(compareBaselineId) }} → 候选 {{ compareSelectionText(compareCandidateId) }}
    </p>

    <template v-if="report">
      <div class="report-head">
        <h4 class="sub-title">对比结果<span class="hint">差值 = 候选 − 基线；分母为全量案例</span></h4>
        <p class="muted break">
          基线 <span class="mono">{{ shortId(experiment.baseline?.run_id, 12) }}</span>（{{ experiment.baseline?.versions?.variant || '未知变体' }}）
          → 候选 <span class="mono">{{ shortId(experiment.candidate?.run_id, 12) }}</span>（{{ experiment.candidate?.versions?.variant || '未知变体' }}）
          · {{ stageLabel(experiment.stage) }}
          <button type="button" class="link" @click="openSourceDataset(experiment.dataset_id)">查看来源数据集</button>
        </p>
        <p class="muted break">
          数据集 <span class="mono">{{ shortId(experiment.dataset_id, 16) }}</span>
          · 评分器 {{ experiment.baseline?.evaluator?.name }} v{{ experiment.baseline?.evaluator?.version }}
          · 方法 {{ experiment.baseline?.evaluator?.method }}
        </p>
        <div class="tag-row">
          <span v-if="isReproduction" class="tag warn">同版本复现检查</span>
          <span v-if="hasSyntheticAnswer" class="tag warn">合成回答：不代表线上改善结论</span>
          <span v-if="hasRecordedAnswer" class="tag soft">录制回答</span>
          <span v-if="experiment.stage === 'query_feedback'" class="tag soft">离线回放</span>
          <span v-if="!comparable" class="tag warn">不可比</span>
        </div>
        <p v-if="plannedChanges.length" class="muted">
          计划变化：
          <span v-for="(change, index) in plannedChanges" :key="index" class="chip">
            {{ change.item }}：{{ change.baseline }} → {{ change.candidate }}
            <template v-if="change.baseline_source"> · 基线{{ sourceLabel(change.baseline_source) }}</template>
            <template v-if="change.candidate_source"> · 候选{{ sourceLabel(change.candidate_source) }}</template>
          </span>
        </p>
        <p v-else class="muted">未声明计划变化{{ comparable ? '（按复现检查呈现）' : '' }}。</p>
        <p v-if="experiment.notes?.length" class="muted">备注：{{ experiment.notes.join('、') }}</p>
        <div v-if="!comparable" class="alert" role="alert">
          不可比，以下隐藏修复/退化等业务结论，仅保留两侧事实与原因。
          <ul class="reason-list">
            <li v-for="reason in (experiment.not_comparable_reasons || [])" :key="reason">{{ reasonLabel(reason) }}</li>
            <li v-if="!experiment.not_comparable_reasons?.length">未提供不可比原因</li>
          </ul>
        </div>
        <p v-if="!comparable" class="muted">
          已知事实：基线 {{ compareInfo[compareBaselineId]?.variant || experiment.baseline?.versions?.variant || '未知' }}
          · 候选 {{ compareInfo[compareCandidateId]?.variant || experiment.candidate?.versions?.variant || '未知' }}
        </p>
      </div>

      <div class="stat-row">
        <div class="stat"><span class="stat-value">{{ num(comparison.total_cases) }}</span><span class="stat-label">总案例</span></div>
        <div class="stat"><span class="stat-value">{{ num(comparison.paired_count) }}</span><span class="stat-label">配对案例</span></div>
        <div class="stat"><span class="stat-value">{{ metricPct(comparison.paired_coverage) }}</span><span class="stat-label">配对覆盖率（全量分母）</span></div>
        <div class="stat"><span class="stat-value">{{ metricPct(comparison.baseline_coverage) }} → {{ metricPct(comparison.candidate_coverage) }}</span><span class="stat-label">两侧评分覆盖率</span></div>
      </div>
      <div class="table-wrap">
        <table class="table">
          <thead><tr><th>侧</th><th class="num">可评分</th><th class="num">无法判定</th><th class="num">不支持评分</th><th class="num">评分失败</th></tr></thead>
          <tbody>
            <tr v-for="side in ['baseline', 'candidate']" :key="side">
              <td>{{ side === 'baseline' ? '基线' : '候选' }}</td>
              <td class="num">{{ num(comparison[`${side}_counts`]?.scored) }}</td>
              <td class="num">{{ num(comparison[`${side}_counts`]?.unknown) }}</td>
              <td class="num">{{ num(comparison[`${side}_counts`]?.unsupported) }}</td>
              <td class="num">{{ num(comparison[`${side}_counts`]?.failed) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="comparison.mean_comparison === 'no_paired_cases' || !comparison.paired_count" class="muted">
        无可配对案例：两侧没有同时评分的案例，不计算均值差。
      </p>
      <div v-else class="table-wrap">
        <table class="table">
          <thead><tr><th>指标</th><th class="num">基线</th><th class="num">候选</th><th class="num">差值（候选 − 基线）</th></tr></thead>
          <tbody>
            <tr v-for="(value, name) in (comparison.baseline || {})" :key="name">
              <td class="mono">{{ name }}</td>
              <td class="num">{{ metricValue(value) }}</td>
              <td class="num">{{ metricValue(comparison.candidate?.[name]) }}</td>
              <td class="num">{{ metricValue(comparison.deltas?.[name]) }}</td>
            </tr>
          </tbody>
        </table>
      </div>

      <template v-if="comparable && businessChanges.declared">
        <h4 class="sub-title">业务变化<span class="hint">仅对明确二元判据且可比的结果统计；点击分类筛选逐例</span></h4>
        <div class="filter-row">
          <button type="button" class="chip filter" :class="{ active: compareFilter === 'all' }" @click="compareFilter = 'all'">
            全部 {{ num(cases.length) }}
          </button>
          <button v-for="key in CHANGE_KEYS" :key="key" type="button"
                  class="chip filter" :class="[key, { active: compareFilter === key }]"
                  @click="compareFilter = key">
            {{ changeLabel(key) }} {{ num((businessChanges[key] || []).length) }}
          </button>
        </div>
      </template>
      <h4 class="sub-title">逐例关系<span class="hint">失去评分、新增评分与双方未评分另列，不填零</span></h4>
      <div class="filter-row">
        <button v-for="key in RELATION_KEYS" :key="key" type="button"
                class="chip filter" :class="[key, { active: compareFilter === key }]"
                @click="compareFilter = key">
          {{ relationLabel(key) }} {{ num(relationCounts[key] || 0) }}
        </button>
      </div>
      <p v-if="reviewKinds.length" class="inline-list">
        待复核：
        <span v-for="item in reviewKinds" :key="item.kind" class="chip">{{ reviewLabel(item.kind) }} {{ item.count }}</span>
      </p>
      <div class="table-wrap">
        <table class="table">
          <thead>
            <tr>
              <th>案例</th><th>关系</th><th>业务变化</th><th>独立预期</th>
              <th>基线实际</th><th>候选实际</th><th>原因 / 证据</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in filteredCases" :key="row.case_id">
              <td class="mono" :title="row.case_id">{{ shortId(row.case_id, 12) }}</td>
              <td>{{ relationLabel(row.relation) }}</td>
              <td>
                <span v-if="row.business_change" class="tag">{{ changeLabel(row.business_change) }}</span>
                <span v-else-if="needsManualReview(row)" class="tag warn">待人工复核</span>
                <span v-else class="muted">—</span>
                <span v-if="needsManualReview(row)" class="muted manual-note">仅提示复核，未创建审核任务</span>
              </td>
              <td class="wrap">{{ formatQueryExpected(row.expected) }}</td>
              <td class="wrap">{{ formatQueryOutput(row.baseline_output, experiment.stage) }}</td>
              <td class="wrap">{{ formatQueryOutput(row.candidate_output, experiment.stage) }}</td>
              <td class="wrap">
                <div class="muted">基线：{{ row.reasons?.baseline || '—' }}</div>
                <div class="muted">候选：{{ row.reasons?.candidate || '—' }}</div>
                <div class="muted">证据：{{ evidenceText(row.evidence) }}</div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <p v-if="!filteredCases.length" class="empty-hint">该分类下没有案例。</p>
    </template>

    <template v-if="currentJobId">
      <h4 class="sub-title">实验详情<span class="hint">{{ jobDetail ? jobDetail.job_id : currentJobId }}</span>
        <button v-if="jobDetail?.dataset_id || selectedDataset" type="button" class="link"
                @click="openSourceDataset(jobDetail?.dataset_id || selectedDataset?.dataset_id)">查看来源数据集</button>
      </h4>
      <p class="muted">
        <template v-if="jobDetail">
          状态 {{ jobStatusLabel(jobDetail.status) }} · 进度 {{ num(jobDetail.progress) }}%
          <span v-if="jobDetail.error"> · {{ jobDetail.error }}</span>
        </template>
        <template v-else>状态未知（详情尚未加载）</template>
        <button type="button" class="link" :disabled="detailLoading" @click="refreshJob">手动刷新</button>
        <button v-if="jobDetail?.job_id" type="button" class="link" @click="copyText(jobDetail.job_id, 'job')">复制作业 ID</button>
        <span v-if="copyHint === 'job'" class="muted">已复制</span>
      </p>
      <p v-if="jobDetail?.status === 'queued' || jobDetail?.status === 'running'" class="muted">
        作业仍在队列/执行中：仅当前页签可见时轮询，切走后服务端继续执行；若本环境未启动 worker 进程，作业会保持排队，可稍后手动刷新。
      </p>
      <template v-if="jobDetail">
        <p class="muted break">
          作业 <span class="mono">{{ jobDetail.job_id }}</span>
          · 阶段 {{ stageLabel(jobDetail.stage) }}
          · 数据集 <span class="mono">{{ shortId(jobDetail.dataset_id, 16) }}</span>
          · 变体 {{ jobDetail.variant || '未记录' }}
          · 来源 {{ sourceLabel(jobDetail.source) }}
          · 评分器 {{ jobDetail.evaluator?.name || '未知' }} v{{ jobDetail.evaluator?.version || '未知' }}
          · 创建 {{ localTime(jobDetail.created_at) }} · 更新 {{ localTime(jobDetail.updated_at) }}
        </p>
        <template v-if="jobDetail.result">
          <p class="muted break">
            运行 <span class="mono">{{ jobDetail.result.evaluation_run_id }}</span>
            <button type="button" class="link" @click="copyText(jobDetail.result.evaluation_run_id, 'run')">复制运行 ID</button>
            <span v-if="copyHint === 'run'" class="muted">已复制</span>
            · 快照 <span class="mono">{{ jobDetail.result.snapshot_id || '—' }}</span>
            · 变体 {{ jobDetail.result.variant || jobDetail.variant || '未记录' }}
            · 来源 {{ sourceLabel(jobDetail.result.source || jobDetail.source) }}
          </p>
          <div class="stat-row">
            <div class="stat"><span class="stat-value">{{ num(jobDetail.result.counts?.scored) }}</span><span class="stat-label">可评分 · 覆盖率 {{ metricPct(jobDetail.result.coverage) }}</span></div>
            <div class="stat"><span class="stat-value">{{ num(jobDetail.result.counts?.unknown) }}</span><span class="stat-label">无法判定</span></div>
            <div class="stat"><span class="stat-value">{{ num(jobDetail.result.counts?.unsupported) }}</span><span class="stat-label">不支持评分</span></div>
            <div class="stat"><span class="stat-value">{{ num(jobDetail.result.counts?.failed) }}</span><span class="stat-label">评分失败</span></div>
          </div>
          <div class="table-wrap">
            <table class="table">
              <thead><tr><th>案例</th><th>状态</th><th>数值指标</th></tr></thead>
              <tbody>
                <tr v-for="row in jobDetail.result.cases" :key="row.case_id">
                  <td class="mono" :title="row.case_id">{{ shortId(row.case_id, 12) }}</td>
                  <td>{{ scoreStatusLabel(row.status) }}</td>
                  <td class="muted wrap">{{ metricsText(row.metrics) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
        <p v-else-if="jobDetail.status === 'failed'" class="alert" role="alert">
          作业失败：{{ jobDetail.error || '未提供错误信息' }}。可手动刷新重试读取。
        </p>
      </template>
      <p v-if="detailError" class="inline-error">{{ detailError }}</p>
    </template>
  </section>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  cancelQueryExperiment, compareQueryExperiments, getDatasetCatalogDetail,
  getQueryExperiment, listDatasetCatalog, listQueryExperimentEvaluators,
  listQueryExperiments, submitQueryExperiment
} from '@/api/evaluationTrajectory.js'
import {
  CHANGE_LABELS, changeLabel, errorText, evidenceText, jobStatusLabel, localTime,
  formatQueryExpected, formatQueryOutput, metricPct, metricValue, relationLabel, shortId,
  sourceLabel, scoreStatusLabel, stageLabel
} from './evaluationCenterShared.js'

const props = defineProps({
  active: { type: Boolean, default: true },
  presetDatasetId: { type: String, default: '' },
  presetStage: { type: String, default: '' },
  presetNonce: { type: Number, default: 0 },
})
const emit = defineEmits(['open-dataset'])

const CHANGE_KEYS = ['fixed', 'regressed', 'same_correct', 'same_error']
const RELATION_KEYS = ['lost_scoring', 'gained_scoring', 'unscored_both']
const REVIEW_LABELS = {
  regressed: '退化', lost_scoring: '失去评分', gained_scoring: '新增评分',
  unscored_both: '双方未评分', execution_failed: '执行异常',
  insufficient_evidence: '证据不足', unsupported: '不支持评分',
}
const REASON_LABELS = {
  baseline_and_candidate_are_the_same_job: '基线和候选是同一个作业',
  baseline_and_candidate_are_the_same_run: '基线和候选使用同一次运行',
  evaluator_identity_mismatch: '评分器身份或版本不一致',
  dataset_digest_mismatch: '数据集版本不一致',
  no_planned_change_declared_reproduction_check: '未声明计划变化，按复现检查呈现',
}

const error = ref('')
const queryEvaluators = ref([])
const queryDatasets = ref([])
const selectDatasetId = ref('')
const datasetIdInput = ref('')
const datasetLoading = ref(false)
const datasetError = ref('')
const datasetNotice = ref('')
const selectedDataset = ref(null)
const selectedVariant = ref('')
const submitting = ref(false)
const submitError = ref('')
const lastSubmittedJobId = ref('')
const jobs = ref([])
const totalJobs = ref(0)
const offset = ref(0)
const jobLimit = 10
const listLoading = ref(false)
const listError = ref('')
const currentJobId = ref('')
const jobDetail = ref(null)
const detailLoading = ref(false)
const detailError = ref('')
const copyHint = ref('')
const cancellingJobId = ref('')
const compareBaselineId = ref('')
const compareCandidateId = ref('')
const compareInfo = ref({})
const compareResult = ref(null)
const compareError = ref('')
const comparing = ref(false)
const compareFilter = ref('all')
let datasetGeneration = 0
let listGeneration = 0
let detailGeneration = 0
let compareGeneration = 0
let submitGeneration = 0
let listTimer = null
let detailTimer = null
let detailPollToken = null
let listDirty = false
let disposed = false

const num = value => (value === null || value === undefined ? '—' : Number(value).toLocaleString('zh-CN'))
const metricsText = metrics => Object.entries(metrics || {})
  .map(([name, value]) => `${name}=${metricValue(value)}`).join('、') || '—'
const reasonLabel = value => REASON_LABELS[value] || value
const reviewLabel = value => REVIEW_LABELS[value] || value
const openSourceDataset = datasetId => {
  if (datasetId) emit('open-dataset', datasetId)
}

const evaluator = computed(() => {
  const stage = selectedDataset.value?.stage
  const list = Array.isArray(queryEvaluators.value) ? queryEvaluators.value : []
  return list.find(item => item.stage === stage) || null
})

const variantOptions = computed(() => {
  if (!selectedDataset.value) return []
  if (selectedDataset.value.stage === 'query_feedback') {
    return Array.isArray(evaluator.value?.variants) ? evaluator.value.variants : []
  }
  if (selectedDataset.value.stage === 'query_answer') {
    return Array.isArray(selectedDataset.value.available_versions)
      ? selectedDataset.value.available_versions : []
  }
  return []
})

const sourceNotice = computed(() => {
  if (!selectedDataset.value) return ''
  if (selectedDataset.value.stage === 'query_feedback') return '来源：离线回放（冻结 ERA5 数据源响应，不访问网络）'
  if (selectedDataset.value.source_type === 'query_answer_synthetic') return '来源：合成回答（仅用于验证评分器/流程，不代表线上模型改善）'
  if (selectedDataset.value.source_type === 'query_answer_recorded') return '来源：录制回答（脱敏录制，未重新调用模型）'
  if (selectedDataset.value.source_type === 'query_answer_mixed') return '来源：混合（含合成与录制回答，不归因为线上改善）'
  return `来源：${sourceLabel(selectedDataset.value.source_type)}`
})

const report = computed(() => compareResult.value?.report || null)
const experiment = computed(() => report.value?.experiment || {})
const comparison = computed(() => report.value?.comparison || {})
const businessChanges = computed(() => report.value?.business_changes || { metric: null, declared: false })
const cases = computed(() => (Array.isArray(report.value?.cases) ? report.value.cases : []))
const comparable = computed(() => experiment.value.comparable === true)
const plannedChanges = computed(() => (Array.isArray(experiment.value.planned_changes)
  ? experiment.value.planned_changes : []))
const isReproduction = computed(() => (experiment.value.notes || []).includes('no_planned_change_declared_reproduction_check'))
const hasSyntheticAnswer = computed(() => {
  if (experiment.value.stage !== 'query_answer') return false
  return plannedChanges.value.some(change =>
    change.baseline_source === 'synthetic' || change.candidate_source === 'synthetic')
    || sideSources.value.some(source => source === 'synthetic' || source === 'mixed')
})
const hasRecordedAnswer = computed(() => experiment.value.stage === 'query_answer'
  && (plannedChanges.value.some(change => change.baseline_source === 'recorded' || change.candidate_source === 'recorded')
    || sideSources.value.some(source => source === 'recorded')))
const sideSources = computed(() => {
  const sources = []
  for (const side of ['baseline', 'candidate']) {
    const recordings = experiment.value[side]?.versions?.recordings
    if (recordings && typeof recordings === 'object') {
      const values = new Set(Object.values(recordings).map(item => item?.source).filter(Boolean))
      if (values.size === 1) sources.push([...values][0])
      else if (values.size > 1) sources.push('mixed')
    }
  }
  return sources
})
const relationCounts = computed(() => {
  const counts = { paired: 0, lost_scoring: 0, gained_scoring: 0, unscored_both: 0 }
  for (const row of cases.value) counts[row.relation] = (counts[row.relation] || 0) + 1
  return counts
})
const reviewKinds = computed(() => (Array.isArray(report.value?.review) ? report.value.review : []))
const filteredCases = computed(() => {
  if (compareFilter.value === 'all') return cases.value
  if (Object.hasOwn(CHANGE_LABELS, compareFilter.value)) {
    return cases.value.filter(row => row.business_change === compareFilter.value)
  }
  return cases.value.filter(row => row.relation === compareFilter.value)
})
const compareSelectionHint = computed(() => {
  if (!compareBaselineId.value || !compareCandidateId.value) return ''
  if (compareBaselineId.value === compareCandidateId.value) return '基线和候选必须是两个不同的作业'
  const baseline = compareInfo.value[compareBaselineId.value]
  const candidate = compareInfo.value[compareCandidateId.value]
  if (!baseline || !candidate) return ''
  if (baseline.status !== 'completed' || candidate.status !== 'completed') return '只有已完成的实验才能比较'
  if (baseline.stage !== candidate.stage) return '两次实验的阶段不同，不能比较'
  if (baseline.dataset_id !== candidate.dataset_id) return '两次实验使用的数据集不同，不能比较'
  if (baseline.evaluator?.name !== candidate.evaluator?.name
      || baseline.evaluator?.version !== candidate.evaluator?.version) return '评分器版本不同，不能比较'
  return ''
})

function compareSelectionText(jobId) {
  if (!jobId) return '未选'
  const info = compareInfo.value[jobId]
  return info
    ? `${stageLabel(info.stage)} · ${info.variant || '未知变体'} · ${shortId(info.job_id, 10)}`
    : shortId(jobId, 12)
}

function needsManualReview(row) {
  if (row.candidate_output?.shape === 'open_text' || row.baseline_output?.shape === 'open_text') return true
  return row.relation === 'unscored_both' && row.candidate_status === 'unknown'
}

async function loadEvaluators() {
  try {
    const body = await listQueryExperimentEvaluators()
    if (disposed) return
    queryEvaluators.value = body.evaluators || []
    if (selectedDataset.value && !variantOptions.value.includes(selectedVariant.value)) {
      selectedVariant.value = variantOptions.value[0] || ''
    }
  } catch (exc) {
    if (!disposed) error.value = errorText(exc)
  }
}

async function loadQueryDatasets() {
  try {
    const [feedback, answer] = await Promise.all([
      listDatasetCatalog({ type: 'query_feedback', limit: 50 }),
      listDatasetCatalog({ type: 'query_answer', limit: 50 }),
    ])
    if (disposed) return
    queryDatasets.value = [...(feedback.items || []), ...(answer.items || [])]
  } catch {
    // 数据集选择列表失败不影响按 ID 载入；错误会在载入时明确呈现。
    queryDatasets.value = []
  }
}

async function loadDatasetDetail(datasetId, expectedStage = '') {
  const value = String(datasetId || '').trim().toLowerCase()
  if (!/^[0-9a-f]{64}$/.test(value)) {
    datasetError.value = '数据集 ID 应为 64 位十六进制摘要'
    return
  }
  const generation = ++datasetGeneration
  datasetLoading.value = true
  datasetError.value = ''
  datasetNotice.value = ''
  selectedDataset.value = null
  selectedVariant.value = ''
  try {
    const body = await getDatasetCatalogDetail(value)
    if (disposed || generation !== datasetGeneration) return
    if (expectedStage && body.stage !== expectedStage) {
      datasetError.value = `数据集阶段（${stageLabel(body.stage)}）与带入阶段（${stageLabel(expectedStage)}）不一致`
      return
    }
    if (!['query_feedback', 'query_answer'].includes(body.stage)) {
      datasetError.value = '该数据集不是问数数据集，不能提交问数实验'
      return
    }
    selectedDataset.value = body
    selectDatasetId.value = queryDatasets.value.some(item => item.dataset_id === value) ? value : ''
    datasetIdInput.value = value
    datasetNotice.value = body.stage === 'query_answer'
      ? '回答版本取数据集所有案例的交集；交集为空时禁止运行。'
      : '反馈版本取服务端 variants；每次只提交一侧。'
    if (queryEvaluators.value.length) {
      selectedVariant.value = variantOptions.value[0] || ''
    }
  } catch (exc) {
    if (!disposed && generation === datasetGeneration) datasetError.value = errorText(exc)
  } finally {
    if (!disposed && generation === datasetGeneration) datasetLoading.value = false
  }
}

async function loadSelectedDataset() {
  if (!selectDatasetId.value) return
  await loadDatasetDetail(selectDatasetId.value)
}

async function loadDatasetById() {
  await loadDatasetDetail(datasetIdInput.value)
}

function scheduleListPoll() {
  if (disposed || props.active === false || listTimer) return
  if (!jobs.value.some(job => ['queued', 'running'].includes(job.status))) return
  listTimer = setTimeout(async () => {
    listTimer = null
    if (disposed || props.active === false) return
    await loadExperiments()
  }, 3000)
}

async function loadExperiments() {
  const generation = ++listGeneration
  listLoading.value = true
  listError.value = ''
  try {
    const body = await listQueryExperiments({ offset: offset.value, limit: jobLimit })
    if (disposed || generation !== listGeneration) return false
    jobs.value = body.jobs || []
    totalJobs.value = body.total || 0
    offset.value = body.offset || 0
    return true
  } catch (exc) {
    if (!disposed && generation === listGeneration) listError.value = errorText(exc)
    return false
  } finally {
    if (!disposed && generation === listGeneration) {
      listLoading.value = false
      scheduleListPoll()
    }
  }
}

async function pageExperiments(direction) {
  const next = offset.value + direction * jobLimit
  if (next < 0) return
  offset.value = next
  await loadExperiments()
}

function stopDetailPoll() {
  if (detailTimer) {
    clearTimeout(detailTimer)
    detailTimer = null
  }
}

function scheduleDetailPoll() {
  if (detailTimer || disposed || props.active === false) return
  detailTimer = setTimeout(pollDetail, 2000)
}

async function pollDetail() {
  detailTimer = null
  if (disposed || props.active === false || !currentJobId.value) return
  const generation = detailGeneration
  if (detailPollToken === generation) return
  detailPollToken = generation
  const jobId = currentJobId.value
  try {
    const body = await getQueryExperiment(jobId)
    if (disposed || props.active === false || generation !== detailGeneration || jobId !== currentJobId.value) return
    jobDetail.value = body
    detailError.value = ''
    if (['queued', 'running'].includes(body.status)) scheduleDetailPoll()
    else await loadExperiments()
  } catch (exc) {
    if (generation === detailGeneration && jobId === currentJobId.value) {
      detailError.value = `${errorText(exc)}（作业 ID 已保留，可手动刷新）`
    }
  } finally {
    if (detailPollToken === generation) detailPollToken = null
  }
}

async function openJob(jobId) {
  if (!jobId) return
  currentJobId.value = jobId
  const generation = ++detailGeneration
  stopDetailPoll()
  detailPollToken = null
  jobDetail.value = null
  detailError.value = ''
  copyHint.value = ''
  detailLoading.value = true
  try {
    const body = await getQueryExperiment(jobId)
    if (disposed || generation !== detailGeneration) return
    jobDetail.value = body
    if (['queued', 'running'].includes(body.status)) scheduleDetailPoll()
  } catch (exc) {
    if (disposed || generation !== detailGeneration) return
    detailError.value = `${errorText(exc)}（作业 ID 已保留，可手动刷新）`
  } finally {
    if (!disposed && generation === detailGeneration) detailLoading.value = false
  }
}

async function refreshJob() {
  if (currentJobId.value) await openJob(currentJobId.value)
}

async function copyText(value, hint) {
  if (!value) return
  try {
    await navigator.clipboard.writeText(String(value))
    copyHint.value = hint
  } catch {
    detailError.value = '复制失败，请手动选择文本复制'
  }
}

async function submitExperiment() {
  if (submitting.value || disposed || !selectedDataset.value || !evaluator.value || !selectedVariant.value) return
  const generation = ++submitGeneration
  submitting.value = true
  submitError.value = ''
  const datasetId = selectedDataset.value.dataset_id
  const stage = selectedDataset.value.stage
  const variant = selectedVariant.value
  const kind = stage === 'query_feedback' ? 'query_feedback_rescore' : 'query_answer_rescore'
  const startedJobId = currentJobId.value
  try {
    const body = await submitQueryExperiment({
      dataset_id: datasetId,
      kind,
      evaluator: { name: evaluator.value.name, version: evaluator.value.version },
      variant,
    })
    if (disposed || generation !== submitGeneration) return
    // 提交回执即使页面已切走也必须保留最终作业 ID；请求本身不因切页签被取消。
    lastSubmittedJobId.value = body.job_id
    if (props.active === false) {
      listDirty = true
      return
    }
    const refreshed = await loadExperiments()
    if (disposed || generation !== submitGeneration) return
    // 刷新历史期间切走：不发起不可见详情请求，返回页面后再补刷新历史。
    if (props.active === false) {
      listDirty = true
      return
    }
    if (selectedDataset.value?.dataset_id !== datasetId || selectedVariant.value !== variant
        || currentJobId.value !== startedJobId) return
    if (!refreshed) {
      // 隐藏后又快速返回导致列表代次作废：重新刷新一次，再打开作业详情。
      await loadExperiments()
      if (disposed || generation !== submitGeneration) return
      if (props.active === false) {
        listDirty = true
        return
      }
      // 二次刷新期间用户可能已主动查看其他作业或切换选择，不得覆盖用户选择。
      if (selectedDataset.value?.dataset_id !== datasetId || selectedVariant.value !== variant
          || currentJobId.value !== startedJobId) return
    }
    await openJob(body.job_id)
  } catch (exc) {
    // 提交失败回执不因切走页签而丢弃，返回页面后仍能看到错误。
    if (!disposed && generation === submitGeneration
        && selectedDataset.value?.dataset_id === datasetId && selectedVariant.value === variant) {
      submitError.value = errorText(exc)
    }
  } finally {
    if (!disposed && generation === submitGeneration) submitting.value = false
  }
}

async function cancelJob(jobId) {
  if (!jobId || cancellingJobId.value === jobId) return
  cancellingJobId.value = jobId
  try {
    await cancelQueryExperiment(jobId)
    if (disposed) return
    await loadExperiments()
    if (currentJobId.value === jobId) await openJob(jobId)
  } catch (exc) {
    if (!disposed) listError.value = errorText(exc)
  } finally {
    if (cancellingJobId.value === jobId) cancellingJobId.value = ''
  }
}

function jobInfo(job) {
  return {
    job_id: job.job_id,
    dataset_id: job.dataset_id,
    stage: job.stage,
    variant: job.variant || null,
    source: job.source || null,
    evaluator: { ...(job.evaluator || {}) },
    status: job.status,
  }
}

function setCompareSide(side, job) {
  if (!job?.job_id) return
  compareInfo.value = { ...compareInfo.value, [job.job_id]: jobInfo(job) }
  if (side === 'baseline') {
    compareBaselineId.value = job.job_id
    if (compareCandidateId.value === job.job_id) compareCandidateId.value = ''
  } else {
    compareCandidateId.value = job.job_id
    if (compareBaselineId.value === job.job_id) compareBaselineId.value = ''
  }
  compareGeneration++
  comparing.value = false
  compareResult.value = null
  compareError.value = ''
  compareFilter.value = 'all'
}

function swapCompareSides() {
  [compareBaselineId.value, compareCandidateId.value] =
    [compareCandidateId.value, compareBaselineId.value]
  compareGeneration++
  comparing.value = false
  compareResult.value = null
  compareError.value = ''
  compareFilter.value = 'all'
  if (compareBaselineId.value && compareCandidateId.value && !compareSelectionHint.value) {
    runCompare()
  }
}

async function runCompare() {
  if (!compareBaselineId.value || !compareCandidateId.value || comparing.value || disposed) return
  if (compareSelectionHint.value) {
    compareError.value = compareSelectionHint.value
    compareResult.value = null
    return
  }
  const generation = ++compareGeneration
  comparing.value = true
  compareError.value = ''
  compareResult.value = null
  compareFilter.value = 'all'
  try {
    const body = await compareQueryExperiments(compareBaselineId.value, compareCandidateId.value)
    if (disposed || generation !== compareGeneration) return
    compareResult.value = body
  } catch (exc) {
    if (!disposed && generation === compareGeneration) {
      compareResult.value = null
      compareError.value = errorText(exc)
    }
  } finally {
    if (!disposed && generation === compareGeneration) comparing.value = false
  }
}

function clearTransientForHidden() {
  // 提交状态独立于可见性：切走只停止轮询/读取，不释放提交锁，也不丢弃提交回执。
  listGeneration++
  detailGeneration++
  compareGeneration++
  datasetGeneration++
  listLoading.value = false
  detailLoading.value = false
  comparing.value = false
  datasetLoading.value = false
  stopDetailPoll()
  if (listTimer) {
    clearTimeout(listTimer)
    listTimer = null
  }
  detailPollToken = null
}

watch(() => props.active, (active) => {
  if (active === false) {
    clearTransientForHidden()
    return
  }
  if (listDirty) {
    listDirty = false
    loadExperiments()
  }
  if (['queued', 'running'].includes(jobDetail.value?.status)) scheduleDetailPoll()
  scheduleListPoll()
})

watch(() => [props.presetDatasetId, props.presetStage, props.presetNonce], async ([datasetId, stage]) => {
  if (!datasetId) return
  await loadDatasetDetail(datasetId, stage || '')
})

onMounted(async () => {
  const tasks = [loadEvaluators(), loadQueryDatasets(), loadExperiments()]
  if (props.presetDatasetId) {
    datasetIdInput.value = props.presetDatasetId
    tasks.push(loadDatasetDetail(props.presetDatasetId, props.presetStage || ''))
  }
  await Promise.all(tasks)
})

onBeforeUnmount(() => {
  disposed = true
  listGeneration++
  detailGeneration++
  compareGeneration++
  submitGeneration++
  datasetGeneration++
  stopDetailPoll()
  if (listTimer) {
    clearTimeout(listTimer)
    listTimer = null
  }
})
</script>

<style scoped>
.evaluation-subpanel { display: grid; gap: 4px; padding: 14px 18px 20px; box-sizing: border-box; min-width: 0; }
.section-title { display: flex; align-items: baseline; flex-wrap: wrap; gap: 8px; margin: 14px 0 8px; font-size: 13px; }
.sub-title { margin: 12px 0 6px; font-size: 12px; }
.hint { font-size: 11px; font-weight: 400; color: var(--text-3, #999); }
.toolbar { display: flex; align-items: flex-end; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; }
.field { display: grid; gap: 3px; font-size: 11px; color: var(--text-2, #666); }
.readonly-value { font-size: 12px; color: var(--text-1, #333); padding: 5px 2px; }
.select { border: 1px solid var(--border-2, #e8e8e8); border-radius: 4px; background: var(--bg-container, #fff); color: inherit; font: inherit; font-size: 12px; padding: 5px 8px; max-width: 100%; }
.select.search { min-width: 240px; }
.primary, .ghost { border-radius: 4px; padding: 6px 12px; font: inherit; font-size: 12px; cursor: pointer; white-space: nowrap; }
.primary { border: 1px solid var(--color-primary, #1890ff); background: var(--color-primary, #1890ff); color: #fff; }
.ghost { border: 1px solid var(--border-2, #e8e8e8); background: var(--bg-container, #fff); color: inherit; }
.primary:disabled, .ghost:disabled { opacity: 0.55; cursor: not-allowed; }
.alert { margin: 0 0 8px; padding: 8px 10px; border-radius: 4px; background: var(--color-danger-bg, #fff0ef); color: #a52e29; font-size: 12px; }
.inline-error { margin: 0 0 8px; color: #a52e29; font-size: 12px; }
.inline-list { margin: 8px 0; font-size: 12px; }
.muted { color: var(--text-3, #999); font-size: 11px; }
.empty-hint { padding: 12px 4px; font-size: 12px; color: var(--text-3, #999); }
.dataset-context, .report-head { padding: 10px 12px; border: 1px solid var(--border-2, #e8e8e8); border-radius: 6px; margin: 8px 0; min-width: 0; }
.table-wrap { overflow-x: auto; max-width: 100%; }
.table { width: 100%; min-width: 760px; border-collapse: collapse; font-size: 12px; }
.table th, .table td { padding: 6px 8px; border-bottom: 1px solid var(--border-1, #f0f0f0); text-align: left; vertical-align: top; }
.table th { background: var(--table-header-bg, #fafafa); color: var(--text-2, #666); font-weight: 600; font-size: 11px; white-space: nowrap; }
.table .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.table tr.active { background: var(--bg-hover, #f5f8ff); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.wrap { max-width: 280px; white-space: pre-wrap; word-break: break-word; }
.break { word-break: break-all; }
.nowrap { white-space: nowrap; }
.link { border: none; background: none; padding: 0 4px 0 0; color: var(--color-primary, #1890ff); font: inherit; font-size: 12px; cursor: pointer; }
.link:disabled { color: var(--text-3, #999); cursor: not-allowed; }
.chip { display: inline-block; margin: 0 8px 4px 0; padding: 2px 8px; border-radius: 10px; background: var(--bg-muted, #f2f3f5); font-size: 11px; color: var(--text-2, #666); border: 1px solid transparent; }
.chip.filter { cursor: pointer; font: inherit; font-size: 11px; }
.chip.filter.active { background: var(--bg-hover, #f5f8ff); color: var(--text-1, #333); border-color: var(--color-primary, #1890ff); }
.chip.old { opacity: 0.55; }
.filter-row { display: flex; flex-wrap: wrap; gap: 4px; margin: 6px 0; }
.tag-row { display: flex; flex-wrap: wrap; gap: 4px; margin: 4px 0; }
.tag { display: inline-block; padding: 0 6px; border-radius: 3px; font-size: 10px; background: var(--bg-muted, #f2f3f5); color: var(--text-2, #666); white-space: nowrap; margin-right: 4px; }
.tag.warn { background: var(--color-warning-bg, #fff7e5); color: #8c5c08; }
.tag.ok { background: var(--color-success-bg, #eaf8f1); color: #106a49; }
.tag.soft { background: var(--bg-muted, #f2f3f5); color: var(--text-2, #666); }
.reason-list { margin: 4px 0 0; padding-left: 18px; }
.manual-note { display: block; font-size: 10px; }
.stat-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px; margin: 8px 0; }
.stat { display: grid; gap: 2px; padding: 8px 10px; border: 1px solid var(--border-2, #e8e8e8); border-radius: 5px; min-width: 0; }
.stat-value { font-size: 15px; font-weight: 600; }
.stat-label { font-size: 11px; color: var(--text-3, #999); }
</style>
