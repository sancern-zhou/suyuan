const ANALYSIS_FIELDS = [
  ['station_series_analysis', '本站时序分析'], ['regional_comparison_analysis', '区域背景分析'],
  ['data_impact_assessment', '数据影响判断'], ['logic_direction_check', '事件与数据逻辑方向校验']
]
const CONCLUSION_FIELDS = [
  ['event_type', '事件类型'], ['data_impact', '数据影响'], ['suggested_level', '建议等级'],
  ['compliance_explanation_result', '合规解释']
]
const EVIDENCE_FIELDS = [['primary_evidence_tags', '主要证据标签'], ['supporting_evidence_tags', '辅助证据标签']]
const MISSING_ANALYSIS = '本轮未提交该项分析，需补充研判。'
const text = value => String(value ?? '').trim()
const list = value => Array.isArray(value) ? value : []

export function jiangsuJudgmentDetails(result) {
  if (!result) return []
  const fields = [
    ...CONCLUSION_FIELDS, ...EVIDENCE_FIELDS, ['manual_review_suggestion', '人工复核建议'],
    ['continuity_basis', '连续性依据']
  ]
  const items = fields.filter(([key]) => result[key]).map(([key, label]) => ({ key, label, value: String(result[key]) }))
  if (result.data_impact === '有数据影响') {
    for (const [key, label] of ANALYSIS_FIELDS) {
      items.push({ key, label, value: result.data_analysis?.[key] || MISSING_ANALYSIS })
    }
  }
  if (result.disposal_suggestions?.length) items.push({ key: 'actions', label: '处置建议', value: result.disposal_suggestions.map(text => `- ${text}`).join('\n') })
  return items
}

export function jiangsuReviewStatus(review) {
  if (review?.category !== '智能事件') return null
  const fields = (review.sections || []).flatMap(section => section.fields || [])
  if (review.status === 'pending_review') return fields.find(field => field.key === 'suggested_level')?.value === 'P3' ? '待归档' : '待复核'
  return { in_disposal: '待反馈', archived: '已归档', rejected: '待复核' }[review.status] || null
}

export function jiangsuSystemAssessment(event) {
  const impact = text(event?.system_data_impact)
  if (!impact) return null
  const basis = event.data_impact_basis
  const note = text(typeof basis === 'string' ? basis : basis?.note)
  const conflict = text(event.data_impact_conflict_note) || [impact, text(event.ai_data_impact)].filter(Boolean).join(' / ')
  return {
    row: { label: '系统初判', value: [impact, note].filter(Boolean).join('\n') },
    conflict: event.data_impact_conflict ? { label: '初判冲突', value: conflict } : null
  }
}

// 没有关联审核记录时，只用事件上保存的这一轮结构化结果，不与其他版本的审核字段混用。
function structuredReview(result) {
  const fields = [
    ...CONCLUSION_FIELDS, ...EVIDENCE_FIELDS, ...ANALYSIS_FIELDS,
    ['level_basis', '等级依据'], ['history_comparison', '历史对照'], ['continuity_basis', '连续性依据']
  ].map(([key, label]) => ({ key, label, value: result.data_analysis?.[key] ?? result[key] }))
  fields.push({ key: 'same_cause', value: result.continuity_same_cause ?? result.same_cause })
  return {
    summary: result.diagnosis_note, comment: result.manual_review_suggestion,
    actions: result.disposal_suggestions, checks: result.checks, sections: [{ fields }]
  }
}

// 旧记录会把同一条意见又写进 sections。只认对应字段的完整副本，不按子串删除其他证据。
function repeatsAdvice({ key, label, value }, comment, actions) {
  if (key === 'comment' || key === 'manual_review_suggestion' || (!key && /复核建议|审核意见/.test(label))) {
    return value === comment
  }
  if (['actions', 'action', 'disposal_suggestions', 'disposal_suggestion'].includes(key) || (!key && label === '处置建议')) {
    const lines = value.split(/\n|；/).map(line => line.replace(/^\s*(?:[-*]|\d+[.、])\s*/, '').trim()).filter(Boolean)
    return actions.includes(value) || (lines.length > 0 && lines.every(line => actions.includes(line)))
  }
  return false
}

// 先按 key 取走专属字段，再交给时间线挂载。时间线的 rest 只有 label/value，不能拿来反推字段身份。
export function jiangsuOpinionGroups(review, { structured, finalResponse, remaining = sections => sections } = {}) {
  const record = review ?? (structured ? structuredReview(structured) : {})
  const summary = text(record.summary) || text(finalResponse)
  const comment = text(record.comment)
  const actions = [...new Set(list(record.actions).map(text).filter(Boolean))]
  const fields = new Map()
  const sections = list(record.sections).map(section => ({
    title: text(section?.title),
    fields: list(section?.fields).map(field => ({
      key: text(field?.key), label: text(field?.label), value: text(field?.value)
    })).filter(field => field.value && !repeatsAdvice(field, comment, actions))
  }))
  for (const section of sections) {
    for (const field of section.fields) {
      if (field.key && !fields.has(field.key)) fields.set(field.key, field)
    }
  }
  const used = new Set()
  const take = key => {
    const field = fields.get(key)
    if (field) used.add(field)
    return field
  }
  const conclusion = CONCLUSION_FIELDS.flatMap(([key, label]) => {
    const field = take(key)
    return field ? [{ key, label: field.label || label, value: field.value }] : []
  })
  const levelBasis = take('level_basis')?.value || ''
  const analyses = fields.get('data_impact')?.value === '有数据影响' ? ANALYSIS_FIELDS.flatMap(([key, label]) => {
    const field = take(key)
    return field ? [{ key, label: field.label || label, value: field.value }] : []
  }) : []
  const history = take('history_comparison')?.value || ''
  const sameCause = take('same_cause')?.value
  const basis = take('continuity_basis')
  const continuity = []
  if (sameCause) {
    const value = /^true$/i.test(sameCause) ? '同因' : /^false$/i.test(sameCause) ? '不同因' : sameCause
    continuity.push({ label: '连续性', value })
  }
  if (basis) continuity.push({ label: basis.label || '连续性依据', value: basis.value })

  // 时间线忽略无 key 的字段。它们单独按原区块收回，避免同标题分组互相覆盖。
  const extras = new Map()
  const keep = (title, items) => {
    if (!items.length) return
    if (!extras.has(title)) extras.set(title, { title, fields: [] })
    extras.get(title).fields.push(...items)
  }
  const leftover = sections.map(({ title, fields }) => {
    keep(title, fields.filter(field => !field.key))
    return { title, fields: fields.filter(field => field.key && !used.has(field)) }
  })
  for (const group of remaining(leftover)) keep(group.title, group.fields)
  return {
    summary, comment: comment === summary ? '' : comment, conclusion, levelBasis, analyses,
    actions, checks: list(record.checks).filter(check => check && typeof check === 'object'),
    history, continuity, extras: [...extras.values()]
  }
}
