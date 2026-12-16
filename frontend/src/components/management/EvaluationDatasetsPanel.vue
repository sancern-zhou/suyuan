<template>
  <section class="evaluation-subpanel datasets-panel">
    <p v-if="error" class="alert" role="alert">{{ error }}</p>

    <h3 class="section-title">冻结数据集<span class="hint">仅列出当前管理员冻结的诊断数据集与问数数据集；按类型/名称检索，稳定分页</span></h3>
    <div class="toolbar">
      <select v-model="typeFilter" class="select" :disabled="catalogLoading" @change="searchCatalog">
        <option value="">全部类型</option>
        <option v-for="option in TYPE_OPTIONS" :key="option.value" :value="option.value">{{ option.label }}</option>
      </select>
      <input v-model.trim="searchText" type="search" class="select search" maxlength="128"
             placeholder="按名称或数据集 ID 前缀检索" @keyup.enter="searchCatalog" />
      <button type="button" class="primary" :disabled="catalogLoading" @click="searchCatalog">检索</button>
      <button type="button" class="ghost" :disabled="catalogLoading" @click="refreshCatalog">刷新</button>
      <span class="muted">
        共 {{ num(catalog.total) }} 条 · 扫描 {{ num(catalog.scanned) }} 份 · {{ catalog.scan_seconds ?? '—' }}s
      </span>
    </div>
    <p v-if="catalog.corrupt_count" class="alert" role="alert">
      目录中另有 {{ num(catalog.corrupt_count) }} 份损坏数据集条目无法读取，未计入结果，请核查存储。
    </p>
    <p v-if="catalogLoading" class="muted">正在检索数据集目录…</p>
    <p v-else-if="!catalog.items.length" class="empty-hint">
      {{ catalog.total ? '当前页没有更多记录。' : '还没有可用的冻结数据集。下方可按 ID 打开，或导入本地脱敏问数样例。' }}
    </p>
    <div v-else class="table-wrap">
      <table class="table">
        <thead>
          <tr>
            <th>名称</th><th>阶段</th><th class="num">案例数</th>
            <th>可用版本</th><th>来源</th><th>数据集 ID</th><th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in catalog.items" :key="item.dataset_id" :class="{ active: detail && detail.dataset_id === item.dataset_id }">
            <td>{{ item.name || '未命名' }}</td>
            <td>{{ stageLabel(item.stage) }}</td>
            <td class="num">{{ num(item.case_count) }}</td>
            <td class="muted wrap">{{ versionsList(item.available_versions) }}</td>
            <td>{{ sourceLabel(item.source_type) }}</td>
            <td class="mono" :title="item.dataset_id">{{ shortId(item.dataset_id, 14) }}</td>
            <td class="nowrap">
              <button type="button" class="link" @click="openDetail(item.dataset_id)">查看</button>
              <button type="button" class="link" :disabled="!canRunStage(item.stage, item.available_versions)"
                      @click="runDataset(item.dataset_id, item.stage)">运行</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="pager">
      <button type="button" class="ghost" :disabled="catalog.offset <= 0 || catalogLoading" @click="pageCatalog(-1)">上一页</button>
      <span class="muted">第 {{ Math.floor(catalog.offset / catalogLimit) + 1 }} 页 · 每页 {{ catalogLimit }} 条</span>
      <button type="button" class="ghost"
              :disabled="catalog.offset + catalogLimit >= catalog.total || catalogLoading"
              @click="pageCatalog(1)">下一页</button>
    </div>

    <h3 class="section-title">按 ID 打开<span class="hint">只读元数据与脱敏案例摘要，不读取实时轨迹</span></h3>
    <div class="toolbar">
      <input v-model.trim="openIdInput" type="text" class="select search" maxlength="64"
             placeholder="粘贴 64 位数据集 ID" @keyup.enter="openInputDataset" />
      <button type="button" class="ghost" :disabled="detailLoading || !openIdInput" @click="openInputDataset">
        {{ detailLoading ? '读取中…' : '打开' }}
      </button>
    </div>
    <p v-if="detailError" class="inline-error">{{ detailError }}</p>

    <template v-if="detail">
      <div class="detail-card">
        <div class="detail-head">
          <div>
            <h4>{{ detail.name || '未命名数据集' }}</h4>
            <p class="mono break">{{ detail.dataset_id }}
              <button type="button" class="link" @click="copyDatasetId">复制 ID</button>
              <span v-if="copied" class="muted">已复制</span>
            </p>
          </div>
          <div class="nowrap">
            <span class="tag soft">{{ stageLabel(detail.stage) }}</span>
            <span class="tag">{{ sourceLabel(detail.source_type) }}</span>
          </div>
        </div>
        <div class="stat-row">
          <div class="stat"><span class="stat-value">{{ num(detail.case_count) }}</span><span class="stat-label">案例</span></div>
          <div class="stat"><span class="stat-value">{{ versionsList(detail.available_versions) }}</span><span class="stat-label">实际可用版本</span></div>
          <div class="stat" :class="{ warn: detail.manual_review_count }">
            <span class="stat-value">{{ num(detail.manual_review_count) }}</span><span class="stat-label">待人工项</span>
          </div>
          <div class="stat"><span class="stat-value">{{ num(detail.schema_version) }}</span><span class="stat-label">数据集结构版本</span></div>
        </div>
        <p v-if="!canRunStage(detail.stage, detail.available_versions)" class="alert" role="alert">
          {{ detail.stage === 'query_answer'
            ? '回答版本交集为空：没有所有案例都提供的回答变体，禁止运行实验。'
            : '当前数据集没有可运行的版本。' }}
        </p>
        <div class="toolbar">
          <button type="button" class="primary" :disabled="!canRunStage(detail.stage, detail.available_versions)"
                  @click="runDataset(detail.dataset_id, detail.stage)">
            {{ runLabel(detail.stage) }}
          </button>
          <span class="muted">实验将在「评测实验」页提交，每次只运行一侧版本。</span>
        </div>
        <div class="table-wrap">
          <table class="table">
            <thead><tr><th>案例 ID</th><th>核验状态</th><th>脱敏证据引用</th></tr></thead>
            <tbody>
              <tr v-for="caseRow in detail.cases" :key="caseRow.case_id">
                <td class="mono" :title="caseRow.case_id">{{ shortId(caseRow.case_id, 16) }}</td>
                <td><span class="tag" :class="caseRow.verification_status === 'manual' ? 'warn' : 'soft'">
                  {{ verificationLabel(caseRow.verification_status) }}
                </span></td>
                <td class="wrap">{{ (caseRow.evidence_refs || []).join('；') || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </template>

    <h3 class="section-title">问数样例导入<span class="hint">仅导入本地脱敏 JSON；冻结后不可变，修改须生成新数据集</span></h3>
    <p class="muted">
      首版只接受离线回放支持的 ERA5 冻结输入与已录制/合成回答（1–20 例，请求体不超过 256KB，时间跨度不超过 31 天）。
      禁止上传脚本、文件路径、网络地址、凭据或外部数据源配置；回答必须显式标注 recorded 或 synthetic。
    </p>
    <div class="toolbar">
      <button type="button" class="ghost" @click="fillTemplate('query_feedback')">填入反馈示例</button>
      <button type="button" class="ghost" @click="fillTemplate('query_answer')">填入回答示例</button>
      <button type="button" class="ghost" @click="downloadTemplate('query_feedback')">下载反馈模板</button>
      <button type="button" class="ghost" @click="downloadTemplate('query_answer')">下载回答模板</button>
      <label class="ghost file-pick">
        选择本地 JSON
        <input type="file" accept=".json,application/json" @change="pickFile" />
      </label>
    </div>
    <p v-if="importError" class="alert" role="alert">{{ importError }}</p>
    <textarea v-model="importText" class="import-textarea" rows="9" spellcheck="false"
              placeholder="粘贴或选择问数样例 JSON（含 stage、name、cases）"
              @input="invalidatePreview"></textarea>
    <div class="toolbar">
      <button type="button" class="primary" :disabled="queryPreviewing || !importText.trim()" @click="previewImport">
        {{ queryPreviewing ? '校验中…' : '预览导入样例' }}
      </button>
      <span v-if="queryPreviewing" class="muted">校验过程中修改内容会使本次预览失效。</span>
    </div>
    <template v-if="queryPreview">
      <div class="preview-card">
        <h4 class="sub-title">导入预览<span class="hint">预览不落盘；确认保存时服务端会重新构造并核对摘要</span></h4>
        <div class="stat-row">
          <div class="stat"><span class="stat-value">{{ stageLabel(queryPreview.stage) }}</span><span class="stat-label">阶段</span></div>
          <div class="stat"><span class="stat-value">{{ num(queryPreview.total) }}</span><span class="stat-label">案例数量</span></div>
          <div class="stat"><span class="stat-value">{{ sourceLabel(queryPreview.source_type) }}</span><span class="stat-label">来源</span></div>
          <div class="stat" :class="{ warn: queryPreview.pending_manual_count }">
            <span class="stat-value">{{ num(queryPreview.pending_manual_count) }}</span><span class="stat-label">待人工项</span>
          </div>
          <div class="stat"><span class="stat-value">{{ versionsList(queryPreview.available_versions) }}</span><span class="stat-label">实际可用版本</span></div>
        </div>
        <p class="muted">
          名称 {{ queryPreview.name }} · 规范化摘要 <span class="mono">{{ shortId(queryPreview.preview_hash, 16) }}</span>
        </p>
        <p v-if="queryPreview.stage === 'query_answer' && !queryPreview.available_versions?.length" class="alert" role="alert">
          回答版本交集为空：没有所有案例都提供的回答变体，保存后也不能运行回答实验。
        </p>
        <button type="button" class="primary" :disabled="queryImporting" @click="saveImport">
          {{ queryImporting ? '保存中…' : '确认保存为冻结数据集' }}
        </button>
      </div>
    </template>
    <p v-if="importNotice" class="inline-list">
      {{ importNotice }}
      <button v-if="importedDatasetId" type="button" class="link" @click="openDetail(importedDatasetId)">查看数据集</button>
      <button v-if="importedDatasetId" type="button" class="link" @click="runDataset(importedDatasetId, importedStage)">运行实验</button>
    </p>
  </section>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import {
  createQueryDataset, getDatasetCatalogDetail, listDatasetCatalog, previewQueryDataset
} from '@/api/evaluationTrajectory.js'
import {
  errorText, fieldErrorsText, shortId, sourceLabel, stageLabel
} from './evaluationCenterShared.js'
import { TEMPLATE_FILE_NAMES, serializeTemplate, templateForStage } from './queryDatasetTemplates.js'

const props = defineProps({
  active: { type: Boolean, default: true },
  openDatasetId: { type: String, default: '' },
  openDatasetNonce: { type: Number, default: 0 },
})
const emit = defineEmits(['run-dataset', 'open-dataset'])

const TYPE_OPTIONS = [
  { value: 'diagnostic', label: '冻结诊断' },
  { value: 'query_feedback', label: '问数反馈' },
  { value: 'query_answer', label: '问数回答' },
]
const MAX_IMPORT_BYTES = 256 * 1024
const catalogLimit = 10
const VERIFICATION_LABELS = {
  deterministic: '确定性核验', manual: '待人工复核', frozen_diagnostic: '冻结诊断',
}

const error = ref('')
const catalog = ref({ total: 0, offset: 0, limit: catalogLimit, items: [], scanned: 0, corrupt_count: 0, scan_seconds: null })
const typeFilter = ref('')
const searchText = ref('')
const catalogLoading = ref(false)
const openIdInput = ref('')
const detail = ref(null)
const detailError = ref('')
const detailLoading = ref(false)
const copied = ref(false)
const importText = ref('')
const importError = ref('')
const importNotice = ref('')
const queryPreviewing = ref(false)
const queryImporting = ref(false)
const queryPreview = ref(null)
const importedDatasetId = ref('')
const importedStage = ref('')
let catalogGeneration = 0
let detailGeneration = 0
let previewGeneration = 0
let saveGeneration = 0
let disposed = false

const num = value => (value === null || value === undefined ? '—' : Number(value).toLocaleString('zh-CN'))
const versionsList = list => (Array.isArray(list) && list.length ? list.join('、') : '无')
const verificationLabel = value => VERIFICATION_LABELS[value] || value || '—'
const canRunStage = (stage, versions) => {
  if (stage === 'context_diagnostics') return true
  if (stage === 'query_feedback' || stage === 'query_answer') return Array.isArray(versions) && versions.length > 0
  return false
}
const runLabel = stage => ({
  context_diagnostics: '运行诊断复评',
  query_feedback: '运行问数反馈实验',
  query_answer: '运行问数回答实验',
}[stage] || '运行实验')

const parsedImport = computed(() => {
  try {
    const parsed = JSON.parse(importText.value)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
      return { error: 'JSON 顶层必须是对象（包含 stage、name、cases）' }
    }
    const extra = Object.keys(parsed).filter(key => !['stage', 'name', 'cases'].includes(key))
    if (extra.length) return { error: `顶层包含不允许的字段：${extra.join('、')}` }
    if (!['query_feedback', 'query_answer'].includes(parsed.stage)) {
      return { error: 'stage 只支持 query_feedback 或 query_answer' }
    }
    if (typeof parsed.name !== 'string' || !parsed.name.trim()) return { error: 'name 必须是非空字符串' }
    if (!Array.isArray(parsed.cases)) return { error: 'cases 必须是案例列表' }
    return { payload: { stage: parsed.stage, name: parsed.name, cases: parsed.cases } }
  } catch {
    return { error: 'JSON 解析失败，请检查文件或粘贴内容' }
  }
})

function clearImportMessages() {
  importError.value = ''
  importNotice.value = ''
}

function invalidatePreview() {
  previewGeneration++
  queryPreview.value = null
  queryPreviewing.value = false
  clearImportMessages()
  importedDatasetId.value = ''
  importedStage.value = ''
}

function fillTemplate(stage) {
  importText.value = serializeTemplate(stage)
  invalidatePreview()
}

function downloadTemplate(stage) {
  try {
    const blob = new Blob([serializeTemplate(stage)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = TEMPLATE_FILE_NAMES[stage]
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  } catch {
    importError.value = '当前环境无法下载模板，请使用「填入示例」后复制内容'
  }
}

async function pickFile(event) {
  const file = event.target?.files?.[0]
  event.target.value = ''
  if (!file) return
  if (file.size > MAX_IMPORT_BYTES) {
    importText.value = ''
    invalidatePreview()
    importError.value = '文件不能超过 256KB'
    return
  }
  let text
  try {
    text = await file.text()
  } catch {
    invalidatePreview()
    importError.value = '读取本地文件失败'
    return
  }
  if (text.length > MAX_IMPORT_BYTES) {
    invalidatePreview()
    importError.value = '文件不能超过 256KB'
    return
  }
  importText.value = text
  invalidatePreview()
}

async function loadCatalog() {
  const generation = ++catalogGeneration
  catalogLoading.value = true
  error.value = ''
  try {
    const body = await listDatasetCatalog({
      type: typeFilter.value, q: searchText.value, offset: catalog.value.offset, limit: catalogLimit,
    })
    if (disposed || generation !== catalogGeneration) return
    catalog.value = { ...body, limit: catalogLimit }
  } catch (exc) {
    if (!disposed && generation === catalogGeneration) error.value = errorText(exc)
  } finally {
    if (!disposed && generation === catalogGeneration) catalogLoading.value = false
  }
}

async function refreshCatalog() {
  await loadCatalog()
}

async function searchCatalog() {
  catalog.value = { ...catalog.value, offset: 0 }
  await loadCatalog()
}

async function pageCatalog(direction) {
  const next = catalog.value.offset + direction * catalogLimit
  if (next < 0) return
  catalog.value = { ...catalog.value, offset: next }
  await loadCatalog()
}

async function loadDetail(datasetId) {
  const value = String(datasetId || '').trim().toLowerCase()
  if (!/^[0-9a-f]{64}$/.test(value)) {
    detailError.value = '数据集 ID 应为 64 位十六进制摘要'
    return
  }
  const generation = ++detailGeneration
  detailLoading.value = true
  detailError.value = ''
  copied.value = false
  try {
    const body = await getDatasetCatalogDetail(value)
    if (disposed || generation !== detailGeneration) return
    detail.value = body
    openIdInput.value = value
  } catch (exc) {
    if (!disposed && generation === detailGeneration) {
      detail.value = null
      detailError.value = errorText(exc)
    }
  } finally {
    if (!disposed && generation === detailGeneration) detailLoading.value = false
  }
}

async function openDetail(datasetId) {
  await loadDetail(datasetId)
}

async function openInputDataset() {
  await loadDetail(openIdInput.value)
}

async function copyDatasetId() {
  if (!detail.value?.dataset_id) return
  try {
    await navigator.clipboard.writeText(detail.value.dataset_id)
    copied.value = true
  } catch {
    detailError.value = '复制失败，请手动选择 ID'
  }
}

function runDataset(datasetId, stage) {
  if (!datasetId || !stage) return
  const source = detail.value?.dataset_id === datasetId
    ? detail.value
    : catalog.value.items.find(item => item.dataset_id === datasetId)
  if (stage === 'query_feedback' || stage === 'query_answer') {
    const versions = source?.available_versions
    if (!Array.isArray(versions) || !versions.length) return
  }
  emit('run-dataset', { dataset_id: datasetId, stage })
}

async function previewImport() {
  if (!importText.value.trim() || queryPreviewing.value || disposed) return
  clearImportMessages()
  const parsed = parsedImport.value
  if (parsed.error) {
    importError.value = parsed.error
    queryPreview.value = null
    return
  }
  const generation = ++previewGeneration
  queryPreviewing.value = true
  queryPreview.value = null
  try {
    const body = await previewQueryDataset(parsed.payload)
    if (disposed || generation !== previewGeneration) return
    queryPreview.value = body
  } catch (exc) {
    if (!disposed && generation === previewGeneration) {
      queryPreview.value = null
      const details = fieldErrorsText(exc)
      importError.value = `${errorText(exc)}${details ? `（${details}）` : ''}`
    }
  } finally {
    if (!disposed && generation === previewGeneration) queryPreviewing.value = false
  }
}

async function saveImport() {
  if (!queryPreview.value || queryImporting.value || disposed) return
  const parsed = parsedImport.value
  if (parsed.error || !queryPreview.value.preview_hash) {
    queryPreview.value = null
    importError.value = parsed.error || '预览已失效，请重新预览'
    return
  }
  const generation = ++saveGeneration
  queryImporting.value = true
  clearImportMessages()
  const payload = parsed.payload
  const previewHash = queryPreview.value.preview_hash
  try {
    const body = await createQueryDataset(payload, previewHash)
    if (disposed || generation !== saveGeneration) return
    queryPreview.value = null
    importedDatasetId.value = body.dataset_id
    importedStage.value = body.stage
    importNotice.value = `已保存为冻结数据集（${body.dataset_id.slice(0, 12)}…）`
    await loadCatalog()
    if (disposed || generation !== saveGeneration) return
    await loadDetail(body.dataset_id)
  } catch (exc) {
    if (disposed || generation !== saveGeneration) return
    queryPreview.value = null
    const details = fieldErrorsText(exc)
    importError.value = `${errorText(exc)}${details ? `（${details}）` : ''}`
  } finally {
    if (!disposed && generation === saveGeneration) queryImporting.value = false
  }
}

watch(() => props.active, (active) => {
  if (active === false) {
    catalogGeneration++
    detailGeneration++
    catalogLoading.value = false
    detailLoading.value = false
  }
})

watch(() => [props.openDatasetId, props.openDatasetNonce], async ([datasetId]) => {
  if (!datasetId) return
  openIdInput.value = String(datasetId)
  await loadDetail(datasetId)
})

onMounted(async () => {
  const tasks = [loadCatalog()]
  if (props.openDatasetId) {
    openIdInput.value = props.openDatasetId
    tasks.push(loadDetail(props.openDatasetId))
  }
  await Promise.all(tasks)
})
</script>

<style scoped>
.evaluation-subpanel { display: grid; gap: 4px; padding: 14px 18px 20px; box-sizing: border-box; min-width: 0; }
.section-title { display: flex; align-items: baseline; flex-wrap: wrap; gap: 8px; margin: 14px 0 8px; font-size: 13px; }
.hint { font-size: 11px; font-weight: 400; color: var(--text-3, #999); }
.sub-title { margin: 12px 0 6px; font-size: 12px; }
.toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; margin-bottom: 8px; }
.select { border: 1px solid var(--border-2, #e8e8e8); border-radius: 4px; background: var(--bg-container, #fff); color: inherit; font: inherit; font-size: 12px; padding: 5px 8px; }
.select.search { min-width: 240px; max-width: 100%; }
.primary, .ghost { border-radius: 4px; padding: 6px 12px; font: inherit; font-size: 12px; cursor: pointer; white-space: nowrap; }
.primary { border: 1px solid var(--color-primary, #1890ff); background: var(--color-primary, #1890ff); color: #fff; }
.ghost { border: 1px solid var(--border-2, #e8e8e8); background: var(--bg-container, #fff); color: inherit; }
.primary:disabled, .ghost:disabled { opacity: 0.55; cursor: not-allowed; }
.file-pick { position: relative; overflow: hidden; display: inline-flex; align-items: center; }
.file-pick input { position: absolute; inset: 0; opacity: 0; cursor: pointer; }
.pager { display: flex; align-items: center; gap: 8px; margin: 8px 0; }
.alert { margin: 0 0 8px; padding: 8px 10px; border-radius: 4px; background: var(--color-danger-bg, #fff0ef); color: #a52e29; font-size: 12px; }
.inline-error { margin: 0 0 8px; color: #a52e29; font-size: 12px; }
.inline-list { margin: 8px 0; font-size: 12px; }
.muted { color: var(--text-3, #999); font-size: 11px; }
.empty-hint { padding: 12px 4px; font-size: 12px; color: var(--text-3, #999); }
.table-wrap { overflow-x: auto; max-width: 100%; }
.table { width: 100%; min-width: 680px; border-collapse: collapse; font-size: 12px; }
.table th, .table td { padding: 6px 8px; border-bottom: 1px solid var(--border-1, #f0f0f0); text-align: left; vertical-align: top; }
.table th { background: var(--table-header-bg, #fafafa); color: var(--text-2, #666); font-weight: 600; font-size: 11px; white-space: nowrap; }
.table .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.table tr.active { background: var(--bg-hover, #f5f8ff); }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
.wrap { max-width: 320px; white-space: pre-wrap; word-break: break-word; }
.break { word-break: break-all; }
.nowrap { white-space: nowrap; }
.link { border: none; background: none; padding: 0 4px 0 0; color: var(--color-primary, #1890ff); font: inherit; font-size: 12px; cursor: pointer; }
.link:disabled { color: var(--text-3, #999); cursor: not-allowed; }
.detail-card, .preview-card { margin-top: 8px; padding: 12px 14px; border: 1px solid var(--border-2, #e8e8e8); border-radius: 6px; min-width: 0; }
.detail-head { display: flex; align-items: flex-start; justify-content: space-between; flex-wrap: wrap; gap: 8px; }
.detail-head h4 { margin: 0 0 4px; font-size: 13px; }
.detail-head p { margin: 0 0 6px; font-size: 12px; }
.stat-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px; margin: 8px 0; }
.stat { display: grid; gap: 2px; padding: 8px 10px; border: 1px solid var(--border-2, #e8e8e8); border-radius: 5px; min-width: 0; }
.stat.warn .stat-value { color: #8c5c08; }
.stat-value { font-size: 15px; font-weight: 600; word-break: break-word; }
.stat-label { font-size: 11px; color: var(--text-3, #999); }
.tag { display: inline-block; padding: 0 6px; border-radius: 3px; font-size: 10px; background: var(--bg-muted, #f2f3f5); color: var(--text-2, #666); white-space: nowrap; margin-right: 4px; }
.tag.warn { background: var(--color-warning-bg, #fff7e5); color: #8c5c08; }
.tag.soft { background: var(--bg-muted, #f2f3f5); color: var(--text-2, #666); }
.import-textarea { width: 100%; box-sizing: border-box; border: 1px solid var(--border-2, #e8e8e8); border-radius: 4px; padding: 8px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 11px; resize: vertical; background: var(--bg-container, #fff); color: inherit; }
</style>
