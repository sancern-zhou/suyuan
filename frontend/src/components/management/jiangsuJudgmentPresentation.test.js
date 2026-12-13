import assert from 'node:assert/strict'
import test from 'node:test'
import { jiangsuJudgmentDetails, jiangsuOpinionGroups, jiangsuReviewStatus, jiangsuSystemAssessment } from './jiangsuJudgmentPresentation.js'
import { smartEventNarrative } from './jiangsuSmartEventTimeline.js'

test('impact analysis keeps all four dimensions including historical missing data', () => {
  const rows = jiangsuJudgmentDetails({ data_impact: '有数据影响', data_analysis: { station_series_analysis: '实测连续断数' } })
  assert.equal(rows.find(row => row.key === 'station_series_analysis').value, '实测连续断数')
  assert.match(rows.find(row => row.key === 'regional_comparison_analysis').value, /未提交/)
  assert.equal(rows.length, 5)
  assert.deepEqual(jiangsuJudgmentDetails(null), [])
  assert.equal(jiangsuJudgmentDetails({ data_impact: '无数据影响' }).length, 1)
})

test('P3 waits for archive without changing the persisted human-review state', () => {
  const review = { category: '智能事件', status: 'pending_review', sections: [{ fields: [{ key: 'suggested_level', value: 'P3' }] }] }
  assert.equal(jiangsuReviewStatus(review), '待归档')
  assert.equal(review.status, 'pending_review')
  assert.equal(jiangsuReviewStatus({ ...review, sections: [] }), '待复核')
  assert.equal(jiangsuReviewStatus({ ...review, category: '其他' }), null)
})

// 时间线上有研判节点时，事件脉络挂到节点上；其余带 key 的字段进 rest，与弹窗取数同一条路
const judgmentNode = { id: 'judgment:1', kind: 'judgment', title: 'AI 研判', at: new Date('2026-12-11T10:00:00+08:00').getTime(), core: true }
const timeline = { remaining: sections => smartEventNarrative(sections, [judgmentNode]).rest }
const flat = groups => groups.flatMap(group => group.fields.map(field => `${group.title}:${field.label}=${field.value}`))

const newShapeReview = () => ({
  summary: '疑似仪器故障，有数据影响：SO2 断数 3 小时。',
  comment: '建议确认为疑似仪器故障，按 P1 处置并现场核查采样泵。\n采样泵故障导致 SO2 断数。',
  actions: ['现场核查采样泵与流量计', '恢复后补做零点校准'],
  checks: [
    { name: '仪器状态', status: 'uncertain', basis: '采样流量 0.02 L/min，远低于下限。', missing_evidence: ['5 分钟流量序列'] },
    { name: '区域对比', status: 'pass', basis: '邻站同期平稳，无区域抬升。', missing_evidence: [] }
  ],
  sections: [
    { title: '事件结论', fields: [
      { key: 'event_type', label: '事件类型', value: '疑似仪器故障' },
      { key: 'data_impact', label: '数据影响', value: '有数据影响' },
      { key: 'suggested_level', label: '建议等级', value: 'P1' },
      { key: 'compliance_explanation_result', label: '合规解释', value: '无合规记录' },
      { key: 'level_basis', label: '等级依据', value: '有数据影响，且合规记录不能完全解释' }] },
    { title: '事件脉络', fields: [
      { key: 'event_onset@2026-12-11T01:00:00', label: '异常开始', value: 'SO2 自 01 时起缺测。' },
      { key: 'event_cause', label: '成因判断', value: '采样泵故障。' }] },
    { title: '数据分析', fields: [
      { key: 'station_series_analysis', label: '本站时序', value: 'SO2 01—03 时断数。' },
      { key: 'regional_comparison_analysis', label: '区域背景', value: '邻站平稳。' },
      { key: 'data_impact_assessment', label: '数据影响判断', value: '影响 SO2 01—03 时。' },
      { key: 'logic_direction_check', label: '事件与数据逻辑方向校验', value: '流量塌陷与断数同向。' }] },
    { title: '连续性判断', fields: [
      { key: 'same_cause', label: '与上一轮同因', value: 'true' },
      { key: 'continuity_basis', label: '连续性依据', value: '同一采样泵故障延续。' }] }
  ]
})

test('新版研判在完整意见里各有专属区块，每个事实只出现一次', () => {
  const review = newShapeReview()
  const opinion = jiangsuOpinionGroups(review, timeline)
  assert.equal(opinion.summary, review.summary)
  assert.equal(opinion.comment, review.comment)
  assert.deepEqual(opinion.conclusion.map(field => field.value), ['疑似仪器故障', '有数据影响', 'P1', '无合规记录'])
  assert.equal(opinion.levelBasis, '有数据影响，且合规记录不能完全解释')
  assert.deepEqual(opinion.analyses.map(item => item.key),
    ['station_series_analysis', 'regional_comparison_analysis', 'data_impact_assessment', 'logic_direction_check'])
  assert.deepEqual(opinion.actions, review.actions)
  assert.equal(opinion.checks.length, 2)
  assert.equal(opinion.history, '')
  assert.deepEqual(opinion.continuity, [
    { label: '连续性', value: '同因' }, { label: '连续性依据', value: '同一采样泵故障延续。' }])
  // 专属区块渲染过的事实不再进「其他说明」
  assert.deepEqual(opinion.extras, [])
})

test('存量研判的去重：专属区块已展示的字段不重复，其余带 key 与无 key 的字段收进「其他说明」', () => {
  const review = {
    summary: '存量结论', comment: '',
    sections: [
      { title: '研判结论', fields: [
        { key: 'event_type', label: '事件类型', value: '疑似仪器故障' },
        { key: 'suggested_level', label: '建议等级', value: 'P2' },
        { key: 'data_impact', label: '数据影响', value: '无数据影响' },
        { label: '综合判断', value: '整体判断为仪器参数漂移。' }] },
      { title: '数据分析', fields: [
        { key: 'station_series_analysis', label: '本站时序', value: '六项小时值完整。' }] },
      { title: '证据标签', fields: [
        { key: 'primary_evidence_tags', label: '主要证据', value: '采样压力超下限' },
        { key: 'supporting_evidence_tags', label: '辅助证据', value: '仪器状态' }] },
      { title: '连续性判断', fields: [
        { key: 'same_cause', label: '同因判断', value: 'false' },
        { key: 'continuity_basis', label: '依据', value: '新增线索为另一通道。' }] }
    ]
  }
  const opinion = jiangsuOpinionGroups(review, timeline)
  assert.equal(opinion.levelBasis, '')
  // 无数据影响时四段分析不设专属区块，原样留在「其他说明」，不丢内容
  assert.deepEqual(opinion.analyses, [])
  assert.deepEqual(opinion.continuity, [
    { label: '连续性', value: '不同因' }, { label: '依据', value: '新增线索为另一通道。' }])
  const shown = flat(opinion.extras)
  // 结论要素、连续性两字段各出现一次（在专属区块里），其他说明里不再重复
  assert.doesNotMatch(shown.join('\n'), /事件类型|建议等级|同因判断|依据=/)
  assert.ok(shown.includes('数据分析:本站时序=六项小时值完整。'))
  assert.ok(shown.includes('证据标签:主要证据=采样压力超下限'))
  // 无 key 的存量字段按原区块标题补进来
  assert.ok(shown.includes('研判结论:综合判断=整体判断为仪器参数漂移。'))
  assert.equal(new Set(shown).size, shown.length)
})

test('有数据影响但缺某段分析时只显示已提交的分析', () => {
  const review = { summary: 's', sections: [
    { title: '事件结论', fields: [{ key: 'data_impact', label: '数据影响', value: '有数据影响' }] },
    { title: '数据分析', fields: [{ key: 'station_series_analysis', label: '本站时序', value: '完整。' }] }
  ] }
  const opinion = jiangsuOpinionGroups(review, timeline)
  assert.deepEqual(opinion.analyses.map(item => item.key), ['station_series_analysis'])
})

test('系统初判行与初判冲突提示', () => {
  assert.equal(jiangsuSystemAssessment({}), null)
  const plain = jiangsuSystemAssessment({ system_data_impact: '无数据影响', data_impact_basis: { note: '监测查询成功，未命中数据异常。' } })
  assert.equal(plain.row.value, '无数据影响\n监测查询成功，未命中数据异常。')
  assert.equal(plain.conflict, null)
  const conflict = jiangsuSystemAssessment({
    system_data_impact: '无数据影响', ai_data_impact: '有数据影响', data_impact_conflict: true,
    data_impact_conflict_note: '系统初判为无数据影响，AI 判断为有数据影响，请人工复核差异及依据。'
  })
  assert.equal(conflict.conflict.label, '初判冲突')
  assert.match(conflict.conflict.value, /请人工复核差异及依据/)
  // 后端没给冲突说明时也能看出两边的结论
  const bare = jiangsuSystemAssessment({ system_data_impact: '无数据影响', ai_data_impact: '有数据影响', data_impact_conflict: true })
  assert.equal(bare.conflict.value, '无数据影响 / 有数据影响')
})

test('任意区块标题的字段按 key 分组，保留同标签同值的其他字段和无 key 字段', () => {
  const review = { sections: [
    { title: '自由区块', fields: [
      { key: 'level_basis', label: '等级依据', value: '数据异常' },
      { key: 'different_fact', label: '等级依据', value: '数据异常' },
      { label: '补充', value: '无 key 证据' },
      { key: 'same_cause', label: '同因', value: '无法判断原因' }
    ] },
    { title: '自由区块', fields: [{ label: '补充', value: '另一条无 key 证据' }] }
  ] }
  const opinion = jiangsuOpinionGroups(review, timeline)
  assert.equal(opinion.levelBasis, '数据异常')
  assert.deepEqual(opinion.continuity, [{ label: '连续性', value: '无法判断原因' }])
  assert.deepEqual(flat(opinion.extras).sort(), [
    '自由区块:等级依据=数据异常', '自由区块:补充=无 key 证据', '自由区块:补充=另一条无 key 证据'
  ].sort())
})

test('历史意见与处置建议的完整副本去重，其他字段相同内容仍保留', () => {
  const review = { summary: '结论', comment: '复核建议', actions: ['检查流量', '复测'], sections: [
    { title: '旧记录', fields: [
      { key: 'manual_review_suggestion', label: '建议', value: '复核建议' },
      { key: 'disposal_suggestions', label: '处置建议', value: '- 检查流量\n- 复测' },
      { label: '人工复核建议', value: '复核建议' },
      { label: '处置建议', value: '检查流量' },
      { key: 'other', label: '证据', value: '复核建议' }
    ] }
  ] }
  const opinion = jiangsuOpinionGroups(review, timeline)
  assert.equal(opinion.comment, '复核建议')
  assert.deepEqual(opinion.actions, ['检查流量', '复测'])
  assert.deepEqual(flat(opinion.extras), ['旧记录:证据=复核建议'])
  assert.equal(jiangsuOpinionGroups({ summary: '同文', comment: '同文' }).comment, '')
})

test('无审核记录时读取结构化结论和分析，不与已有审核版本混合', () => {
  const structured = {
    diagnosis_note: '结构结论', event_type: '仪器故障', data_impact: '有数据影响',
    manual_review_suggestion: '现场确认', disposal_suggestions: ['检查泵'], continuity_same_cause: false,
    data_analysis: { station_series_analysis: '小时数据缺失' }, primary_evidence_tags: '告警'
  }
  const opinion = jiangsuOpinionGroups(null, { ...timeline, structured, finalResponse: '原始回复' })
  assert.equal(opinion.summary, '结构结论')
  assert.equal(opinion.comment, '现场确认')
  assert.equal(opinion.analyses[0].value, '小时数据缺失')
  assert.deepEqual(opinion.actions, ['检查泵'])
  assert.deepEqual(opinion.continuity, [{ label: '连续性', value: '不同因' }])
  assert.ok(flat(opinion.extras).includes(':主要证据标签=告警'))
  const existing = jiangsuOpinionGroups({ summary: '审核版本', sections: [] }, { structured })
  assert.equal(existing.summary, '审核版本')
  assert.deepEqual(existing.analyses, [])
})
