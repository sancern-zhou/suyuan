// 评测标注面板的展示口径：清单类别、判定选项、流程步骤、上线门槛与作业的文案、色调和格式化。
// 只做映射与派生，不发请求、不做业务判定；审核与评分逻辑都在后端。
// 关系、变化与评分状态的文案复用评测中心的共享映射，两处口径一致。
import { CHANGE_LABELS, RELATION_LABELS, SCORE_STATUS_LABELS } from '../../components/management/evaluationCenterShared.js'

export const KINDS = [
  { id: 'range_kept', label: '留存超量程', tone: 'danger' },
  { id: 'range_cleared', label: '清除超量程', tone: 'warning' },
  { id: 'other_cleared', label: '其他清除', tone: 'warning' },
  { id: 'deterministic_final', label: '确定性问题', tone: 'danger' },
  { id: 'zero_yield_sample', label: '零产出抽样', tone: 'info' },
  { id: 'negative_control', label: '判为正常字段', tone: 'success' },
  // 图片识别的四类清单：抽检先判定后揭晓，证据走图片接口。
  { id: 'visual_hit_pending', label: '图片命中待判', tone: 'danger', visual: true },
  { id: 'visual_cleared_sample', label: '图片复核撤销', tone: 'warning', visual: true },
  { id: 'visual_manual_review', label: '图片转人工', tone: 'warning', visual: true },
  { id: 'visual_miss_sample', label: '图片未命中抽样', tone: 'info', visual: true },
]

export const kindMeta = kind => KINDS.find(row => row.id === kind)
  || { id: kind, label: kind || '未分类', tone: 'neutral', visual: false }
export const kindLabel = kind => kindMeta(kind).label
export const isVisualKind = kind => Boolean(kindMeta(kind).visual)

// 队列标题以类别名开头（"命中待判：共 2 条"、"留到最终清单的超量程：…"），类别已由徽标给出，只留冒号后的内容。
// 类别名是纯中文短语：含字母数字的前缀（如规则标识）不当作类别名剥掉。
const TITLE_PREFIX = /^[\u4e00-\u9fff]{2,16}[：:]\s*/
export const itemTitle = item => (item.title || '').replace(TITLE_PREFIX, '') || item.title || '未命名'

export const LABEL_OPTIONS = [
  { value: 'issue', label: '问题', tone: 'danger', key: '1' },
  { value: 'no_issue', label: '非问题', tone: 'success', key: '2' },
  { value: 'unknown', label: '待定', tone: 'neutral', key: '3' },
]
export const labelText = value => (LABEL_OPTIONS.find(row => row.value === value) || {}).label || '未标注'

// 人工判定与自动审核结论的关系：评测要的正是这个结论（报对、误报、漏报）。
// 色调表示自动审核是对还是错，而不是人工选了哪个选项。
const AUDIT_OUTCOME = {
  reported: { issue: ['审核报对了', 'success'], no_issue: ['审核误报', 'danger'] },
  cleared: { issue: ['清除错了，应为问题', 'danger'], no_issue: ['清除正确', 'success'] },
  unreported: { issue: ['审核漏报', 'danger'], no_issue: ['审核未报，正确', 'success'] },
  manual: { issue: ['确有问题，审核未报出', 'danger'], no_issue: ['不是问题', 'success'] },
}
const KIND_OUTCOME = {
  range_kept: 'reported', deterministic_final: 'reported', visual_hit_pending: 'reported',
  range_cleared: 'cleared', other_cleared: 'cleared', visual_cleared_sample: 'cleared',
  zero_yield_sample: 'unreported', negative_control: 'unreported', visual_miss_sample: 'unreported',
  visual_manual_review: 'manual',
}
const PENDING_TEXT = '待定：无法判断，不计入查准与查全'
const AUDIT_CONCLUSION = {
  reported: '报出问题', cleared: '报出后复核清除', unreported: '未报出问题', manual: '转人工复核，未给出结论',
}
// 自动审核对该类清单给出的结论，取自清单的输出去向。
export const auditConclusion = kind => AUDIT_CONCLUSION[KIND_OUTCOME[kind]] || '未记录'

export function auditAgreement(kind, humanLabel) {
  const outcome = (AUDIT_OUTCOME[KIND_OUTCOME[kind]] || {})[humanLabel]
  return outcome ? { text: outcome[0], tone: outcome[1] } : { text: PENDING_TEXT, tone: 'neutral' }
}

// 每个选项对应该类清单的确切含义，写在按钮下方，避免把"规则未报"误读成别的意思。
export function verdictHint(kind, value) {
  if (value === 'unknown') {
    return kind === 'visual_manual_review' ? '照片或表单无法判断' : '证据不足，无法判断'
  }
  return auditAgreement(kind, value).text
}

// 规则类清单要回答的问题，写在依据上方。清单说明讲的是"这一项为什么在清单里"，
// 这里讲的是"你要核对什么"，与 verdictHint 给出的选项含义指向同一个判定。
// 图片类清单的问题随案例下发（证据里的规则问题），类别本身不给，免得盖掉具体规则的问题。
const KIND_QUESTIONS = {
  range_kept: '自动审核判这项实测值超出量程，并报进了最终清单。核对实测值与配置量程：确实越界、应该报吗？',
  range_cleared: '规则判这项实测值超出量程，复核依据表单填写说明把它清除了。核对实测值、量程与填写说明：清除得对吗？',
  other_cleared: '规则把这个工单列为候选问题，复核把它清除了。看规则命中的证据与清除理由：确实不该报吗？',
  deterministic_final: '规则判这是确定性问题，报进了最终清单。看规则命中的证据：这个问题确实存在吗？',
  zero_yield_sample: '这条规则报了候选问题，却没有一条进入最终清单。看规则命中的证据：这个工单确实有问题、被漏掉了吗？',
  negative_control: '自动审核没有报这项实测值：它在配置量程内，判为正常。核对实测值、量程与表单填写说明：确实没有问题吗？',
}
export const kindQuestion = kind => KIND_QUESTIONS[kind] || ''

export const stateTone = state => ({ issue: 'danger', no_issue: 'success' }[state] || 'neutral')
export const stateLabel = state => ({ issue: '问题', no_issue: '非问题' }[state] || '未判定')

// ---- 图片识别评测流程 ----

export const PIPELINE = [
  { id: 'sample', label: '分层抽样', tab: 'scoring' },
  { id: 'seal', label: '封存照片', tab: 'scoring' },
  { id: 'prelabel', label: '盲评预标', tab: 'scoring' },
  { id: 'replay', label: '基线回放', tab: 'scoring' },
  { id: 'spotcheck', label: '人工抽检', tab: 'labeling' },
  { id: 'gates', label: '门槛结论', tab: 'scoring' },
]

// 步骤状态只由已发生的事实推得（数据集版本、作业记录、标注进度与门槛结果），不预估进度。
// 已完成的步骤写结果（封存张数、预标条数、回放编号），没有结果可写时写完成时间，不写"未开始"。
export function pipelineSteps({ dataset = null, runs = [], progress = null, gates = null, result = null }) {
  const live = predicate => runs.find(run => ['queued', 'running'].includes(run.status) && predicate(run))
  const finished = predicate => runs.filter(run => run.status === 'completed' && predicate(run)).pop()
  const jobFact = predicate => {
    const job = live(predicate) || finished(predicate)
    if (!job) return '未开始'
    return job.status === 'completed' ? `已完成 ${clockText(job.updated_at)}` : `进行中 ${Math.round(job.progress || 0)}%`
  }
  const replay = finished(run => run.mode === 'visual_run' && !run.rescored_from)
  const rescoreLive = live(run => run.mode === 'visual_run' && run.rescored_from)
  const rescored = Boolean(finished(run => run.mode === 'visual_run' && run.rescored_from))
  const states = [
    Boolean(dataset?.sampled),
    Boolean(finished(run => run.mode === 'visual_seal')) || Boolean(replay),
    Boolean(finished(run => run.mode === 'visual_prelabel')),
    Boolean(replay),
    Boolean(progress && progress.cases > 0 && progress.pending === 0),
    rescored,
  ]
  // 封存可以单独跑，也可以随回放一起完成：没有单独的封存作业时写"已随回放封存"，不写"未开始"。
  const sealFact = live(run => run.mode === 'visual_seal') ? jobFact(run => run.mode === 'visual_seal')
    : (result?.sealed_image_count != null ? `封存 ${num(result.sealed_image_count)} 张`
      : (finished(run => run.mode === 'visual_seal') ? `已完成 ${clockText(finished(run => run.mode === 'visual_seal').updated_at)}`
        : (replay ? '已随回放封存' : '未开始')))
  const facts = [
    dataset?.sampled ? `${num(dataset.visual_case_count)} 条图片案例` : '未抽样',
    sealFact,
    result?.prelabel?.case_count ? `预标 ${num(result.prelabel.case_count)} 条` : jobFact(run => run.mode === 'visual_prelabel'),
    replay ? `回放 ${shortId(replay.run_id, 6)}` : jobFact(run => run.mode === 'visual_run' && !run.rescored_from),
    progress ? `已判 ${progress.labeled} / ${progress.cases} 条` : '等待回放',
    gates ? gates.fact : (rescoreLive ? `重评进行中 ${Math.round(rescoreLive.progress || 0)}%`
      : (rescored ? '已重评，查看结果' : '抽检后按人工标签重评')),
  ]
  const current = states.indexOf(false)
  return PIPELINE.map((step, index) => ({
    ...step, fact: facts[index], state: states[index] ? 'done' : (index === current ? 'active' : 'todo'),
  }))
}

// ---- 上线门槛 ----

export function gateSummary(result) {
  const gates = result?.gates
  if (!gates?.by_rule) return null
  const rules = Object.values(gates.by_rule)
  const passed = rules.filter(row => row.passed).length
  // 人工抽检不足的规则补足抽检前不可能达标：单独计数，避免被读成"规则不达标"。
  const pendingChecks = rules.filter(row => !row.passed && row.checks && row.checks.human_checks === false).length
  const failed = rules.length - passed - pendingChecks
  return {
    total: rules.length, passed, notPassed: rules.length - passed, pendingChecks, failed,
    fact: (!rules.length ? '没有规则门槛' : (passed === rules.length ? `${rules.length} 条规则全部达标`
      : (passed ? `${passed} / ${rules.length} 条规则达标` : (failed ? `0 / ${rules.length} 条规则达标` : `${rules.length} 条规则待补抽检`)))),
    callSuccess: gates.call_success_rate ?? null,
    agreement: gates.prelabel_agreement ?? null,
    thresholds: gates.gates || {},
  }
}

const stateOf = flag => (flag === true ? 'pass' : (flag === false ? 'fail' : 'na'))

// 一条规则的五项门槛：当前值、门槛值与是否通过；样本不足（null）记为"不适用"，不等于达标。
export function gateChecks(row, thresholds = {}) {
  const pctValue = value => (value === null || value === undefined ? null : `${(value * 100).toFixed(1)}%`)
  const min = (key, unit) => `≥ ${thresholds[key] ?? '—'}${unit}`
  return [
    {
      key: 'human_checks', label: '人工抽检', state: stateOf(row.checks?.human_checks),
      value: `${row.human_labeled ?? 0} / ${row.human_checks_required ?? thresholds.min_human_checks ?? '—'} 条`,
      target: min('min_human_checks', ' 条'),
    },
    {
      key: 'prelabel_agreement', label: '预标一致率', state: stateOf(row.checks?.prelabel_agreement),
      value: row.prelabel_agreement == null ? '样本不足' : pctValue(row.prelabel_agreement),
      detail: `已比对 ${row.prelabel_compared ?? 0} 条`, target: `≥ ${pctValue(thresholds.prelabel_agreement) ?? '—'}`,
    },
    {
      key: 'precision', label: '复核后查准', state: stateOf(row.checks?.precision),
      value: row.precision == null ? '尚无已判命中' : pctValue(row.precision),
      target: `≥ ${pctValue(thresholds.precision) ?? '—'}`,
    },
    {
      key: 'uncertain_rate', label: '不确定率', state: stateOf(row.checks?.uncertain_rate),
      value: pctValue(row.uncertain_rate) ?? '—', target: `≤ ${pctValue(thresholds.uncertain_rate) ?? '—'}`,
    },
    {
      key: 'call_success_rate', label: '调用成功率', state: stateOf(row.checks?.call_success_rate),
      value: pctValue(row.call_success_rate) ?? '—', target: `≥ ${pctValue(thresholds.call_success_rate) ?? '—'}`,
    },
  ]
}

// ---- 输出去向 ----

// 漏斗每一行的去向与堆叠条的顺序（与后端 _REASON_KIND 的口径一致）。
export const OUTCOMES = [
  { key: 'confirmed_by_review', label: '复核确认', tone: 'danger' },
  { key: 'pending_review', label: '复核未定', tone: 'danger' },
  { key: 'manual_review', label: '转人工', tone: 'warning' },
  { key: 'evidence_below_gate', label: '证据不足', tone: 'warning' },
  { key: 'cleared_by_review', label: '复核撤销', tone: 'info' },
  { key: 'no_hit', label: '未命中', tone: 'neutral' },
  { key: 'recognition_failed', label: '识别失败', tone: 'dark' },
  { key: 'image_unavailable', label: '图片不可用', tone: 'dark' },
  { key: 'task_error', label: '任务出错', tone: 'dark' },
  { key: 'not_applicable', label: '不适用', tone: 'muted' },
  { key: 'rule_disabled', label: '规则未启用', tone: 'muted' },
]

export const outcomeSegments = row => OUTCOMES
  .map(segment => ({ ...segment, count: row[segment.key] || 0 }))
  .filter(segment => segment.count > 0)
  .map(segment => ({ ...segment, width: `${(segment.count / Math.max(1, row.cases || 0)) * 100}%` }))

// ---- 作业 ----

// 评分与比较的输出阶段是后端的 output_stage 标识：已知的写成中文，未知的保留原标识。
export const STAGE_LABELS = {
  rf_weekly_range: '周检量程规则', rule_deterministic: '确定性规则', final_issue_list: '历史清单',
  attachment_visual: '图片识别', attachment_semantic_review: '附件语义复核', manual_visual_review: '人工看图复核',
}
export const stageLabel = value => STAGE_LABELS[value] || value || '—'

export function jobLabel(run) {
  if (run.mode === 'visual_seal') return '封存照片'
  if (run.mode === 'visual_prelabel') return '盲评预标'
  if (run.mode === 'visual_run') return run.rescored_from ? '按人工标签重评' : '图片识别回放'
  return run.stage === 'final_issue_list' ? '历史清单评分' : '评测作业'
}

export const JOB_STATUS = {
  queued: { label: '排队中', tone: 'neutral' },
  running: { label: '执行中', tone: 'info' },
  completed: { label: '已完成', tone: 'success' },
  failed: { label: '失败', tone: 'danger' },
  cancelled: { label: '已取消', tone: 'neutral' },
}
export const jobStatus = status => JOB_STATUS[status] || { label: status || '未知', tone: 'neutral' }

// ---- 归因、诊断与比较的文案 ----

export const CAUSES = [
  { value: 'none', label: '无偏差（判定正确）' },
  { value: 'rule_scope', label: '规则口径问题' },
  { value: 'rule_implementation', label: '规则实现问题' },
  { value: 'semantic_decision', label: '语义复核误判' },
  { value: 'data_missing', label: '数据缺失' },
  { value: 'data_drift', label: '数据漂移' },
  { value: 'output_delivery', label: '交付遗漏' },
  { value: 'new_rule', label: '缺规则' },
  { value: 'evidence_missing', label: '证据不足' },
  { value: 'undetermined', label: '暂无法归因' },
]
export const causeLabel = value => (CAUSES.find(row => row.value === value) || {}).label || value

export const REASON_LABELS = {
  brand_range_not_configured: '品牌量程未配置',
  model_range_not_configured: '型号量程未配置',
  brand_model_conflict: '品牌与型号冲突',
}
export const reasonLabel = reason => REASON_LABELS[reason] || reason || '—'

// 共享差异报告的关系与变化文案沿用评测中心的共享映射。
export const SHARED_CHANGE_LABELS = CHANGE_LABELS
export const SHARED_CHANGE_TONES = {
  fixed: 'success', regressed: 'danger', same_correct: 'success', same_error: 'danger',
}
export const SHARED_RELATION_LABELS = RELATION_LABELS
export const changeLabel = value => SHARED_CHANGE_LABELS[value] || ''
export const sharedChangeTone = value => SHARED_CHANGE_TONES[value] || 'neutral'
export const relationLabel = value => SHARED_RELATION_LABELS[value] || value || '—'

// 比较阻断项与实验备注是后端的枚举标识：已知的写成中文，未知的保留原标识，不丢信息。
export const REASON_CODES = {
  no_paired_labels: '没有成对评分', human_review_required: '尚无人工复核标签',
  coverage_decreased: '覆盖下降', new_false_negatives: '新增漏报',
  baseline_execution_failed: '基线执行失败', candidate_execution_failed: '候选执行失败',
  candidate_code_worktree: '候选来自独立代码工作树', shared_report_planned_change_unverified: '计划变更未能核实',
  shared_report_module_not_merged: '共享差异报告模块未合入',
}
const reasonCodeText = value => {
  const text = String(value)
  const known = REASON_CODES[text]
  if (known) return known
  const prefix = 'shared_report_projection_failed:'
  return text.startsWith(prefix) ? `差异报告投影失败：${text.slice(prefix.length)}` : text
}
export const reasonCodesText = values => (values || []).map(reasonCodeText).join('、')

// 预期与实际输出的结论枚举写成中文；评分状态不是"已评分"时一并标出，其余字段原样保留。
export const decisionText = value => ({ issue: '问题', no_issue: '非问题', unknown: '待定' }[value] || value || '—')
export function outputText(value) {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'string') return decisionText(value)
  const parts = []
  for (const key of ['label', 'prediction']) {
    if (value[key] !== undefined && value[key] !== null) parts.push(decisionText(value[key]))
  }
  if (value.status && value.status !== 'scored') parts.push(SCORE_STATUS_LABELS[value.status] || value.status)
  for (const key of ['summary', 'reason']) {
    if (value[key]) parts.push(String(value[key]))
  }
  return parts.join(' · ') || JSON.stringify(value)
}

// ---- 表单填写值 ----

export const valueText = value => {
  if (Array.isArray(value)) return value.map(valueText).join('、')
  if (value && typeof value === 'object') return JSON.stringify(value)
  return value === null || value === undefined || value === '' ? '（空）' : String(value)
}

// 表前缀相同的字段归为一组，键名去掉前缀；原始表单常有几十个字段，由页面折叠。
// labels 是接口按字典给出的 {原始键: 中文名}（源系统列名 → 平台上的中文名）；没有登记的键保持原名。
// focus 是规则要比对的字段键，按规则的比对顺序给出：这些行打上标记并排在最前，由页面单列成组、始终显示。
// 顺序以 focus 为准——证据缓存按规范化 JSON 存放，表单值的键会被重排成字母序。
export function formValueRows(formValues, labels = {}, focus = []) {
  const entries = Object.entries(formValues || {})
  const rank = new Map((focus || []).map((key, index) => [key, index]))
  const compared = ([key]) => rank.has(key)
  const ordered = [
    ...entries.filter(compared).sort((left, right) => rank.get(left[0]) - rank.get(right[0])),
    ...entries.filter(entry => !compared(entry)),
  ]
  return ordered.map(([key, value]) => {
    const dot = key.indexOf('.')
    return {
      key,
      table: dot > 0 ? key.slice(0, dot) : '',
      name: dot > 0 ? key.slice(dot + 1) : key,
      value: valueText(value),
      label: labels[key] || '',
      focus: rank.has(key),
    }
  })
}

// ---- 格式化 ----

export const percent = value => (value === null || value === undefined ? '—' : `${(value * 100).toFixed(1)}%`)
export const num = value => (value === null || value === undefined ? '—' : Number(value).toLocaleString('zh-CN'))
// 差值带符号与色调：正为改善，负为退化；没有可比数字时保持中性占位。
export const delta = value => {
  if (value === null || value === undefined) return { value: '—', tone: 'neutral' }
  const points = value * 100
  return {
    value: `${points >= 0 ? '+' : ''}${points.toFixed(2)}pp`,
    tone: points > 0 ? 'success' : (points < 0 ? 'danger' : 'neutral'),
  }
}
export const shortId = (value, size = 10) => (value ? `${String(value).slice(0, size)}…` : '—')
const EVIDENCE_LABELS = { order_code: '工单', field: '字段', table: '表单', rule_id: '规则', attachment: '附件' }
// 证据定位信息（工单、字段等）写成"名称 值"；不认识的键保留原键名，长文本截断。
export function evidenceText(value) {
  const text = item => (typeof item === 'string' ? item : JSON.stringify(item))
  if (typeof value === 'string') return value
  if (!value || typeof value !== 'object') return '—'
  const parts = Object.entries(value).filter(([, item]) => item !== null && item !== undefined && item !== '')
    .map(([key, item]) => `${EVIDENCE_LABELS[key] || key} ${text(item)}`)
  return parts.length ? parts.join(' · ').slice(0, 200) : '—'
}

export function clockText(seconds) {
  if (seconds === null || seconds === undefined) return '—'
  const date = new Date(seconds < 1e12 ? seconds * 1000 : seconds)
  const pad = part => String(part).padStart(2, '0')
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

export function durationText(from, to) {
  if (from === null || from === undefined || to === null || to === undefined) return '—'
  const seconds = Math.max(0, Math.round((to < 1e12 ? to : to / 1000) - (from < 1e12 ? from : from / 1000)))
  if (!seconds) return '—'
  return seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
}

export const latencyText = ms => {
  if (ms === null || ms === undefined) return '—'
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} 秒` : `${Math.round(ms)} 毫秒`
}

export const datasetLabel = dataset => `${dataset.name || '未命名'}（${num(dataset.case_count)} 案例 · ${(dataset.created_at || '').slice(0, 10)}）`
