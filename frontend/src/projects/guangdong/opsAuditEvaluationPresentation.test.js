import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  auditAgreement, auditConclusion, clockText, datasetLabel, delta, durationText, evidenceText, formValueRows,
  gateChecks, gateSummary, isVisualKind, itemTitle, jobLabel, jobStatus, kindLabel, kindQuestion, outputText,
  outcomeSegments, pipelineSteps,
  reasonCodesText, relationLabel, changeLabel, sharedChangeTone, stageLabel, stateLabel, stateTone, verdictHint,
} from './opsAuditEvaluationPresentation.js'

const GATES = {
  gates: {
    gates: { min_human_checks: 30, prelabel_agreement: 0.9, precision: 0.8, uncertain_rate: 0.2, call_success_rate: 0.95 },
    call_success_rate: 1,
    by_rule: {
      RULE_A: { human_labeled: 35, human_checks_required: 30, prelabel_agreement: 0.94, prelabel_compared: 35,
                precision: 0.86, uncertain_rate: 0.05, call_success_rate: 1,
                checks: { human_checks: true, prelabel_agreement: true, precision: true, uncertain_rate: true, call_success_rate: true },
                passed: true },
      RULE_B: { human_labeled: 2, human_checks_required: 30, prelabel_agreement: null, prelabel_compared: 0,
                precision: null, uncertain_rate: 0, call_success_rate: null,
                checks: { human_checks: false, prelabel_agreement: null, precision: null, uncertain_rate: true, call_success_rate: null },
                passed: false },
    },
  },
}

test('every worklist kind maps to a label, a tone and a visual flag', () => {
  for (const kind of ['range_kept', 'range_cleared', 'other_cleared', 'deterministic_final', 'zero_yield_sample',
    'negative_control', 'visual_hit_pending', 'visual_cleared_sample', 'visual_manual_review', 'visual_miss_sample']) {
    assert.equal(isVisualKind(kind), kind.startsWith('visual_'), kind)
  }
  assert.equal(isVisualKind('unknown_kind'), false)
})

test('verdict hints and audit outcome follow the worklist kind, not the chosen button', () => {
  // 同样选"问题"：命中待判是报对了，未命中抽样是漏报。
  assert.deepEqual(auditAgreement('visual_hit_pending', 'issue'), { text: '审核报对了', tone: 'success' })
  assert.deepEqual(auditAgreement('visual_hit_pending', 'no_issue'), { text: '审核误报', tone: 'danger' })
  assert.deepEqual(auditAgreement('visual_miss_sample', 'issue'), { text: '审核漏报', tone: 'danger' })
  assert.deepEqual(auditAgreement('visual_miss_sample', 'no_issue'), { text: '审核未报，正确', tone: 'success' })
  assert.deepEqual(auditAgreement('range_cleared', 'issue'), { text: '清除错了，应为问题', tone: 'danger' })
  assert.deepEqual(auditAgreement('range_cleared', 'no_issue'), { text: '清除正确', tone: 'success' })
  assert.deepEqual(auditAgreement('visual_manual_review', 'issue'), { text: '确有问题，审核未报出', tone: 'danger' })
  // 待定与未判定不下结论。
  for (const label of ['unknown', '', undefined]) {
    assert.deepEqual(auditAgreement('range_kept', label), { text: '待定：无法判断，不计入查准与查全', tone: 'neutral' })
  }
  assert.equal(verdictHint('visual_manual_review', 'unknown'), '照片或表单无法判断')
  assert.equal(verdictHint('visual_miss_sample', 'unknown'), '证据不足，无法判断')
  assert.equal(auditConclusion('visual_cleared_sample'), '报出后复核清除')
  assert.equal(auditConclusion('visual_manual_review'), '转人工复核，未给出结论')
  assert.equal(auditConclusion('something_else'), '未记录')
})

test('rule worklist kinds state the question to judge; visual kinds take it from the evidence', () => {
  // 对照样本改叫"判为正常字段"：名称直接说清清单里是什么，不用先理解"对照"是什么。
  assert.equal(kindLabel('negative_control'), '判为正常字段')
  assert.equal(itemTitle({ title: '量程比对判为正常的字段：与已报超量程同字段、同品牌，抽 20 条' }),
    '与已报超量程同字段、同品牌，抽 20 条')
  // 规则类清单的案例不带规则问题：每一类都要有一句要核对的话，且与选项含义指向同一个判定。
  for (const kind of ['range_kept', 'range_cleared', 'other_cleared', 'deterministic_final', 'zero_yield_sample',
    'negative_control']) {
    assert.ok(kindQuestion(kind), kind)
  }
  assert.match(kindQuestion('negative_control'), /量程/)
  assert.match(kindQuestion('range_cleared'), /填写说明/)
  // 图片类清单的问题随案例下发（证据里的规则问题），类别本身不给，免得盖掉具体规则的问题。
  assert.equal(kindQuestion('visual_hit_pending'), '')
  assert.equal(kindQuestion('unknown_kind'), '')
})

test('queue titles drop the kind prefix that the badge already shows', () => {
  assert.equal(itemTitle({ title: '命中待判：共 2 条' }), '共 2 条')
  assert.equal(itemTitle({ title: '未命中抽样: 共 30 条' }), '共 30 条')
  // 普通清单的标题同样以类别名开头："留到最终清单的超量程"就是徽标上的"留存超量程"。
  assert.equal(itemTitle({ title: '留到最终清单的超量程：NOx截距 实测 0.000，量程 >0' }), 'NOx截距 实测 0.000，量程 >0')
  assert.equal(itemTitle({ title: '被复核清除的候选：RF_PM_SAMPLE_TUBE_TEMP_ABNORMAL，共 4 单' }),
    'RF_PM_SAMPLE_TUBE_TEMP_ABNORMAL，共 4 单')
  // 冒号前含字母数字的不是类别名，原样保留；剥完为空也保留原标题。
  assert.equal(itemTitle({ title: 'RF_RANGE_OUT_OF_SPEC: 实测超量程' }), 'RF_RANGE_OUT_OF_SPEC: 实测超量程')
  assert.equal(itemTitle({ title: '命中待判：' }), '命中待判：')
  assert.equal(itemTitle({}), '未命名')
})

test('case state helpers separate decided, undecided and unknown values', () => {
  assert.equal(stateTone('issue'), 'danger')
  assert.equal(stateTone('no_issue'), 'success')
  assert.equal(stateTone('unknown'), 'neutral')
  assert.equal(stateLabel('issue'), '问题')
  assert.equal(stateLabel('no_issue'), '非问题')
  assert.equal(stateLabel('unknown'), '未判定')
  assert.equal(stateLabel(undefined), '未判定')
})

test('pipeline steps show recorded progress and name the next step as active', () => {
  const idle = pipelineSteps({ dataset: { visual_case_count: 12 } })
  assert.deepEqual(idle.map(step => step.state), ['active', 'todo', 'todo', 'todo', 'todo', 'todo'])
  assert.equal(idle[0].fact, '未抽样')
  assert.equal(idle[2].fact, '未开始')
  assert.equal(idle[4].fact, '等待回放')

  const running = pipelineSteps({ dataset: { sampled: true, visual_case_count: 188 },
    runs: [{ mode: 'visual_prelabel', status: 'running', progress: 62 }] })
  assert.deepEqual(running.map(step => step.state), ['done', 'active', 'todo', 'todo', 'todo', 'todo'])
  assert.equal(running[2].fact, '进行中 62%', '后续步骤有作业在跑时如实显示，但不提前记为完成')
  assert.equal(running[0].fact, '188 条图片案例')

  // 真实数据里的现状：预标与回放已完成、抽检刚开始。已完成的步骤不能再写"未开始"。
  const jobs = [{ mode: 'visual_prelabel', status: 'completed', updated_at: 1797583884 },
                { mode: 'visual_run', status: 'completed', run_id: 'e30c794eb588b5ad' }]
  const midway = pipelineSteps({ dataset: { sampled: true, visual_case_count: 188 }, runs: jobs,
    progress: { cases: 56, labeled: 2, pending: 54 } })
  assert.deepEqual(midway.map(step => step.state), ['done', 'done', 'done', 'done', 'active', 'todo'])
  assert.equal(midway[0].fact, '188 条图片案例')
  // 封存是随回放一起完成的（没有单独的封存作业）：不能一边打勾一边写"未开始"。
  assert.equal(midway[1].fact, '已随回放封存')
  assert.match(midway[2].fact, /^已完成 \d{2}-\d{2} \d{2}:\d{2}$/)
  assert.equal(midway[3].fact, '回放 e30c79…')
  assert.equal(midway[4].fact, '已判 2 / 56 条')
  assert.equal(midway[5].fact, '抽检后按人工标签重评')

  // 打开结果后，封存与预标写数量而不是时间。
  const counted = pipelineSteps({ dataset: { sampled: true, visual_case_count: 188 },
    runs: [{ mode: 'visual_seal', status: 'completed', updated_at: 1797580000 }, ...jobs],
    result: { sealed_image_count: 88, prelabel: { case_count: 188 } } })
  assert.equal(counted[1].fact, '封存 88 张', '打开结果后写封存张数，优先于作业完成时间')
  assert.equal(counted[2].fact, '预标 188 条')
  const sealedAlone = pipelineSteps({ dataset: { sampled: true, visual_case_count: 188 },
    runs: [{ mode: 'visual_seal', status: 'completed', updated_at: 1797580000 }] })
  assert.match(sealedAlone[1].fact, /^已完成 \d{2}-\d{2} \d{2}:\d{2}$/)
  assert.equal(sealedAlone[2].fact, '未开始', '确实没有预标作业时才写未开始')

  const complete = pipelineSteps({
    dataset: { sampled: true, visual_case_count: 188 },
    runs: [{ mode: 'visual_prelabel', status: 'completed' },
           { mode: 'visual_run', status: 'completed', run_id: 'abcdef123456' },
           { mode: 'visual_run', status: 'completed', rescored_from: 'abcdef123456' }],
    progress: { cases: 36, labeled: 36, pending: 0 },
    gates: { fact: '2 / 3 条规则达标' },
  })
  assert.deepEqual(complete.map(step => step.state), ['done', 'done', 'done', 'done', 'done', 'done'])
  assert.equal(complete[3].fact, '回放 abcdef…')
  assert.equal(complete[5].fact, '2 / 3 条规则达标')
  assert.deepEqual(complete.map(step => step.tab), ['scoring', 'scoring', 'scoring', 'scoring', 'labeling', 'scoring'])
})

test('gate summary and per-rule checks keep "insufficient samples" apart from passing', () => {
  const summary = gateSummary(GATES)
  assert.deepEqual([summary.total, summary.passed, summary.notPassed, summary.callSuccess], [2, 1, 1, 1])
  // 抽检不足的规则单独计数：它不是"不达标"，是还没法下结论。
  assert.deepEqual([summary.pendingChecks, summary.failed, summary.fact], [1, 0, '1 / 2 条规则达标'])
  assert.equal(gateSummary(null), null)
  // 回放刚跑完、还没人判：八条规则全是"抽检不足"，汇总不能写成 0 / 8 达标。
  const unevaluated = gateSummary({ gates: { by_rule: { A: GATES.gates.by_rule.RULE_B, B: GATES.gates.by_rule.RULE_B } } })
  assert.equal(unevaluated.fact, '2 条规则待补抽检')
  assert.deepEqual([unevaluated.passed, unevaluated.pendingChecks, unevaluated.failed], [0, 2, 0])
  const mixed = gateSummary({ gates: { by_rule: { A: GATES.gates.by_rule.RULE_A, B: GATES.gates.by_rule.RULE_B,
    C: { ...GATES.gates.by_rule.RULE_A, passed: false, checks: { ...GATES.gates.by_rule.RULE_A.checks, precision: false } } } } })
  assert.equal(mixed.fact, '1 / 3 条规则达标')
  assert.deepEqual([mixed.pendingChecks, mixed.failed], [1, 1])
  assert.equal(gateSummary({ gates: {} }), null)

  const passed = gateChecks(GATES.gates.by_rule.RULE_A, summary.thresholds)
  const failed = gateChecks(GATES.gates.by_rule.RULE_B, summary.thresholds)
  assert.deepEqual(passed.map(check => check.state), ['pass', 'pass', 'pass', 'pass', 'pass'])
  assert.equal(passed[0].value, '35 / 30 条')
  assert.equal(passed[0].target, '≥ 30 条')
  assert.equal(passed[3].target, '≤ 20.0%')
  assert.deepEqual(failed.map(check => check.state), ['fail', 'na', 'na', 'pass', 'na'])
  assert.equal(failed[1].value, '样本不足')
  assert.equal(failed[1].detail, '已比对 0 条')
  assert.equal(failed[2].value, '尚无已判命中')
  assert.equal(failed[4].value, '—')
})

test('outcome segments cover the funnel row and sum to the case count', () => {
  const row = { cases: 10, confirmed_by_review: 0, pending_review: 0, manual_review: 4, no_hit: 6, recognition_failed: 0 }
  const segments = outcomeSegments(row)
  assert.deepEqual(segments.map(segment => [segment.key, segment.count, segment.width]),
    [['manual_review', 4, '40%'], ['no_hit', 6, '60%']])
  assert.equal(segments.reduce((sum, segment) => sum + segment.count, 0), row.cases)
  assert.deepEqual(outcomeSegments({ cases: 0 }), [])
})

test('jobs are labelled by what they did, including rescoring', () => {
  assert.equal(jobLabel({ mode: 'visual_seal' }), '封存照片')
  assert.equal(jobLabel({ mode: 'visual_prelabel' }), '盲评预标')
  assert.equal(jobLabel({ mode: 'visual_run', rescored_from: null }), '图片识别回放')
  assert.equal(jobLabel({ mode: 'visual_run', rescored_from: 'run-a' }), '按人工标签重评')
  assert.equal(jobLabel({ mode: null, stage: 'final_issue_list' }), '历史清单评分')
  assert.equal(jobLabel({}), '评测作业')
  assert.equal(jobStatus('running').label, '执行中')
  assert.equal(jobStatus('weird').label, 'weird')
})

test('form values drop the shared table prefix into a group key and keep raw names', () => {
  const rows = formValueRows({ 'RF_Q_FLOW.AREAID': '440200', 'RF_Q_FLOW.POINTS': [2010, 4000], NOTE: null, FLAG: '' })
  assert.deepEqual(rows, [
    { key: 'RF_Q_FLOW.AREAID', table: 'RF_Q_FLOW', name: 'AREAID', value: '440200', label: '', focus: false },
    { key: 'RF_Q_FLOW.POINTS', table: 'RF_Q_FLOW', name: 'POINTS', value: '2010、4000', label: '', focus: false },
    { key: 'NOTE', table: '', name: 'NOTE', value: '（空）', label: '', focus: false },
    { key: 'FLAG', table: '', name: 'FLAG', value: '（空）', label: '', focus: false },
  ])
  // 接口给了中文名的键带上名字；没有登记的键保持原名（label 为空）。
  const named = formValueRows({ 'RF_Q_GASEOUSFLOWCHECK.AREAID': '1', X_NOPE: '2' },
    { 'RF_Q_GASEOUSFLOWCHECK.AREAID': '省市区' })
  assert.deepEqual(named.map(row => [row.name, row.label]), [['AREAID', '省市区'], ['X_NOPE', '']])
  assert.deepEqual(formValueRows(null), [])
  // 规则要比对的字段按接口给的顺序排在最前并打上标记（缓存的表单值会被重排成字母序，顺序以 form_focus 为准）；
  // 没填的值照样列出。
  const focused = formValueRows(
    { 'RF_Q_GaseousFlowCheck.AREAID': '440200', 'RF_Q_GaseousFlowCheck.RF_Valuve_85': null, 'RF_Q_GaseousFlowCheck.DF_Valuve_85': '8497' },
    { 'RF_Q_GaseousFlowCheck.DF_Valuve_85': '示值流量 · 85% 点', 'RF_Q_GaseousFlowCheck.AREAID': '省市区' },
    ['RF_Q_GaseousFlowCheck.DF_Valuve_85', 'RF_Q_GaseousFlowCheck.RF_Valuve_85'])
  assert.deepEqual(focused.map(row => [row.name, row.focus]), [['DF_Valuve_85', true], ['RF_Valuve_85', true], ['AREAID', false]])
  assert.equal(focused[1].value, '（空）')
})

test('formatters never print null as a number and keep the sign of deltas', () => {
  assert.equal(delta(0.12).value, '+12.00pp')
  assert.equal(delta(0.12).tone, 'success')
  assert.equal(delta(-0.08).value, '-8.00pp')
  assert.equal(delta(-0.08).tone, 'danger')
  assert.deepEqual(delta(null), { value: '—', tone: 'neutral' })
  assert.equal(clockText(null), '—')
  assert.equal(durationText(null, null), '—')
  assert.equal(durationText(100, 160), '1 分 0 秒')
  assert.equal(durationText(1797582595000, 1797582655000), '1 分 0 秒')
  assert.equal(sharedChangeTone('fixed'), 'success')
  assert.equal(sharedChangeTone('regressed'), 'danger')
  assert.equal(sharedChangeTone('other'), 'neutral')
  assert.equal(datasetLabel({ name: 'M3', case_count: 790, created_at: '2026-12-18T10:15:08' }), 'M3（790 案例 · 2026-12-18）')
})

test('shared report cells read as conclusions, not raw enums', () => {
  assert.equal(outputText('no_issue'), '非问题')
  assert.equal(outputText({ prediction: 'issue' }), '问题')
  assert.equal(outputText({ prediction: 'no_issue', status: 'unknown' }), '非问题 · 无法判定')
  assert.equal(outputText(null), '—')
  assert.equal(evidenceText({ order_code: 'CH2611', field: 'NOXJGCHECKVALUE', table: null }), '工单 CH2611 · 字段 NOXJGCHECKVALUE')
  assert.equal(evidenceText('备注原文'), '备注原文')
  assert.equal(evidenceText(null), '—')
  // 未知的阻断项保留原标识：不丢信息，也不猜含义。
  assert.equal(reasonCodesText(['no_paired_labels', 'human_review_required', 'something_new']),
    '没有成对评分、尚无人工复核标签、something_new')
  assert.equal(reasonCodesText([]), '')
  assert.equal(stageLabel('attachment_visual'), '图片识别')
  assert.equal(stageLabel('new_stage'), 'new_stage')
  assert.equal(relationLabel('unscored_both'), '双方未评分', '关系文案沿用评测中心的共享映射')
  assert.equal(changeLabel('same_error'), '持续错误')
})
