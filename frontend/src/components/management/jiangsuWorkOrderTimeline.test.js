import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  buildTimeSlice,
  buildTimelineNodes,
  fmtNodeWhen,
  fmtSpan,
  hourlyFacts,
  layoutTimeline,
  nodeFocus,
  pickDefaultNode,
  timelineRange,
  timelineTicks,
  toTime,
} from './jiangsuWorkOrderTimeline.js'

const HOUR = 3600000
const t = text => toTime(text)
// 取证窗口 10-26 00:00 至 10-28 00:00，共 48 小时
const range = { start: t('2026-10-26 00:00:00'), end: t('2026-10-28 00:00:00') }
const details = [
  { id: 1, processStep: 'CreateOrder', processStepName: '创建工单', processTimeStr: '2026-10-27 10:31:47', processUserName: '甲' },
  {
    id: 2, processStep: 'FaultProcess', processStepName: '故障处理', processUserName: '甲', submitRemark: '现场校准',
    processSdtTime: '2026-10-27T10:32:14.873', processEdtTime: '2026-10-27T13:45:13.04', processTimeStr: '2026-10-27 13:45:13',
  },
  { id: 3, processStep: 'FaultReview', processStepName: '运维单位复核', processTimeStr: '2026-10-28 15:35:42', processUserName: '乙' },
]
const qcTasks = [
  { rId: 'a', qcType: '零点检查', qc_result: '合格', poll: 'CO', sStart: '2026-10-27 01:45:00' },
  { rId: 'b', qcType: '跨度检查', qc_result: '不合格', poll: 'CO', sStart: '2026-10-27 03:45:00' },
]
const dataImpacts = [
  { pollutant: 'CO', decision: 'partial_exclude', start: '2026-10-27 10:00:00', end: '2026-10-27 10:59:59' },
  { pollutant: 'CO', decision: 'needs_evidence', start: '2026-10-27 11:00:00', end: '2026-10-27 23:59:59' },
  { pollutant: 'CO', decision: 'keep' },
  { pollutant: 'PM10', decision: 'not_applicable', start: '2026-10-27 10:00:00', end: '2026-10-27 11:00:00' },
]
const fixture = () => buildTimelineNodes({ workOrder: { details }, qcTasks, dataImpacts })

test('toTime：证据包的两种时间写法都解析成毫秒，空值与非法值返回 null', () => {
  assert.equal(toTime('2026-10-27 13:45:13'), new Date(2026, 9, 27, 13, 45, 13).getTime())
  assert.equal(toTime('2026-10-27T10:32:14.873'), new Date(2026, 9, 27, 10, 32, 14, 873).getTime())
  assert.equal(toTime(1793000000000), 1793000000000)
  for (const empty of [null, undefined, '', '   ', '昨天', Number.NaN]) assert.equal(toTime(empty), null)
})

test('系统事实整理成节点：工单节点在人的处置侧，质控与处置区间在系统侧；不带时间或不适用的不上时间线', () => {
  const nodes = fixture()
  assert.equal(nodes.length, 7)
  const handling = nodes.find(node => node.id === 'process:2')
  assert.equal(handling.side, 'people')
  assert.equal(handling.origin, 'system')
  // 故障处理是一个时段：起止取平台的开始/完成时间，提交时刻另存
  assert.equal(handling.start, t('2026-10-27T10:32:14.873'))
  assert.equal(handling.end, t('2026-10-27T13:45:13.04'))
  assert.equal(handling.at, t('2026-10-27 13:45:13'))
  assert.equal(handling.remark, '现场校准')
  const zero = nodes.find(node => node.id === 'qc:a')
  assert.deepEqual([zero.side, zero.outcome, zero.resultText, zero.tone], ['system', 'pass', '合格', 'pass'])
  assert.equal(nodes.find(node => node.id === 'qc:b').tone, 'fail')
  assert.deepEqual(
    nodes.filter(node => node.kind === 'disposition').map(node => [node.title, node.tone]),
    [['CO 部分剔除', 'exclude'], ['CO 需要补证', 'uncertain']]
  )
  assert.ok(nodes.every((node, index) => index === 0 || node.start >= nodes[index - 1].start))
})

test('排布：时间上靠近的节点归入一列，上下分侧，列的位置按起始时刻的比例', () => {
  // 轨道 960px：每小时 20px；卡片宽 100px，相当于 5 小时内的起始时刻归入同一列
  const { columns, markers, ready, toX } = layoutTimeline(fixture(), range, { width: 960, cardWidth: 100 })
  assert.equal(ready, true)
  assert.deepEqual(columns.map(column => [column.side, column.pinned, column.label]), [
    ['system', null, '10-27'],
    ['system', null, '10-27'],
    ['people', null, '10-27'],
    ['people', 'after', '窗口后'],
  ])
  assert.deepEqual(columns[0].rows.map(row => [row.timeText, row.title]), [['01:45', '零点检查'], ['03:45', '跨度检查']])
  // 10:00 与 11:00 起始相距 20px，同列；时段在行里只写起始时刻，完整范围放在 spanText
  assert.deepEqual(columns[1].rows.map(row => [row.timeText, row.spanText]), [['10:00', '10:00~10:59'], ['11:00', '11:00~23:59']])
  // 列中心 = 两个起始时刻的中点：(515 + 555) / 2 = 535，卡片 100 宽 → 左沿 485
  assert.ok(Math.abs(columns[0].left - 485) < 0.01)
  assert.ok(Math.abs(columns[1].left - 640) < 0.01)
  // 人的处置侧：创建工单与故障处理起始相距不到 1px，同列，中心取两个起始时刻的中点
  assert.ok(Math.abs(columns[2].left - ((toX(t('2026-10-27 10:31:47')) + toX(t('2026-10-27 10:32:14'))) / 2 - 50)) < 0.01)
  // 窗口结束后的运维单位复核收进右端的"窗口后"列，行上带日期；带日期的行更宽，卡片加宽一档
  assert.deepEqual(columns[3].rows.map(row => [row.timeText, row.title, row.offwindow]), [['10-28 15:35', '运维单位复核', true]])
  assert.equal(columns[3].width, 120)
  assert.ok(Math.abs(columns[3].left - (960 - 120)) < 0.01)
  // 只写时刻的列不加宽
  assert.equal(columns[0].width, 100)
  // 轴上的标记：剔除区间从 10:00（680px）画到 10:59（约 700px）
  const exclusion = markers.find(marker => marker.node.id === 'impact:0')
  assert.ok(Math.abs(exclusion.x - 680) < 0.01)
  assert.ok(Math.abs(exclusion.xEnd - 700) < 0.01)
  // 窗口外的事件不在轴上
  assert.equal(markers.some(marker => marker.node.id === 'process:3'), false)
})

test('排布：同侧相邻卡片相撞时并入邻列，只增加行数', () => {
  // 轨道 480px、卡片 100px：两个质控相距 101.7px，超过卡片宽度各成一列；
  // 后一列靠右被轨道边缘夹住（左沿 380），落进前一列的间隙（390 + 8），于是并成一列
  const nodes = buildTimelineNodes({
    qcTasks: [
      { rId: 'x', qcType: '零点检查', qc_result: '合格', sStart: '2026-10-27 10:00:00' },
      { rId: 'y', qcType: '跨度检查', qc_result: '合格', sStart: '2026-10-27 20:10:00' },
    ],
  })
  const { columns } = layoutTimeline(nodes, range, { width: 480, cardWidth: 100, gap: 8 })
  assert.equal(columns.length, 1)
  assert.deepEqual(columns[0].rows.map(row => row.timeText), ['10:00', '20:10'])
})

test('排布：行数超过上限时折叠，优先留需要核验的行，选中的行一定可见', () => {
  const qcTasks = Array.from({ length: 6 }, (_, index) => ({
    rId: `q${index}`, qcType: index === 5 ? '跨度检查' : '零点检查', qc_result: index === 5 ? '不合格' : '合格',
    sStart: `2026-10-27 0${index + 1}:00:00`,
  }))
  const nodes = buildTimelineNodes({ qcTasks })
  const { columns } = layoutTimeline(nodes, range, { width: 480, cardWidth: 100, maxRows: 3, selectedId: 'qc:q2' })
  assert.equal(columns.length, 1)
  // 选中行 + 不合格行占两席，剩一席给最早的一条合格
  assert.deepEqual(columns[0].rows.map(row => row.title), ['零点检查', '零点检查', '跨度检查'])
  assert.deepEqual(columns[0].rows.map(row => row.selected), [false, true, false])
  assert.equal(columns[0].folded, 3)
  assert.equal(columns[0].allRows.length, 6)
})

test('排布：窗口外的事件与窗口内的列相撞时并入，窗口外的行带日期', () => {
  const nodes = buildTimelineNodes({
    workOrder: { details: [
      { id: 1, processStep: 'FaultProcess', processStepName: '故障处理', processTimeStr: '2026-10-27 22:30:00' },
      { id: 2, processStep: 'FaultReview', processStepName: '运维单位复核', processTimeStr: '2026-10-28 01:00:00' },
    ] },
  })
  const { columns } = layoutTimeline(nodes, range, { width: 480, cardWidth: 100 })
  assert.equal(columns.length, 1)
  assert.equal(columns[0].pinned, null)
  assert.deepEqual(columns[0].rows.map(row => [row.timeText, row.offwindow]), [['22:30', false], ['10-28 01:00', true]])
})

test('排布：跨过窗口两端的时段只写窗口内的那一端，列的时刻也夹到窗口边上；保留区间排在质控任务之后', () => {
  const nodes = buildTimelineNodes({
    qcTasks: [{ rId: 'a', qcType: '零点检查', qc_result: '合格', sStart: '2026-10-27 01:45:00' }],
    dataImpacts: [
      // 20 天前就开始、伸进窗口的保留区间；窗口起点前就结束的时段
      { pollutant: 'CO', decision: 'keep', start: '2026-10-07 17:00:00', end: '2026-10-27 00:30:00' },
      // 一直延续到窗口结束之后
      { pollutant: 'CO', decision: 'keep', start: '2026-10-27 03:00:00', end: '2026-10-30 09:59:00' },
      // 把整个窗口都盖住
      { pollutant: 'CO', decision: 'keep', start: '2026-10-01 00:00:00', end: '2026-11-01 00:00:00' },
    ],
  })
  // 轨道 960px、卡片 300px：夹到窗口起点（0px）的两段与 01:45（515px）相距超过一个卡片宽，各成一列
  const { columns } = layoutTimeline(nodes, range, { width: 960, cardWidth: 300 })
  assert.equal(columns.length, 2)
  // 两个长时段都夹到窗口起点：列的时刻是窗口起点那天，不会写成 10 月初
  assert.deepEqual(columns.map(column => [column.label, column.time]), [
    ['10-26', range.start],
    ['10-27', t('2026-10-27 01:45:00')],
  ])
  assert.ok(Math.abs(columns[0].anchorX) < 0.01)
  assert.deepEqual(columns[0].rows.map(row => [row.timeText, row.title]), [['全程', 'CO 保留'], ['至 00:30', 'CO 保留']])
  // 质控任务是发生过的事件，排在同列的保留区间前面；跨过窗口终点的时段写"几点起"
  assert.deepEqual(columns[1].rows.map(row => [row.timeText, row.title]), [['01:45', '零点检查'], ['03:00 起', 'CO 保留']])
  // 完整范围仍留在悬停提示用的 spanText 里
  assert.equal(columns[0].rows[0].spanText, '10-01 00:00 ~ 11-01 00:00')
})

test('排布：轨道还没量出宽度时不排布', () => {
  const { columns, ready } = layoutTimeline(fixture(), range, { width: 0 })
  assert.equal(ready, false)
  assert.deepEqual(columns, [])
})

test('轴刻度：间隔按每小时像素选，0 点标为日界线', () => {
  const wide = timelineTicks(range, 900)
  assert.equal(wide.length, 9)
  // 窗口从 0 点开始，起点本身也是一条日界线
  assert.deepEqual(wide.filter(tick => tick.day).map(tick => tick.time),
    [t('2026-10-26 00:00:00'), t('2026-10-27 00:00:00'), t('2026-10-28 00:00:00')])
  const narrow = timelineTicks(range, 480)
  assert.equal(narrow.length, 5)
  assert.equal(narrow[0].time, t('2026-10-26 00:00:00'))
  // 更窄的轨道（3 天铺在 500px 上）只留日界线
  const days = timelineTicks({ start: range.start, end: range.start + 72 * HOUR }, 500)
  assert.equal(days.length, 4)
  assert.ok(days.every(tick => tick.day))
})

test('默认选中：先剔除、再待补证、再现场处置节点', () => {
  assert.equal(pickDefaultNode(fixture()).id, 'impact:0')
  const noExclude = fixture().filter(node => node.tone !== 'exclude')
  assert.equal(pickDefaultNode(noExclude).id, 'impact:1')
  const processOnly = fixture().filter(node => node.kind === 'process')
  assert.equal(pickDefaultNode(processOnly).id, 'process:2')
  assert.equal(pickDefaultNode([]), null)
  assert.equal(pickDefaultNode(null), null)
})

test('选中节点后 5 分钟曲线的范围：时段取整段并各留半小时，时刻取前后各两小时（质控一小时）', () => {
  const nodes = fixture()
  const span = nodes.find(node => node.id === 'impact:1')
  assert.deepEqual(nodeFocus(span), { start: t('2026-10-27 10:30:00'), end: t('2026-10-28 00:29:59') })
  const create = nodes.find(node => node.id === 'process:1')
  assert.deepEqual(nodeFocus(create), { start: t('2026-10-27 08:31:47'), end: t('2026-10-27 12:31:47') })
  assert.deepEqual(nodeFocus(nodes.find(node => node.id === 'qc:a')), { start: t('2026-10-27 00:45:00'), end: t('2026-10-27 02:45:00') })
})

test('时刻切片：各路数据取该小时的值，没有数据的那一路不占位', () => {
  const time = t('2026-10-27 10:20:00')
  const slice = buildTimeSlice(time, {
    points: [{ time: '2026-10-27 09:00:00', value: 0.4 }, { time: '2026-10-27 10:00:00', value: 1.148 }],
    unit: 'mg/m³',
    band: [{ time: '2026-10-27 10:00:00', min: 0.38, median: 0.45, max: 0.52, target: 1.148 }],
    weather: [{ timePoint: '2026-10-27 10:00:00', windSpeed: 4, windDirection: 337, temperature: 16.4, humidity: 87, pressure: 1020, rain: 0 }],
    // 宽表动环
    env: [{ timePoint: '2026-10-27 10:00', StationTemp: '27.294', StationHum: '52.428', SampleFlow: '-43.55' }],
    fiveMinute: { points_by_pollutant: { CO: [{ time: '2026-10-27 10:00:00', value: 1, flag: 'PS' }, { time: '2026-10-27 10:55:00', value: 2 }] } },
    pollutant: 'CO',
  })
  assert.deepEqual(slice.map(item => [item.key, item.value]), [
    ['station', '1.148 mg/m³'],
    ['band', '0.38~0.52（中位 0.45）mg/m³'],
    ['weather', '风速 4 m/s · 风向 337° · 16.4 ℃ · 湿度 87% · 1020 hPa · 降水 0'],
    ['env', '站房温度 27.294 · 站房湿度 52.428 · 采样流量 -43.55'],
    ['minute', '2 个点，含质控标识 1'],
  ])
  assert.equal(slice.find(item => item.key === 'minute').label, '5 分钟原始')

  // 长表动环：一行一个指标；工单目标污染物没有分钟数据时取包里的第一个并注明
  const long = buildTimeSlice(t('2026-10-27 10:20:00'), {
    env: [{ pollutantCode: 'IA', monvalue: '0.000', timepoint: '2026-10-27 10:00:00' }, { pollutantCode: 'IB', monvalue: '1.2', timepoint: '2026-10-27 10:00:00' }],
    fiveMinute: { points_by_pollutant: { SO2: [{ time: '2026-10-27 10:05:00', value: 5 }] } },
    pollutant: 'PM2.5',
  })
  assert.deepEqual(long.map(item => [item.key, item.label, item.value]), [
    ['env', '站房动环', 'IA 电流 0 · IB 电流 1.2'],
    ['minute', '5 分钟原始（SO2）', '1 个点'],
  ])
  // 那一小时什么数据都没有：不产出空切片
  assert.deepEqual(buildTimeSlice(t('2026-10-26 05:00:00'), { points: [] }), [])
})

test('小时值事实：统计区间内的点数、缺测与峰谷值及出现时刻', () => {
  const points = [
    { time: '2026-10-27 10:00:00', value: 1.148 },
    { time: '2026-10-27 11:00:00', value: null },
    { time: '2026-10-27 12:00:00', value: 0.52 },
    { time: '2026-10-27 13:00:00', value: 9 }, // 区间外
  ]
  const facts = hourlyFacts(points, t('2026-10-27 10:00:00'), t('2026-10-27 12:59:59'), 'mg/m³')
  assert.deepEqual(facts, {
    count: 3, missing: 1, unit: 'mg/m³',
    peak: { value: 1.148, time: t('2026-10-27 10:00:00') },
    low: { value: 0.52, time: t('2026-10-27 12:00:00') },
    mean: (1.148 + 0.52) / 2,
  })
  assert.deepEqual(hourlyFacts([], 0, HOUR), { count: 0, missing: 0, unit: '' })
})

test('时间范围：窗口无效时退到节点的时间跨度；跨度不足一小时时左右各放宽', () => {
  assert.deepEqual(timelineRange('2026-10-26 00:00:00', '2026-10-28 00:00:00'), range)
  const nodes = fixture()
  assert.deepEqual(timelineRange(null, undefined, nodes), { start: nodes[0].start, end: t('2026-10-28 15:35:42') })
  const narrow = timelineRange('2026-10-27 10:00:00', '2026-10-27 10:10:00')
  assert.equal(narrow.end - narrow.start, HOUR)
  assert.equal(narrow.start, t('2026-10-27 09:35:00'))
})

test('时段文案：同时同日只写时刻，跨日带上日期', () => {
  assert.equal(fmtSpan(t('2026-10-27 10:00:00'), t('2026-10-27 10:59:59')), '10:00~10:59')
  assert.equal(fmtSpan(t('2026-10-27 10:00:00'), null), '10:00')
  assert.equal(fmtSpan(t('2026-10-27 23:00:00'), t('2026-10-28 01:00:00')), '10-27 23:00 ~ 10-28 01:00')
})

test('悬停提示里的节点时间：窗口内只写时刻，起点或终点落在窗口外的带上日期', () => {
  const at = (start, end = null) => ({ start: t(start), end: end === null ? null : t(end) })
  assert.equal(fmtNodeWhen(at('2026-10-27 10:00:00'), range), '10:00')
  assert.equal(fmtNodeWhen(at('2026-10-27 10:00:00', '2026-10-27 10:59:59'), range), '10:00~10:59')
  // 20 天前就开始的保留区间：不能读成窗口内某天的 17:00
  assert.equal(fmtNodeWhen(at('2026-10-07 17:00:00', '2026-10-27 09:59:00'), range), '10-07 17:00~09:59')
  assert.equal(fmtNodeWhen(at('2026-10-27 17:00:00', '2026-10-30 09:59:00'), range), '17:00~10-30 09:59')
})
