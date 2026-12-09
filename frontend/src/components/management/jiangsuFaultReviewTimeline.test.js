import assert from 'node:assert/strict'
import test from 'node:test'
import { buildTimelineNodes, fmtClock, fmtDay, toTime } from './jiangsuWorkOrderTimeline.js'
import { faultBandSeries, faultHourTracks, faultLayout, faultPollutantList, faultReviewEvents, faultReviewImpacts, faultReviewRange, faultVisibleTracks } from './jiangsuFaultReviewTimeline.js'

const time = hour => `2026-12-04T${String(hour).padStart(2, '0')}:00:00+08:00`
const range = { start: toTime(time(8)), end: toTime(time(13)) }
const points = (...values) => values.map((value, index) => ({ time: time(8 + index), value }))
const suggested = { pollutant: 'NO', decision: 'partial_exclude', station_code: 'S1', start: time(8), end: time(11) }

test('主图分开污染物和区间，保留真实零值及缺小时断点', () => {
  const impacts = faultReviewImpacts({
    ai: [suggested, { ...suggested, pollutant: 'NO₂', end: time(10) }, { ...suggested, pollutant: 'O3', station_code: 'S2' }],
    humanDecision: { action: 'confirm', data_impact: [{ ...suggested, end: time(10) }] },
    stationCodes: ['S1'],
  })
  const rows = faultHourTracks({ range, impacts, data: {
    pollutant: 'NO', comparison_pollutant: 'NO2', points: points(6, 0, 10, 13).filter((_, index) => index !== 2),
    comparison_points: points(20, 13, 16, 24), extra_points: { O3: points(15, 21) },
  } })
  assert.deepEqual(rows.map(row => row.code), ['NO', 'NO2'])
  assert.equal(rows[0].readAt.get(toTime(time(9))), 0)
  assert.equal(rows[0].readAt.get(toTime(time(10))), null)
  assert.deepEqual(rows.map(row => row.intervals.map(item => [item.source, item.end])), [
    [['ai', toTime(time(11))], ['human', toTime(time(10))]], [['ai', toTime(time(10))]],
  ])
})

test('主指标缺测时仍提供其他待核指标，互证默认为辅助并保留各自单位', () => {
  const rows = faultHourTracks({ range, data: {
    pollutant: 'CO', unit: 'mg/m³', pollutants: ['CO', 'NO'], points: points(null),
    extra_points: { NO: points(9), NO2: points(28) },
  } })
  assert.deepEqual(rows.map(row => [row.code, row.unit, row.hasData, row.supporting]), [
    ['CO', 'mg/m³', false, false], ['NO', 'μg/m³', true, false], ['NO2', 'μg/m³', true, true],
  ])
})

test('退回的人工意见不画成核定区间，缺边界或归属的建议不画到其他污染物', () => {
  const impacts = faultReviewImpacts({ ai: [{ ...suggested, pollutant: '' }, { ...suggested, start: null }],
    humanDecision: { action: 'reject', data_impact: [suggested] } })
  assert.deepEqual(impacts.map(item => [item.source, item.plot]), [['ai', false], ['ai', false]])
})

test('同域范围只连接有效连续小时，并与主指标口径一致', () => {
  const band = { pollutant: 'NO', scope: 'same_city', band: [8, 9, 11, 12].map(hour => ({ time: time(hour), min: 4, median: 7, max: 9 })) }
  assert.equal(faultBandSeries(band, { code: 'NO2' }, range), null)
  const comparison = faultBandSeries(band, { code: 'NO', unit: 'μg/m³' }, range)
  assert.equal(comparison.series.name, '同城中位')
  assert.deepEqual(comparison.rangeSegments.map(([start, , , end]) => [start, end]), [
    [toTime(time(8)), toTime(time(9))], [toTime(time(11)), toTime(time(12))],
  ])
})

test('只从有记录的时间生成节点，办结和处置原文分别保留来源', () => {
  const workOrder = { order: { createTime: time(8), finishTime: time(13) }, details: [
    { processTimeStr: time(9), processStepName: '故障处理', processContent: '清洗采样管路' },
    { processStepName: '口头反馈已恢复' },
  ] }
  const nodes = buildTimelineNodes({ workOrder, qcTasks: [
    { qcType: '首检', sStart: time(8), poll: 'NO', qc_result: '不合格' },
    { qcType: '复测', sStart: time(11), poll: 'NO', qc_result: '合格' },
  ] })
  const events = faultReviewEvents(nodes, workOrder, [{ alarmTime: time(10), alarmContent: '电源告警' }])
  assert.deepEqual(events.filter(item => item.core).map(item => item.title), ['首检', '工单创建', '故障处理', '复测', '平台办结'])
  assert.equal(events.find(item => item.title === '故障处理').remark, '清洗采样管路')
  assert.deepEqual(faultReviewRange({}, events), range)
  assert.equal(faultReviewRange({}, []), null)
})

// 真实工单里 AI 常把多个污染物写进同一条处置，或对全站每项都给"保留"
test('一条处置写了多个污染物时拆到各自指标；只给"保留"的指标不占图的高度', () => {
  const impacts = faultReviewImpacts({ ai: [
    { ...suggested, pollutant: '其他因子（PM10、PM2.5、SO2、NO2、NOX、CO）', decision: 'keep', start: undefined, end: undefined },
    { ...suggested, pollutant: 'NO2/NOX' },
  ] })
  assert.deepEqual(impacts.map(item => [item.pollutant, item.decision]), [
    ['PM10', 'keep'], ['PM2.5', 'keep'], ['SO2', 'keep'], ['NO2', 'keep'], ['NOX', 'keep'], ['CO', 'keep'],
    ['NO2', 'partial_exclude'], ['NOX', 'partial_exclude'],
  ])
  const rows = faultHourTracks({ range, impacts, data: {
    pollutant: 'NO', points: points(9, 8, 7),
    extra_points: { SO2: points(4, 4, 4), NO2: points(20, 18, 0), NOX: points(40, 38, 10) },
  } })
  const { visible, skipped } = faultVisibleTracks(rows)
  assert.deepEqual(visible.map(row => [row.code, row.intervals.length]), [['NO', 0], ['NO2', 1], ['NOX', 1]])
  assert.deepEqual(skipped, [])
  assert.deepEqual(faultPollutantList('全站参数（SO2、NOX、NO、PM10、PM2.5、CO、O3）'), ['SO2', 'NOX', 'NO', 'PM10', 'PM2.5', 'CO', 'O3'])
  assert.deepEqual(faultPollutantList('二氧化硫、氮氧化物'), ['SO2', 'NOX'])
  assert.deepEqual(faultPollutantList(''), [])
})

test('工单点名的指标写成一串时拆开；没曲线也没区间的留一句话，主目标空着也占一行', () => {
  const named = faultHourTracks({ range, data: { pollutant: 'NO', pollutants: ['NO', 'SO2、CO、O3'], points: points(9, 8, 7) } })
  const { visible, skipped } = faultVisibleTracks(named)
  assert.deepEqual(visible.map(row => row.code), ['NO'])
  assert.deepEqual(skipped.map(row => row.code), ['SO2', 'CO', 'O3'])
  // 主目标整串点名、自己的序列为空：按第一个指标出图，曲线取自 extra_points，不被空序列盖掉
  const station = faultHourTracks({ range, data: {
    pollutant: '全站参数（SO2、NO2）', unit: 'μg/m³', points: [],
    extra_points: { SO2: points(5, 6, 7), NO2: points(8, 9, 10) },
  } })
  assert.deepEqual(faultVisibleTracks(station).visible.map(row => [row.code, row.hasData, row.unit]), [['SO2', true, 'μg/m³'], ['NO2', true, 'μg/m³']])
})

test('横轴盖住伸到取证窗口外的建议区间；没有区间时仍按取证窗口', () => {
  const impacts = faultReviewImpacts({ ai: [{ ...suggested, start: time(6), end: time(10) }] })
  assert.deepEqual(faultReviewRange({ window_start: time(8), window_end: time(13) }, [], {}, impacts),
    { start: toTime(time(6)), end: toTime(time(13)) })
  assert.deepEqual(faultReviewRange({ window_start: time(8), window_end: time(13) }, [], {}, []), range)
  // 起止相同的退化窗口左右各放宽半小时，图不会因为宽度为零而画不出来
  assert.deepEqual(faultReviewRange({ window_start: time(8), window_end: time(8) }, [], {}),
    { start: toTime(time(8)) - 1800000, end: toTime(time(8)) + 1800000 })
})

// 真实工单常见：同一指标 11–12 时"保留"、13 时单点"部分剔除"。行首两条都写，待核的在前
test('行首结论列出该行的每条处置，待核的排在前；跨日时带日期；重复告警只留一条', () => {
  const keep = { pollutant: 'SO2', decision: 'keep', station_code: 'S1', start: time(9), end: time(10) }
  const impacts = faultReviewImpacts({ ai: [keep, { ...keep, decision: 'partial_exclude', start: time(11), end: time(11) }],
    humanDecision: { action: 'confirm', data_impact: [{ ...keep, decision: 'partial_exclude' }] } })
  const clock = hour => fmtClock(toTime(time(hour)))
  const day = fmtDay(toTime(time(9)))
  const [row] = faultHourTracks({ range, impacts, data: { pollutant: 'SO2', points: points(4, 4, 4) } })
  assert.deepEqual(row.notesBySource.map(group => [group.label, group.notes.map(note => [note.text, note.flagged])]), [
    ['AI 建议', [[`${clock(11)} 部分剔除`, true], [`${clock(9)}~${clock(10)} 保留`, false]]],
    ['人工核定', [[`${clock(9)}~${clock(10)} 部分剔除`, true]]],
  ])
  const [wide] = faultHourTracks({ range: { start: toTime(time(8)), end: toTime(time(8)) + 2 * 86400000 }, impacts,
    data: { pollutant: 'SO2', points: points(4, 4, 4) } })
  assert.deepEqual(wide.notesBySource[0].notes.map(note => note.text), [
    `${day} ${clock(11)} 部分剔除`, `${day} ${clock(9)}~${clock(10)} 保留`,
  ])
  const alarms = [{ alarmTime: time(9), alarmContent: '电源告警' }, { alarmTime: time(9), alarmContent: '电源告警' }, { alarmTime: time(10), alarmContent: '电源告警' }]
  assert.deepEqual(faultReviewEvents([], {}, alarms).map(node => node.at), [toTime(time(9)), toTime(time(10))])
})

// 终点写成 xx:59:59（含到整点）的小时处置与写成整点（不含）的是同一个意思；人工照 AI 确认时不重复罗列
test('xx:59:59 的终点按整点显示；人工核定的区间与 AI 完全一致时行首只写"同 AI 建议"', () => {
  const inclusive = { pollutant: 'NO', decision: 'partial_exclude', station_code: 'S1', start: time(9), end: '2026-12-04T09:59:59+08:00' }
  const through = { ...inclusive, start: time(10), end: '2026-12-04T10:59:00+08:00' }
  const same = faultReviewImpacts({ ai: [inclusive, through],
    humanDecision: { action: 'confirm', data_impact: [inclusive, through] } })
  assert.deepEqual(same.filter(item => item.source === 'ai').map(item => item.end), [toTime(time(10)), toTime(time(11))])
  assert.equal(same.find(item => item.source === 'human').timeText, same.find(item => item.source === 'ai').timeText)
  const clock = hour => fmtClock(toTime(time(hour)))
  const [row] = faultHourTracks({ range, impacts: same, data: { pollutant: 'NO', points: points(4, 4, 4) } })
  assert.deepEqual(row.notesBySource.map(group => [group.label, group.notes.map(note => note.text)]), [
    ['AI 建议', [`${clock(9)}~${clock(10)} 部分剔除`, `${clock(10)}~${clock(11)} 部分剔除`]],
    ['人工核定', ['同 AI 建议']],
  ])
  // 非小时处置的终点保持原样
  const minute = faultReviewImpacts({ ai: [{ ...inclusive, granularity: '5min' }] })
  assert.equal(minute[0].end, toTime('2026-12-04T09:59:59+08:00'))
})

// 只有一个指标待核时，同站互证曲线与同域中位并进同一张图（单位不同也并进去，由图组件配右侧纵轴）；
// 多个指标待核时才各占一行
test('行排布：单指标时互证与同域并进同一行，多指标时各占一行', () => {
  const primary = { code: 'PM10', unit: 'μg/m³' }
  const other = { code: 'NO', unit: 'μg/m³' }
  const peer = { code: 'PM2.5', unit: 'μg/m³', supporting: true }
  const band = { series: { name: '同城中位' }, rangeSegments: [] }
  assert.deepEqual(faultLayout([primary], [peer], band, { peers: true, band: true }),
    [{ ...primary, band, companions: [peer] }])
  assert.deepEqual(faultLayout([primary], [peer], band), [{ ...primary, companions: [] }])
  assert.deepEqual(faultLayout([primary, other], [peer], band, { peers: true, band: true }),
    [{ ...primary, band, companions: [] }, other, peer])
  assert.deepEqual(faultLayout([primary, other], [peer], band, {}), [{ ...primary, companions: [] }, other])
  const coPeer = { code: 'CO', unit: 'mg/m³', supporting: true }
  assert.deepEqual(faultLayout([primary], [peer, coPeer], null, { peers: true }), [{ ...primary, companions: [peer, coPeer] }])
  assert.deepEqual(faultLayout([], [peer]), [])
})
