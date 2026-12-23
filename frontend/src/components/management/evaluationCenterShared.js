export const STAGE_LABELS = {
  context_diagnostics: '诊断复评',
  query_feedback: '问数反馈',
  query_answer: '问数回答',
}

export const SOURCE_TYPE_LABELS = {
  frozen_diagnostic: '冻结诊断',
  query_feedback_offline: '离线回放',
  query_answer_synthetic: '合成回答',
  query_answer_recorded: '录制回答',
  query_answer_mixed: '混合来源',
  offline_replay: '离线回放',
  synthetic: '合成回答',
  recorded: '录制回答',
  mixed: '混合来源',
  unknown: '来源未知',
}

export const JOB_STATUS_LABELS = {
  queued: '排队中',
  running: '运行中',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
}

export const RELATION_LABELS = {
  paired: '双方已评分',
  lost_scoring: '失去评分',
  gained_scoring: '新增评分',
  unscored_both: '双方未评分',
}

export const SCORE_STATUS_LABELS = {
  scored: '可评分', unknown: '无法判定', unsupported: '不支持评分', failed: '评分失败',
}

export const CHANGE_LABELS = {
  fixed: '修复',
  regressed: '退化',
  same_correct: '持续正确',
  same_error: '持续错误',
}

export const localTime = value => (value ? new Date(typeof value === 'number' && value < 1e12 ? value * 1000 : value)
  .toLocaleString('zh-CN', { hour12: false }) : '—')

export const shortId = (value, size = 10) => {
  if (!value) return '—'
  const text = String(value)
  return text.length > size ? `${text.slice(0, size)}…` : text
}

export const metricPct = value => (
  value === null || value === undefined || Number.isNaN(Number(value))
    ? '—'
    : `${(Number(value) * 100).toFixed(1)}%`
)

export const metricValue = value => {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  return Number(value).toLocaleString('zh-CN', { maximumFractionDigits: 4 })
}

export const stageLabel = value => STAGE_LABELS[value] || value || '—'
export const sourceLabel = value => SOURCE_TYPE_LABELS[value] || value || '未知'
export const jobStatusLabel = value => JOB_STATUS_LABELS[value] || value || '—'
export const scoreStatusLabel = value => SCORE_STATUS_LABELS[value] || value || '—'
export const relationLabel = value => RELATION_LABELS[value] || value || '—'
export const changeLabel = value => CHANGE_LABELS[value] || ''

export function errorText(error, fallback = '请求失败') {
  if (error?.status === 403) return '无权限访问该功能，请使用管理员账号'
  if (error?.status === 404) return error.message || '数据不存在或无权访问'
  if (error?.status === 409) return error.message || '版本或证据冲突，请刷新后重试'
  return error?.message || String(error || fallback)
}

export function fieldErrorsText(error) {
  const errors = Array.isArray(error?.fieldErrors) ? error.fieldErrors : []
  if (!errors.length) return ''
  return errors.slice(0, 8).map(item => `${item.field}：${item.message}`).join('；')
}

export function safeSummary(value, limit = 260) {
  if (value === null || value === undefined) return '—'
  let text
  if (typeof value === 'string') text = value
  else if (typeof value === 'object') {
    const parts = []
    for (const key of ['status', 'prediction', 'summary', 'data_complete', 'open_answer']) {
      if (value[key] !== undefined && value[key] !== null) {
        parts.push(`${key}=${typeof value[key] === 'object' ? JSON.stringify(value[key]) : value[key]}`)
      }
    }
    if (!parts.length) text = JSON.stringify(value)
    else text = parts.join('、')
  } else {
    text = String(value)
  }
  return text.length > limit ? `${text.slice(0, limit)}…` : text
}

export function evidenceText(value) {
  if (value === null || value === undefined) return '—'
  let text
  if (typeof value === 'string') text = value
  else {
    try { text = JSON.stringify(value) } catch { text = String(value) }
  }
  return text.length > 360 ? `${text.slice(0, 360)}…` : text
}

function present(object, key) {
  return object && Object.prototype.hasOwnProperty.call(object, key) && object[key] !== undefined
}

function scalarText(value) {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'object') {
    try { return JSON.stringify(value) } catch { return String(value) }
  }
  return String(value)
}

function listText(value) {
  if (!Array.isArray(value)) return scalarText(value)
  return value.length ? value.map(item => scalarText(item)).join('、') : '[]'
}

function figuresText(figures) {
  if (!figures || typeof figures !== 'object') return scalarText(figures)
  const entries = Object.entries(figures)
  return entries.length
    ? entries.map(([key, value]) => `${key}=${scalarText(value)}`).join('、')
    : '—'
}

function coverageText(coverage) {
  if (!coverage || typeof coverage !== 'object') return scalarText(coverage)
  const parts = []
  for (const key of ['available_cities', 'missing_cities', 'zero_data_cities']) {
    if (present(coverage, key)) parts.push(`${key}=${listText(coverage[key])}`)
  }
  return parts.join('、') || scalarText(coverage)
}

// 问数独立预期：只投影判据白名单字段，不直接回显整包原始输入。
export function formatQueryExpected(value) {
  if (value === null || value === undefined) return '—'
  if (typeof value !== 'object') return safeSummary(value, 260)
  const parts = []
  for (const key of ['status', 'kind', 'success', 'record_count']) {
    if (present(value, key)) parts.push(`${key}=${scalarText(value[key])}`)
  }
  if (present(value, 'missing_cities')) parts.push(`missing_cities=${listText(value.missing_cities)}`)
  if (present(value, 'key_figures')) parts.push(`key_figures=${figuresText(value.key_figures)}`)
  if (present(value, 'statistic') && value.statistic && typeof value.statistic === 'object') {
    const stat = value.statistic
    parts.push(`statistic=${scalarText(stat.field)} ${scalarText(stat.op)} ${scalarText(stat.threshold)}`)
  }
  if (present(value, 'zero_field') || present(value, 'zero_value')) {
    parts.push(`${value.zero_field || 'zero_value'}=${scalarText(value.zero_value)}`)
  }
  return parts.join(' · ') || safeSummary(value, 260)
}

// 问数实际结果：按阶段白名单展示判据/模型可见反馈摘要/回答范围与关键数值。
export function formatQueryOutput(value, stage) {
  if (value === null || value === undefined) return '—'
  if (typeof value !== 'object') return safeSummary(value, 260)
  if (value.shape === 'open_text' || (value.shape === undefined && 'open_answer' in value)) {
    const answer = value.open_answer === undefined ? '' : String(value.open_answer)
    return `shape=open_text · 待人工复核${answer ? ` · 回答=${answer.slice(0, 260)}${answer.length > 260 ? '…' : ''}` : ''}`
  }
  if (stage === 'query_answer' || value.shape === 'structured') {
    const parts = []
    if (present(value, 'shape')) parts.push(`shape=${scalarText(value.shape)}`)
    if (present(value, 'status')) parts.push(`status=${scalarText(value.status)}`)
    if (value.scope && typeof value.scope === 'object') {
      for (const key of ['date', 'unit', 'missing_cities']) {
        if (present(value.scope, key)) {
          parts.push(`scope.${key}=${key === 'missing_cities' ? listText(value.scope[key]) : scalarText(value.scope[key])}`)
        }
      }
    }
    if (present(value, 'key_figures')) parts.push(`key_figures=${figuresText(value.key_figures)}`)
    return parts.join(' · ') || safeSummary(value, 260)
  }
  const parts = []
  for (const key of ['status', 'success', 'record_count', 'data_rows', 'data_complete']) {
    if (present(value, key)) parts.push(`${key}=${scalarText(value[key])}`)
  }
  if (present(value, 'coverage')) parts.push(`coverage={${coverageText(value.coverage)}}`)
  for (const key of ['missing_note', 'error', 'summary']) {
    if (present(value, key) && value[key] !== null && value[key] !== '') {
      const text = String(value[key])
      parts.push(`${key}=${text.slice(0, 140)}${text.length > 140 ? '…' : ''}`)
    }
  }
  if (present(value, 'model_message_head')) {
    const chars = present(value, 'model_message_chars') ? `(${value.model_message_chars}字符)` : ''
    parts.push(`model_message=${String(value.model_message_head)}${chars}`)
  }
  return parts.join(' · ') || safeSummary(value, 260)
}
