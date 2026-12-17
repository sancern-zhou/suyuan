<template>
  <section class="eval-panel" aria-label="江苏研判评测">
    <p v-if="!isAdmin" class="error" role="alert">需要管理员权限</p>
    <template v-else>
    <header class="toolbar">
      <div><h2>研判评测</h2><p>历史结果评测 · 专家先标注，评分只对照结构化结论</p></div>
      <div class="controls">
        <label>场景 <select v-model="scene" @change="refresh"><option value="order">故障工单审核</option><option value="event">智能事件研判</option></select></label>
        <button :disabled="busy" @click="refresh">刷新</button>
      </div>
    </header>
    <p v-if="error" class="error" role="alert">{{ error }}</p>
    <div class="layout">
      <aside class="card samples">
        <div class="row"><strong>待独立标注历史研判</strong><button :disabled="busy || !selected.length" @click="createDataset">创建盲标批次</button></div>
          <p class="hint">仅列已归档版本。列表隐藏 AI 结论和原人工结论。冻结批次后，先看脱敏证据、独立标注，全部样本标注并锁定后才揭示 AI 结论。</p>
        <article v-for="source in sources" :key="sourceKey(source)" class="sample">
          <input v-model="selected" type="checkbox" :value="source" />
          <div class="source-content"><strong>{{ source.subject_id }}</strong><small>版本 {{ source.version }} · {{ formatDate(source.updated_at) }}</small></div>
        </article>
        <button v-if="sources.length" class="secondary" :disabled="busy" @click="loadMore">加载更多</button>
        <p v-if="!sources.length" class="hint">没有已归档且含人工复核动作的历史版本。没有足够此类样本时，不能用这些统计评估业务准确率。</p>
      </aside>
      <main class="card workspace">
        <div class="row"><label>评测批次 <select v-model="datasetId" @change="loadDataset"><option value="">选择已冻结批次</option><option v-for="item in datasets" :key="item.dataset_id" :value="item.dataset_id">{{ item.name }} · {{ item.labeled }}/{{ item.total }} 已标注{{ item.scored ? ' · 已揭示' : '' }}</option></select></label><button :disabled="!canScore || busy" @click="submitScore">{{ dataset?.scored ? '已揭示评分' : '提交评分' }}</button></div>
        <div v-if="dataset">
          <p class="hint">{{ dataset.name }} · {{ dataset.labeled }}/{{ dataset.total }} 已标注（{{ dataset.ineligible }} 例证据不可用）· 全部可评样本标注后才能提交评分；评分在后台执行，完成后统一揭示 AI 结论与指标。</p>
          <div class="case-list">
            <article v-for="item in dataset.cases" :key="item.id" class="case" :class="{ active: item.id === caseId }">
              <button class="case-head" @click="openCase(item)"><span>{{ item.subject_id }} · v{{ item.version }}</span><span>{{ item.expected ? '已标注' : item.error ? '不可用' : '待标注' }}</span></button>
              <p v-if="item.error" class="hint">{{ item.error }}</p>
              <div v-else-if="item.id === caseId" class="labeling">
                <div v-if="evidence" class="evidence"><section v-for="(group, name) in evidence" :key="name"><h4>{{ evidenceLabel(name) }}</h4><pre>{{ pretty(group) }}</pre></section></div>
                <div class="verdict">
                  <template v-if="!item.expected">
                    <fieldset><legend>请先独立判断：专家预期</legend><label v-for="option in options" :key="option.value"><input v-model="expected" type="radio" :value="option.value" />{{ option.label }}</label></fieldset>
                    <label>业务依据<textarea v-model="note" maxlength="1000" rows="3" placeholder="写明关键证据和判断依据" /></label>
                    <button :disabled="busy || !expected || !note.trim()" @click="saveLabel">提交独立标注</button>
                  </template>
                  <template v-else>
                    <p><strong>专家预期：</strong>{{ labelOf(item.expected) }}</p>
                    <p><strong>依据：</strong>{{ item.note }}</p>
                    <p v-if="result.run_id && scoreRows[item.id]"><strong>AI 原始建议：</strong>{{ labelOf(scoreRows[item.id].prediction) }}</p>
                  </template>
                </div>
              </div>
            </article>
            <p v-if="!dataset.cases.length" class="hint">此批次没有案例。</p>
          </div>
        </div>
        <div v-if="result.run_id" class="results">
          <h3>结果</h3>
          <div class="metrics"><div><strong>{{ metric(result.accuracy) }}</strong><small>结论一致率</small></div><div><strong>{{ metric(result.risk) }}</strong><small>{{ riskLabel }}</small></div><div><strong>{{ result.accuracy.denominator }}</strong><small>已评分案例</small></div></div>
          <button class="secondary" @click="showErrors = !showErrors">{{ showErrors ? '查看全部' : '只看风险与分歧' }}</button>
          <div class="case-list">
            <article v-for="row in visibleRows" :key="row.id" class="case result-row">
              <strong>{{ row.subject_id }} · v{{ row.version }}</strong>
              <span>专家：{{ labelOf(row.expected) }}</span><span>AI：{{ row.prediction ? labelOf(row.prediction) : row.status }}</span>
              <span v-if="row.correct === false" class="error">{{ row.risk ? riskLabel : '结论不一致' }}</span>
              <span v-if="row.note" class="hint">依据：{{ row.note }}</span>
              <button v-if="row.status === 'scored'" class="secondary" @click="openScoredCase(row)">回看证据</button>
            </article>
          </div>
        </div>
        <p v-else-if="datasetId" class="hint">专家先标注后可评分。评分不调用模型，不改变业务审核记录。</p>
        <p v-if="busy" class="hint">处理中…</p>
      </main>
    </div>
    </template>
  </section>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { authFetch } from '@/auth/http.js'
import { useAuthStore } from '@/auth/authStore.js'
import { isAdminUser } from '@/components/management/sessionHistoryAccess.js'

const props = defineProps({ embedded: { type: Boolean, default: false }, active: { type: Boolean, default: true } })
const auth = useAuthStore()
const isAdmin = computed(() => isAdminUser(auth.user))
const emit = defineEmits(['close'])
const api = ((import.meta.env && import.meta.env.VITE_API_BASE_URL) || '/api').replace(/\/$/, '') + '/jiangsu/review-evaluation'
const scene = ref('order'), sources = ref([]), offset = ref(0), selected = ref([]), datasets = ref([])
const datasetId = ref(''), dataset = ref(null), caseId = ref(''), evidence = ref(null), expected = ref(''), note = ref('')
const result = ref({ run_id: null }), showErrors = ref(false), busy = ref(false), error = ref('')
const options = computed(() => scene.value === 'order'
  ? [{ value: 'approve', label: '通过' }, { value: 'reject', label: '不通过' }]
  : [{ value: '有数据影响', label: '有数据影响' }, { value: '无数据影响', label: '无数据影响' }, { value: '待确认', label: '待确认' }])
const riskLabel = computed(() => scene.value === 'order' ? '错误放行' : '影响漏判')
const scoreRows = computed(() => Object.fromEntries((result.value.rows || []).map(row => [row.id, row])))
const visibleRows = computed(() => showErrors.value ? result.value.rows.filter(r => r.status !== 'scored' || !r.correct || r.risk) : result.value.rows)
// 全部可评样本（排除证据不可用）完成盲标后才允许提交评分。
const canScore = computed(() => Boolean(dataset.value) && !dataset.value.scored
  && dataset.value.labeled >= dataset.value.total - dataset.value.ineligible)

async function request(path, body) {
  const response = await authFetch(`${api}${path}`, body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  if (!response.ok) {
    let detail = `请求失败 (${response.status})`
    try { detail = (await response.json()).detail || detail } catch {}
    throw new Error(typeof detail === 'string' ? detail : '请求失败')
  }
  return response.json()
}
async function guarded(fn) {
  busy.value = true; error.value = ''
  try { return await fn() } catch (exc) { error.value = exc.message || '操作失败' } finally { busy.value = false }
}
async function loadSources(reset = true) {
  if (reset) { offset.value = 0; sources.value = []; selected.value = [] }
  const result = await request(`/sources?scene=${scene.value}&offset=${offset.value}&limit=50`)
  sources.value = reset ? result.items : [...sources.value, ...result.items]
}
async function loadDatasets() { datasets.value = (await request(`/datasets?scene=${scene.value}`)).items }
function sourceKey(source) { return `${source.review_id}:${source.version}` }
async function refresh() { await guarded(async () => { datasetId.value = ''; dataset.value = null; result.value = { run_id: null }; await Promise.all([loadSources(), loadDatasets()]) }) }
async function loadMore() { await guarded(async () => { offset.value += 50; await loadSources(false) }) }
async function createDataset() {
  await guarded(async () => { const value = await request('/datasets', { scene: scene.value, name: `${scene.value === 'order' ? '故障工单审核' : '智能事件研判'} ${new Date().toLocaleDateString()}`, items: selected.value.map(({ review_id, version }) => ({ review_id, version })) }); await loadDatasets(); datasetId.value = value.dataset_id; dataset.value = value; result.value = { run_id: null } })
}
async function loadDataset() {
  if (!datasetId.value) { dataset.value = null; result.value = { run_id: null }; return }
  await guarded(async () => { dataset.value = await request(`/datasets/${encodeURIComponent(datasetId.value)}`); result.value = await request(`/datasets/${encodeURIComponent(datasetId.value)}/result`) })
}
async function openCase(item) {
  if (!item || item.error) return
  caseId.value = item.id; expected.value = item.expected || ''; note.value = item.note || ''; evidence.value = null
  await guarded(async () => { evidence.value = (await request(`/datasets/${encodeURIComponent(datasetId.value)}/cases/${encodeURIComponent(item.id)}`)).evidence })
}
async function saveLabel() {
  await guarded(async () => { const value = await request(`/datasets/${encodeURIComponent(datasetId.value)}/labels`, { case_id: caseId.value, expected: expected.value, note: note.value }); datasetId.value = value.dataset_id; dataset.value = value; expected.value = ''; note.value = ''; evidence.value = null; result.value = { run_id: null }; await loadDatasets() })
}
// 评分走后台作业队列：提交 job_id 后轮询，完成即拉取结果并统一揭示 AI 结论。
async function submitScore() {
  await guarded(async () => {
    const submitted = await request(`/datasets/${encodeURIComponent(datasetId.value)}/score`, {})
    for (let attempt = 0; attempt < 60; attempt += 1) {
      await new Promise(resolve => setTimeout(resolve, 2000))
      if (!props.active) return
      const job = await request(`/jobs/${encodeURIComponent(submitted.job_id)}`)
      if (job.status === 'completed') {
        result.value = await request(`/datasets/${encodeURIComponent(datasetId.value)}/result`)
        await loadDatasets()
        return
      }
      if (job.status === 'failed' || job.status === 'cancelled') throw new Error(job.error || '评分作业未完成')
    }
    throw new Error('评分作业仍在后台执行，稍后刷新批次查看结果')
  })
}
function labelOf(value) { return ({ approve: '通过', reject: '不通过', '有数据影响': '有数据影响', '无数据影响': '无数据影响', '待确认': '待确认' })[value] || value || '未评分' }
async function openScoredCase(row) {
  if (!row?.id || !datasetId.value) return
  const item = dataset.value?.cases.find(c => c.id === row.id)
  if (!item) return
  if (caseId.value === row.id && evidence.value) return
  caseId.value = row.id; expected.value = row.expected || ''; note.value = row.note || ''; evidence.value = null
  await guarded(async () => { evidence.value = (await request(`/datasets/${encodeURIComponent(datasetId.value)}/cases/${encodeURIComponent(row.id)}`)).evidence })
}
function metric(value) { return value && value.denominator ? `${value.numerator}/${value.denominator} (${(100 * value.numerator / value.denominator).toFixed(1)}%)` : '暂无可评样本' }
function formatDate(value) { return value ? value.replace('T', ' ').slice(0, 16) : '—' }
function pretty(value) { return JSON.stringify(value, null, 2) }
function evidenceLabel(name) { return ({ work_order: '工单信息', quality_control: '质控记录', monitoring: '监测数据', station_alarm_logs: '站点告警', station_environment_history: '站房环境', door: '门禁', video: '安防图像记录', city_weather: '气象', station_alarm: '事件告警', acquisition_alarm: '数采告警', instrument_status: '仪器状态', environment: '站房环境', compliance: '合规工单', qc_history: '质控记录', comparison: '区域对比', weather: '气象', source_status: '来源状态', time_windows: '时间窗口', evidence_time_window: '取证窗口' })[name] || '证据' }
onMounted(() => { refresh() })
watch(() => props.active, active => { if (active && isAdmin.value && !sources.value.length) refresh() })
</script>

<style scoped>
.eval-panel { padding: 16px; color: var(--text-primary, #20252b); }
.toolbar,.controls,.row { display:flex; align-items:center; justify-content:space-between; gap:12px; }
.toolbar { border-bottom:1px solid var(--border-color,#dfe3e8); padding-bottom:12px; margin-bottom:14px; }
h2 { font-size:18px; margin:0 0 4px; } h3 { margin:8px 0; } p { margin:4px 0 10px; }
.layout { display:grid; grid-template-columns:minmax(260px, 34%) minmax(0, 1fr); gap:14px; align-items:start; }
.card { border:1px solid var(--border-color,#dfe3e8); border-radius:8px; padding:12px; background:var(--bg-card,#fff); }
.samples,.case-list { max-height:68vh; overflow:auto; } .sample { display:flex; gap:8px; padding:9px 4px; border-bottom:1px solid var(--border-color,#e8eaed); }
.sample .source-content { display:grid; gap:3px; min-width:0; } small,.hint { color:var(--text-secondary,#65717d); font-size:12px; }
button,select,textarea { font:inherit; } button { cursor:pointer; padding:6px 10px; } button:disabled { cursor:default; opacity:.55; }
.case { border:1px solid var(--border-color,#e5e8eb); border-radius:6px; padding:9px; margin:8px 0; display:grid; gap:8px; }
.case.active { border-color:var(--primary-color,#337ecc); } .case-head { display:flex; justify-content:space-between; background:none; border:0; text-align:left; }
.labeling { display:grid; grid-template-columns:minmax(0, 1.4fr) minmax(220px, .8fr); gap:12px; }
.evidence { max-height:360px; overflow:auto; border:1px solid var(--border-color,#e5e8eb); padding:8px; }
.evidence h4 { margin:6px 0; } pre { white-space:pre-wrap; overflow-wrap:anywhere; font-size:11px; margin:0 0 8px; }
.verdict { display:grid; gap:10px; align-content:start; } fieldset { display:grid; gap:8px; } .verdict label { display:grid; gap:4px; }
textarea { resize:vertical; width:100%; box-sizing:border-box; } .metrics { display:flex; gap:14px; margin:12px 0; }
.metrics div { display:grid; min-width:130px; padding:10px; background:var(--bg-muted,#f5f7f9); border-radius:6px; }
.metrics strong { font-size:18px; } .results { border-top:1px solid var(--border-color,#dfe3e8); margin-top:16px; padding-top:10px; }
.error { color:#b42318; } .secondary { background:transparent; border:1px solid var(--border-color,#cdd3d9); border-radius:5px; }
@media(max-width:850px) { .layout,.labeling { grid-template-columns:1fr; } .toolbar { align-items:flex-start; flex-direction:column; } .samples,.case-list { max-height:none; } }
</style>
