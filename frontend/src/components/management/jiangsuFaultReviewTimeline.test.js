import assert from 'node:assert/strict'
import test from 'node:test'
import { buildTimelineNodes, fmtClock, fmtDay, toTime } from './jiangsuWorkOrderTimeline.js'
import {
  doorCalloutTitle, faultBandSeries, faultDisplayTitle, faultDoorNodes, faultEventCallouts, faultEventGroups,
  faultEventMarkers, faultFocusWindow, faultHourTracks, faultPopupItems, faultWeatherTracks, faultLayout,
  faultNarrativeByNode, faultNodeIcon, faultPollutantList, faultReviewEvents, faultReviewImpacts, faultReviewRange,
  faultVideoNodes, faultVisibleTracks, foldNodes, layoutCallouts, recordCalloutText,
} from './jiangsuFaultReviewTimeline.js'

// 连线（折线）不穿过别的列的卡片：同一列上下叠放时，竖线从叠在前面的卡片后面经过（被卡片盖住）是设计内的
function segmentInBox([x1, y1], [x2, y2], left, top, right, bottom) {
  let t0 = 0
  let t1 = 1
  const dx = x2 - x1
  const dy = y2 - y1
  const clip = (p, q) => {
    if (p === 0) return q >= 0
    const r = q / p
    if (p < 0) { if (r > t1) return false; if (r > t0) t0 = r } else { if (r < t0) return false; if (r < t1) t1 = r }
    return true
  }
  return clip(-dx, x1 - left) && clip(dx, right - x1) && clip(-dy, y1 - top) && clip(dy, bottom - y1)
}
function lineThroughForeignCards(layout) {
  const hits = []
  for (const entry of layout.list) {
    for (const other of layout.list) {
      if (other === entry) continue
      if (Math.abs(other.anchor - entry.anchor) <= 10 && other.lane < entry.lane) continue
      for (let index = 0; index < entry.points.length - 1; index += 1) {
        const [x1, y1] = entry.points[index]
        const [x2, y2] = entry.points[index + 1]
        if (segmentInBox([x1, y1], [x2, y2], other.left + 0.5, other.top + 0.5, other.left + other.width - 0.5, other.top + other.height - 0.5)) {
          hits.push(`${entry.id}→${other.id}`)
          break
        }
      }
    }
  }
  return hits
}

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
    // 省平台工单的恢复确认步骤叫"运维单位复核"：是流转主干，默认显示
    { processTimeStr: time(12), processStepName: '运维单位复核' },
    { processTimeStr: time(12.5), processStepName: '省中心审核' },
    { processStepName: '口头反馈已恢复' },
  ] }
  const nodes = buildTimelineNodes({ workOrder, qcTasks: [
    { qcType: '首检', sStart: time(8), poll: 'NO', qc_result: '不合格' },
    { qcType: '复测', sStart: time(11), poll: 'NO', qc_result: '合格' },
  ] })
  const events = faultReviewEvents(nodes, workOrder, [{ alarmTime: time(10), alarmContent: '电源告警' }])
  assert.deepEqual(events.filter(item => item.core).map(item => item.title), ['首检', '工单创建', '故障处理', '复测', '运维单位复核', '平台办结'])
  assert.equal(events.find(item => item.title === '故障处理').remark, '清洗采样管路')
  assert.deepEqual(faultReviewRange({}, events), range)
  assert.equal(faultReviewRange({}, []), null)
})

test('直接指向数据异常的告警默认是关键节点，其余告警仍收在更多事件里', () => {
  const alarms = [
    { alarmTime: '2026-12-04T10:00:00+08:00', alarmContent: 'PM2.5监测设备离线' },
    { alarmTime: '2026-12-04T10:01:00+08:00', alarmContent: '跨度检查：不合格，相对误差超控制限' },
    { alarmTime: '2026-12-04T10:02:00+08:00', alarmContent: '工控机异常重启' },
    { alarmTime: '2026-12-04T10:03:00+08:00', alarmContent: 'PM2.5污染物浓度值突变' },
    { alarmTime: '2026-12-04T10:04:00+08:00', alarmContent: '采样流量异常：当前值0.0000 L/min，超出范围' },
    { alarmTime: '2026-12-04T10:05:00+08:00', alarmContent: '【数据库有高CPU占用】数值：3046' },
    { alarmTime: '2026-12-04T10:06:00+08:00', alarmContent: '总管静压突变' },
  ]
  const events = faultReviewEvents([], {}, alarms)
  assert.deepEqual(events.map(node => node.core), [true, true, true, true, true, false, false])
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
  // NO/NO2/NOX 属同一测量链：合并成一行（NO2/NOX 作为伴随曲线），各自区间并入主行
  assert.deepEqual(visible.map(row => [row.code, row.companions.map(peer => peer.code), row.intervals.length]),
    [['NO', ['NO2', 'NOX'], 2]])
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
  // 后时标：批次 11:00 的时次展示为 10:00（覆盖 10—11 点）
  assert.deepEqual(row.notesBySource.map(group => [group.label, group.notes.map(note => [note.text, note.flagged])]), [
    ['AI 建议', [[`${clock(10)} 部分剔除`, true], [`${clock(8)}~${clock(9)} 保留`, false]]],
    ['人工核定', [[`${clock(8)}~${clock(9)} 部分剔除`, true]]],
  ])
  const [wide] = faultHourTracks({ range: { start: toTime(time(8)), end: toTime(time(8)) + 2 * 86400000 }, impacts,
    data: { pollutant: 'SO2', points: points(4, 4, 4) } })
  assert.deepEqual(wide.notesBySource[0].notes.map(note => note.text), [
    `${day} ${clock(10)} 部分剔除`, `${day} ${clock(8)}~${clock(9)} 保留`,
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
    ['AI 建议', [`${clock(8)}~${clock(9)} 部分剔除`, `${clock(9)}~${clock(10)} 部分剔除`]],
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
  // 主行自带的同族伴随曲线（NO 行的 NO2）在互证合并时保留
  const withFamily = { code: 'NO', unit: 'μg/m³', companions: [{ code: 'NO2', family: true }] }
  assert.deepEqual(faultLayout([withFamily], [peer], band, { peers: true, band: true }),
    [{ ...withFamily, band, companions: [{ code: 'NO2', family: true }, peer] }])
  assert.deepEqual(faultLayout([], [peer]), [])
})

// 气象组合行：风速+风向箭头一组（风向带 arrow 标记），温度/湿度/大气压一组。温湿压三条曲线
// 各用一种颜色、各占一根纵轴（湿度 ownAxis 另成左轴、气压虚线走右轴）：量程小的温度
// 不再被 0~100% 的湿度共轴压成贴底的平线，曲线、图例与纵轴刻度同色
test('faultWeatherTracks：气象按组合进时间线', () => {
  const weather = { rows: [8, 9].map(hour => ({ timePoint: time(hour), windSpeed: 3.2, windDirection: 225, temperature: 18, humidity: 64, pressure: 1013 })) }
  const range = { start: toTime(time(6)), end: toTime(time(20)) }
  const tracks = faultWeatherTracks(weather, range)
  assert.deepEqual(tracks.map(track => [track.id, track.label, track.unit]), [['wind', '风速与风向', 'm/s'], ['climate', '温湿压', '°C']])
  assert.deepEqual(tracks[0].companions.map(peer => [peer.label, peer.arrow]), [['风向', true]])
  const climate = tracks[1]
  // 行首标题是组合名：主曲线自己的名称（温度）由图组件像伴随曲线一样列进图例
  assert.equal(climate.name, '温度')
  assert.deepEqual([climate, ...climate.companions].map(track => [track.name || track.label, track.unit, track.color, track.axisColor]), [
    ['温度', '°C', '#c2563a', '#c2563a'], ['湿度', '%', '#2a8ac4', '#2a8ac4'], ['大气压', 'hPa', '#8064c8', '#8064c8'],
  ])
  assert.deepEqual(climate.companions.map(peer => [peer.label, peer.ownAxis, peer.dashed, peer.shareAxis]),
    [['湿度', true, undefined, undefined], ['大气压', undefined, true, undefined]])
  // 缺风数据时只有温湿压组；组里缺温度时湿度当主曲线；缺整组数据返回空
  const noWind = faultWeatherTracks({ rows: [{ timePoint: time(8), temperature: 18 }] }, range)
  assert.deepEqual(noWind.map(track => track.id), ['climate'])
  assert.deepEqual(faultWeatherTracks({ rows: [{ timePoint: time(8) }] }, range), [])
  const humidMain = faultWeatherTracks({ rows: [{ timePoint: time(8), humidity: 70, pressure: 1013 }] }, range)[0]
  assert.equal(humidMain.name, '湿度')
  assert.deepEqual(humidMain.companions.map(peer => [peer.label, peer.dashed]), [['大气压', true]])
})

// 节点分类图标：不点开浮窗也能认出节点类型
test('faultNodeIcon：按节点类型给图标', () => {
  assert.equal(faultNodeIcon({ id: 'chain:fault:1' }).kind, 'fault')
  assert.equal(faultNodeIcon({ id: 'chain:fix_start:1' }).kind, 'fix-start')
  assert.equal(faultNodeIcon({ id: 'chain:fix_end:1' }).kind, 'fix-end')
  assert.equal(faultNodeIcon({ id: 'chain:recovered:1' }).kind, 'recovered')
  assert.equal(faultNodeIcon({ id: 'created', title: '工单创建' }).kind, 'created')
  assert.equal(faultNodeIcon({ id: 'closed', title: '平台办结' }).kind, 'closed')
  assert.equal(faultNodeIcon({ id: 'process:1', title: '故障处理' }).kind, 'fix')
  assert.equal(faultNodeIcon({ id: 'process:2', title: '运维单位复核' }).kind, 'retest')
  assert.equal(faultNodeIcon({ id: 'qc:1', kind: 'qc', outcome: 'fail' }).kind, 'qc-fail')
  assert.equal(faultNodeIcon({ id: 'alarm:1', kind: 'alarm' }).kind, 'alarm')
  assert.equal(faultNodeIcon({ id: 'door:1', kind: 'door' }).kind, 'door')
  assert.equal(faultNodeIcon({ id: 'video:1', kind: 'video' }).kind, 'video')
})

// 时间滑条的默认聚焦视野：故障开始→数据恢复（合成节点），留边距、钳制全程；没有合成节点不聚焦
test('faultFocusWindow：默认聚焦故障开始→数据恢复', () => {
  const range = { start: toTime(time(6)), end: toTime(time(20)) }
  const nodes = [
    { id: `chain:fault:${toTime('2026-12-04T08:20:00+08:00')}`, at: toTime('2026-12-04T08:20:00+08:00') },
    { id: `chain:recovered:${toTime('2026-12-04T11:30:00+08:00')}`, at: toTime('2026-12-04T11:30:00+08:00') },
  ]
  // 跨度 3h10m，边距取 max(1h, 12%) = 1h
  assert.deepEqual(faultFocusWindow(nodes, range), {
    start: toTime('2026-12-04T07:20:00+08:00'), end: toTime('2026-12-04T12:30:00+08:00'),
  })
  assert.equal(faultFocusWindow([], range), null)
  assert.equal(faultFocusWindow(nodes, null), null)
  // 小窗口下边距被钳制：退化为全程
  assert.deepEqual(faultFocusWindow(nodes, { start: toTime(time(8)), end: toTime(time(12)) }),
    { start: toTime(time(8)), end: toTime(time(12)) })
  // 没有明确故障开始（如质控跨度不合格单）：从第一个不合格质控节点开始，终点取全程末
  const fail = { id: 'qc:0', kind: 'qc', outcome: 'fail', core: true, tone: 'fail', at: toTime(time(12)) }
  const noFault = faultFocusWindow([], { start: toTime(time(6)), end: toTime(time(20)) }, [fail])
  assert.deepEqual(noFault, { start: toTime(time(11)), end: toTime(time(20)) })
  // 既无故障开始也无不合格节点：不聚焦，显示全程
  assert.equal(faultFocusWindow([], { start: toTime(time(6)), end: toTime(time(20)) }, []), null)
})

// AI 梳理挂到事件节点：LLM 结构化「事件脉络」按 key 确定性挂载（主路径）；存量包只认步骤类字段名，
// 同类节点多个时用值内时间消歧，分不清、认不出的进 rest
test('门禁与安防告警是默认显示的关键证据节点，携带人员姓名与抓拍图片信息', () => {
  const door = faultDoorNodes({ list: [
    { eventId: 'd1', eventTime: '2026-12-04 09:05:00', personName: '王五', direction: '入', doorName: '站房门', eventName: '合法卡比对通过' },
    { PersonName: '赵六', EventTime: '2026-12-04 09:10:00', DoorName: '站房门', EventName: '按钮开门' },
    { eventTime: '', personName: '无时间' },
  ] })
  assert.deepEqual(door.map(node => [node.id, node.kind, node.title, node.doorName, node.eventType, node.core]), [
    ['door:d1', 'door', '王五 入', '站房门', '合法卡比对通过', true],
    ['door:1', 'door', '赵六 按钮开门', '站房门', '按钮开门', true],
  ])
  assert.equal(door[0].personName, '王五')
  const videoRows = [
    { alarm_id: 101, event_type: 'FaceStrange', event_type_label: '人脸抓拍告警', captured_at: '2026-12-04 09:06:00',
      camera_name: '站房门人脸抓拍摄像机', camera_index_code: 'cam1', image_available: true,
      image_path: 'backend/registry/video_media/101.jpg', process_result: '运维人员', process_user_name: '张三' },
    { id: 102, event_type: 'BehavioralAnalysis', captured_at: '2026-12-04 09:20:00', image_available: false },
    { event_type: 'FaceStrange', captured_at: '' },
  ]
  const video = faultVideoNodes(videoRows)
  assert.equal(video.length, 2)
  assert.equal(video[0].id, 'video:101')
  assert.equal(video[0].kind, 'video')
  assert.equal(video[0].core, true)
  assert.match(video[0].title, /人脸抓拍告警 · 站房门人脸抓拍摄像机/)
  assert.equal(video[0].alarmId, 101)
  assert.equal(video[0].imageAvailable, true)
  assert.equal(video[0].imagePath, 'backend/registry/video_media/101.jpg')
  assert.equal(video[1].title, 'BehavioralAnalysis')
  assert.equal(video[1].imageAvailable, false)
  // 并入事件流后与其他节点一起按时间排序
  const events = faultReviewEvents([], {}, [], { door: { list: [{ eventTime: '2026-12-04 09:05:00', personName: '王五' }] }, video: videoRows })
  assert.deepEqual(events.map(node => node.kind), ['door', 'video', 'video'])
})

test('faultNarrativeByNode：结构化事件脉络按 key 挂载，存量兜底宁缺毋错', () => {
  const workOrder = { order: { createTime: time(8) }, details: [
    { processTimeStr: time(10), processStepName: '现场维修' },
    { processTimeStr: time(11), processStepName: '恢复复测' },
  ] }
  const events = faultReviewEvents(buildTimelineNodes({ workOrder }), workOrder)
  // 结构化事件脉络：工单记录里有的节点按时刻合并挂载；故障开始/运维填报开始/数据恢复是监测数据
  // 或记录开始时刻，工单记录里没有，按给定时刻合成新节点（与曲线同一横轴）
  const chain = faultNarrativeByNode([
    { title: '工单信息', fields: [
      { key: 'work_order_no', label: '工单号', value: 'FA1' },
      { key: 'sop_id', label: '审核 SOP', value: 'SOP-02' },
    ] },
    { title: '事件脉络', fields: [
      { key: 'event_fault@2026-12-04T04:00:00+08:00', label: '故障开始', value: '04 时起小时值异常。' },
      { key: `event_created@${time(8)}`, label: '工单创建', value: 'PM2.5 凌晨 4 时起异常高值，省中心建单。' },
      { key: 'event_fix_start@2026-12-04T09:30:00+08:00', label: '运维填报开始', value: '09:30 进场检查。' },
      { key: `event_fix_end@${time(10)}`, label: '运维填报结束', value: '更换采样管路，10:30 完成现场维修。' },
      { key: 'event_recovered@2026-12-04T11:30:00+08:00', label: '数据恢复', value: '11:30 起小时值回归常态。' },
      { key: 'event_retest', label: '恢复复核', value: '复测合格，数据回稳。' },
      { key: `event_closed@${time(13)}`, label: '平台办结', value: '复核通过后办结。' },
    ] },
    { title: '故障事实', fields: [{ label: '异常表现', value: 'PM2.5 自 04 时起升高。' }] },
  ], events)
  assert.equal(chain.structured, true)
  const chainId = (stage, iso) => `chain:${stage}:${toTime(iso)}`
  assert.deepEqual(Object.keys(chain.byNode).sort(), [
    chainId('closed', '2026-12-04T13:00:00+08:00'), chainId('fault', '2026-12-04T04:00:00+08:00'),
    chainId('fix_start', '2026-12-04T09:30:00+08:00'), chainId('recovered', '2026-12-04T11:30:00+08:00'),
    'created', 'process:0', 'process:1',
  ])
  // 合成的脉络节点：标题取节点名，带时刻，默认显示
  assert.deepEqual(chain.nodes.map(node => [node.id, node.title]), [
    [chainId('fault', '2026-12-04T04:00:00+08:00'), '故障开始'],
    [chainId('fix_start', '2026-12-04T09:30:00+08:00'), '运维填报开始'],
    [chainId('recovered', '2026-12-04T11:30:00+08:00'), '数据恢复'],
    [chainId('closed', '2026-12-04T13:00:00+08:00'), '省中心审核'],
  ])
  assert.equal(chain.byNode.created.text, 'PM2.5 凌晨 4 时起异常高值，省中心建单。')
  // 运维填报结束与现场维修记录同一时刻 → 合并到记录节点；复核无时间 → 唯一候选挂载
  assert.equal(chain.byNode['process:0'].text, '更换采样管路，10:30 完成现场维修。')
  assert.equal(chain.byNode['process:1'].text, '复测合格，数据回稳。')
  assert.deepEqual(chain.rest, [
    { title: '故障事实', fields: [{ label: '异常表现', value: 'PM2.5 自 04 时起升高。' }] },
  ])

  // 旧语法（event_fix）兼容：在同类节点之间按 key 里的时间取容差内最近的
  const pinned = faultNarrativeByNode([{ title: '事件脉络', fields: [
    { key: 'event_fix@2026-12-04T10:18:00+08:00', label: '故障处理', value: '更换采样泵。' },
  ] }], faultReviewEvents(buildTimelineNodes({ workOrder: {
    order: { createTime: time(8) }, details: [
      { processTimeStr: time(10), processStepName: '现场维修' },
      { processTimeStr: '2026-12-04T10:20:00+08:00', processStepName: '故障处理' },
    ],
  } }), { order: { createTime: time(8) }, details: [
    { processTimeStr: time(10), processStepName: '现场维修' },
    { processTimeStr: '2026-12-04T10:20:00+08:00', processStepName: '故障处理' },
  ] }))
  assert.deepEqual(Object.keys(pinned.byNode), ['process:1'])

  // 同一刻并存 core 固定节点与非 core 流转记录（真实包的 工单创建+创建工单，createTime 带毫秒）：
  // 同时刻合并优先 core——挂到默认显示的节点上，解读才看得见
  const dupOrder = { order: { createTime: '2026-12-04T08:00:00.803+08:00' }, details: [
    { processTimeStr: time(8), processStepName: '创建工单' },
    { processTimeStr: time(10), processStepName: '故障处理' },
  ] }
  const dupEvents = faultReviewEvents(buildTimelineNodes({ workOrder: dupOrder }), dupOrder)
  assert.ok(dupEvents.some(node => node.id === 'created'))
  const dupCreated = faultNarrativeByNode([{ title: '事件脉络', fields: [
    { key: `event_created@${time(8)}`, label: '工单创建', value: '建单。' },
  ] }], dupEvents)
  assert.deepEqual(Object.keys(dupCreated.byNode), ['created'])

  // 存量包（没有事件脉络节）：字段名认出步骤、该步只有一个节点就挂；节标题单讲这一步时才外推到
  // 认不出的字段名。数据处置类结论、复合标题下的设备状态、身份字段都不挂
  const legacy = faultNarrativeByNode([
    { title: '工单信息', fields: [
      { key: 'work_order_no', label: '工单号', value: 'FA1' },
      { label: '创建时间', value: '建单2026-12-04 08:03（李四）；运维单位复核2026-12-04 11:05' },
      { label: '工单标题', value: 'PM2.5 凌晨 4 时出异常高值' },
      { label: '工单状态', value: '已办结' },
    ] },
    { title: '处置与恢复', fields: [
      { label: '处置方式', value: '更换采样管路，10:05 完成现场维修。' },
      { label: '数据处置', value: '10:00~11:00 小时数据部分剔除' },
      { label: '设备状态', value: '运行正常' },
    ] },
    { title: '处置', fields: [
      { label: '附件证据', value: '现场照片 3 张。' },
      { label: '标识情况', value: '小时数据带标识。' },
    ] },
    { title: '数据影响核定', fields: [{ label: '小时数据', value: '9~11 时剔除，与曲线一致' }] },
  ], events)
  assert.equal(legacy.structured, false)
  assert.deepEqual(legacy.byNode, {
    created: { title: '工单创建', text: '创建时间：建单2026-12-04 08:03（李四）；运维单位复核2026-12-04 11:05\n工单标题：PM2.5 凌晨 4 时出异常高值' },
    'process:0': { title: '现场维修', text: '处置方式：更换采样管路，10:05 完成现场维修。\n附件证据：现场照片 3 张。' },
  })
  assert.deepEqual(legacy.rest.map(section => [section.title, section.fields.map(field => field.label)]), [
    ['工单信息', ['工单状态']], ['处置与恢复', ['数据处置', '设备状态']], ['处置', ['标识情况']], ['数据影响核定', ['小时数据']],
  ])

  // 同类节点有两个：值内时间贴得上且明显更靠近其中一个才挂；夹在中间分不清、没有时间的都不硬挂
  const twice = { order: { createTime: time(8) }, details: [
    { processTimeStr: time(10), processStepName: '现场维修' },
    { processTimeStr: '2026-12-04T10:20:00+08:00', processStepName: '故障处理' },
  ] }
  const twiceNodes = faultReviewEvents(buildTimelineNodes({ workOrder: twice }), twice)
  const split = faultNarrativeByNode([{ title: '处置经过', fields: [
    { label: '处置动作', value: '10:10 到场处置。' },
    { label: '处置记录', value: '10:22 更换采样泵。' },
    { label: '处置说明', value: '现场更换采样管路。' },
  ] }], twiceNodes)
  assert.deepEqual(Object.keys(split.byNode), ['process:1'])
  assert.equal(split.byNode['process:1'].text, '处置记录：10:22 更换采样泵。')
  assert.deepEqual(split.rest[0].fields.map(field => field.label), ['处置动作', '处置说明'])
  // 同类节点跨天：没有日期的裸时钟说不清是哪天；跟在带日期时间后面的归到那一天，不按节点日期解释
  //（真实包里"09-16 08:55 起恢复…09:00 为 1.03"曾因 09:00 巧合挂到别的日期的节点上）
  const cross = { order: { createTime: time(8) }, details: [
    { processTimeStr: time(10), processStepName: '现场维修' },
    { processTimeStr: '2026-12-06T10:20:00+08:00', processStepName: '故障处理' },
  ] }
  const crossNodes = faultReviewEvents(buildTimelineNodes({ workOrder: cross }), cross)
  const far = faultNarrativeByNode([{ title: '处置经过', fields: [
    { label: '处置记录', value: '2026-12-01 08:55 起恢复；小时值 09:00 为 1.0' },
    { label: '处置动作', value: '10:22 更换采样泵。' },
    { label: '处置说明', value: '2026-12-06 10:22 更换采样泵。' },
  ] }], crossNodes)
  assert.deepEqual(Object.keys(far.byNode), ['process:1'])
  assert.equal(far.byNode['process:1'].text, '处置说明：2026-12-06 10:22 更换采样泵。')
  assert.deepEqual(far.rest[0].fields.map(field => field.label), ['处置记录', '处置动作'])
  // 只有月日的写法（"12-04 10:00、18:00"）同样是带日期的：两次处置各贴一个节点时说明讲的是两步，不硬挂；
  // 只贴得上后一次的才挂到后一次
  const pair = { order: { createTime: time(8) }, details: [
    { processTimeStr: time(10), processStepName: '现场维修' },
    { processTimeStr: '2026-12-04T18:00:00+08:00', processStepName: '故障处理' },
  ] }
  const pairNodes = faultReviewEvents(buildTimelineNodes({ workOrder: pair }), pair)
  const both = faultNarrativeByNode([{ title: '处置经过', fields: [
    { label: '处置动作', value: '进站检查（处置记录 12-04 10:00、18:00 两次提交）。' },
    { label: '处置记录', value: '18:02 补传照片。' },
  ] }], pairNodes)
  assert.deepEqual(Object.keys(both.byNode), ['process:1'])
  assert.equal(both.byNode['process:1'].text, '处置记录：18:02 补传照片。')
  assert.deepEqual(both.rest[0].fields.map(field => field.label), ['处置动作'])
})

test('合并组领头图标：故障开始、数据恢复、安防告警、门禁优先于工单流转与质控/告警线索', () => {
  const day = { start: toTime(time(0)), end: toTime('2026-12-04T23:59:59+08:00') }
  // 一整天画在 700px 上，30px 约一小时：09:00~09:06 的节点并成一簇
  const at = minute => toTime(`2026-12-04T09:${String(minute).padStart(2, '0')}:00+08:00`)
  const qcFail = { id: 'qc:0', kind: 'qc', outcome: 'fail', tone: 'fail', title: 'O3_跨度检查', at: at(0) }
  const alarm = { id: 'alarm:0', kind: 'alarm', title: '电源告警', at: at(0) }
  const created = { id: 'created', kind: 'process', title: '创建工单', at: at(1) }
  const fix = { id: 'process:0', kind: 'process', title: '现场维修', at: at(2) }
  const retest = { id: 'process:1', kind: 'process', title: '运维单位复核', at: at(3) }
  const door = { id: 'door:1', kind: 'door', title: '王五 入', at: at(4) }
  const video = { id: 'video:1', kind: 'video', title: '人脸抓拍告警', at: at(5) }
  const fault = { id: `chain:fault:${at(6)}`, title: '故障开始', at: at(6) }
  const recovered = { id: `chain:recovered:${at(7)}`, title: '数据恢复', at: at(7) }
  const leadOf = nodes => faultEventGroups(nodes, day, 700).map(group => [faultNodeIcon(group.lead).kind, group.at])

  // 同一簇里什么都有：领头是故障开始，时刻跟着它走；成员一个不少
  const all = [qcFail, alarm, created, fix, retest, door, video, fault, recovered]
  const [group] = faultEventGroups(all, day, 700)
  assert.deepEqual([faultNodeIcon(group.lead).kind, group.at, group.id], ['fault', fault.at, qcFail.id])
  assert.deepEqual(group.nodes.map(node => node.id), all.map(node => node.id))

  // 依次回退：数据恢复 → 安防告警 → 门禁 → 工单流转里最早的
  assert.deepEqual(leadOf([qcFail, alarm, created, fix, retest, door, video, recovered]), [['recovered', recovered.at]])
  assert.deepEqual(leadOf([qcFail, created, fix, retest, door, video]), [['video', video.at]])
  assert.deepEqual(leadOf([qcFail, created, fix, retest, door]), [['door', door.at]])
  assert.deepEqual(leadOf([qcFail, created, fix]), [['created', created.at]])
  // 工单流转的几个节点同级：运维填报与运维单位复核同簇取最早的
  assert.deepEqual(leadOf([qcFail, fix, retest]), [['fix', fix.at]])

  // 只有线索类节点：仍是不合格优先，否则取最早的
  assert.deepEqual(leadOf([alarm, qcFail]), [['qc-fail', qcFail.at]])
  assert.deepEqual(leadOf([alarm, { ...qcFail, id: 'qc:1', outcome: 'pass', tone: 'pass', at: at(2) }]),
    [['alarm', alarm.at]])

  // 相隔够远的节点仍是两簇，各画各的图标
  const late = { ...door, id: 'door:2', at: toTime('2026-12-04T10:30:00+08:00') }
  assert.deepEqual(leadOf([qcFail, fault, late]), [['fault', fault.at], ['door', late.at]])
})

test('事件带标记：簇里的关键节点按类型摊开、上下错行，线索留成簇标记', () => {
  const day = { start: toTime(time(0)), end: toTime('2026-12-04T23:59:59+08:00') }
  // 一整天画在 700px 上：09:00~09:09 的节点并成一簇
  const at = minute => toTime(`2026-12-04T09:${String(minute).padStart(2, '0')}:00+08:00`)
  const node = (id, title, minute, extra = {}) => ({ id, title, kind: 'process', at: at(minute), ...extra })
  const qcFail = node('qc:0', 'O3_跨度检查', 0, { kind: 'qc', outcome: 'fail', tone: 'fail' })
  const alarm = node('alarm:0', '电源告警', 0, { kind: 'alarm' })
  const created = node('created', '创建工单', 1)
  const fix = node('process:0', '现场维修', 2)
  const doors = [node('door:1', '王五 入', 3, { kind: 'door' }), node('door:2', '王五 出', 4, { kind: 'door' })]
  const videos = [5, 6, 7].map(minute => node(`video:${minute}`, '人脸抓拍告警', minute, { kind: 'video' }))
  const fault = { id: `chain:fault:${at(8)}`, title: '故障开始', at: at(8) }
  const recovered = { id: `chain:recovered:${at(9)}`, title: '数据恢复', at: at(9) }
  const shape = markers => markers.list.map(marker => [faultNodeIcon(marker.lead).kind, marker.nodes.length, marker.row])

  // 一簇里什么都有：关键节点按类型各出一个标记（门禁×2、安防×3 各并成一个），质控和告警留成簇标记。
  // 故障开始落在轴线；数据恢复（数据）在上方，安防/门禁/创建工单（人在现场与处置）在下方；
  // 下方 3 行放满后运维填报借到上方，线索簇再用上方第 3 行
  const spread = faultEventMarkers([qcFail, alarm, created, fix, ...doors, ...videos, fault, recovered], day, 700)
  assert.deepEqual(shape(spread), [
    ['qc-fail', 2, -3], ['created', 1, 3], ['fix', 1, -2], ['door', 2, 2], ['video', 3, 1], ['fault', 1, 0], ['recovered', 1, -1],
  ])
  assert.deepEqual([spread.above, spread.below], [3, 3])
  // 标记的时刻取领头节点；同类合并的关键标记 id 带类型，单个节点沿用节点 id，多节点的簇标记带 rest: 前缀
  assert.deepEqual(spread.list.map(marker => [marker.id, marker.at]), [
    ['rest:qc:0', at(0)], ['created', at(1)], ['process:0', at(2)], ['key:door:qc:0', at(3)],
    ['key:video:qc:0', at(5)], [`chain:fault:${at(8)}`, at(8)], [`chain:recovered:${at(9)}`, at(9)],
  ])

  // 只有线索的簇仍是一个簇标记；单个节点自成一簇时落在轴线，上下不占行
  const plain = faultEventMarkers([qcFail, alarm, { ...fault, at: toTime('2026-12-04T12:00:00+08:00') }], day, 700)
  assert.deepEqual(shape(plain), [['qc-fail', 2, 0], ['fault', 1, 0]])
  assert.deepEqual([plain.above, plain.below], [0, 0])

  // 相邻两簇（隔 65 分钟，约 31px）的带条数标记在同一行会压到：后一簇错到自己一侧的下一行
  const near = faultEventMarkers([
    { ...qcFail, at: toTime('2026-12-04T10:00:00+08:00') }, { ...alarm, at: toTime('2026-12-04T10:00:00+08:00') },
    { ...qcFail, id: 'qc:1', at: toTime('2026-12-04T11:05:00+08:00') }, { ...alarm, id: 'alarm:1', at: toTime('2026-12-04T11:05:00+08:00') },
  ], day, 700)
  assert.deepEqual(shape(near), [['qc-fail', 2, 0], ['qc-fail', 2, -1]])
})

test('layoutCallouts：同簇同侧的关键节点按行排开，里侧让开连线通道、最外一行正对标记', () => {
  const day = { start: toTime(time(0)), end: toTime('2026-12-04T23:59:59+08:00') }
  const at = minute => toTime(`2026-12-04T09:${String(minute).padStart(2, '0')}:00+08:00`)
  const item = (id, minute, extra) => ({ id, at: at(minute), width: 200, height: 60, ...extra })
  // 同一簇：下方两个关键节点（标记在第 1、2 行）、上方一个落在轴线的节点
  const near = item('near', 1, { row: 1, side: 'below', cluster: 'c' })
  const far = item('far', 2, { row: 2, side: 'below', cluster: 'c' })
  const above = item('above', 0, { row: 0, side: 'above', cluster: 'c', height: 62 })
  const layout = layoutCallouts([above, near, far], { range: day, width: 700, aboveRows: 0, belowRows: 2 })
  const byId = Object.fromEntries(layout.list.map(entry => [entry.id, entry]))
  // 上下各用的行数；轴线上方留出 10px 间隔 + 第 1 行浮窗的高度
  assert.deepEqual([layout.above, layout.below, layout.axisTop], [1, 1, 72])
  assert.equal(layout.height, 72 + 20 + 2 * 22 + 10 + 60)
  // 同一侧能在同一层横向错开时，不额外增加一行
  assert.deepEqual([byId.near.lane, byId.far.lane, byId.above.lane], [1, 1, 1])
  // 同层两张卡片互不重叠，连线都落在自己卡片近端、不穿过另一张卡片
  assert.ok(byId.near.left + 200 <= byId.far.left || byId.far.left + 200 <= byId.near.left)
  for (const entry of [byId.near, byId.far]) {
    assert.ok(entry.toX >= entry.left && entry.toX <= entry.left + 200)
    for (const other of [byId.near, byId.far]) {
      if (other === entry || other.lane === entry.lane) continue
      assert.ok(entry.fromX < other.left || entry.fromX > other.left + 200)
    }
  }
  // 连线从标记的外沿出发：第 2 行标记的底边、轴线那一行的上沿
  assert.deepEqual([byId.near.fromY, byId.far.fromY, byId.above.fromY], [72 + 22 + 20, 72 + 44 + 20, 72])
  assert.deepEqual([byId.above.top, byId.above.toY], [0, 62])

  // 没有浮窗时只给标记带的高度与轴线位置
  const bare = layoutCallouts([], { range: day, width: 700, aboveRows: 1, belowRows: 2 })
  assert.deepEqual([bare.list, bare.axisTop, bare.height], [[], 22, 22 + 20 + 44])

  // 靠近右端的浮窗整体留在绘图区内
  const edge = layoutCallouts([item('edge', 0, { row: 0, side: 'above', cluster: 'e', at: toTime('2026-12-04T23:50:00+08:00') })],
    { range: day, width: 700 })
  assert.equal(edge.list[0].left + edge.list[0].width, 700)

  // 同一侧五个关键节点：四行放满后多出的那个也不压到同一行的其他浮窗上
  const many = layoutCallouts([1, 2, 3, 4, 5].map(index => item(`n${index}`, index, { row: index, side: 'below', cluster: 'm' })),
    { range: day, width: 700, belowRows: 5 })
  assert.equal(many.list.length, 5)
  for (const [first, second] of many.list.flatMap((entry, index) => many.list.slice(index + 1).map(other => [entry, other]))) {
    if (first.lane === second.lane) assert.ok(first.left + first.width <= second.left || second.left + second.width <= first.left)
  }
  // 空档只够每行安全放下一个浮窗：四个都上下叠放，第五个放不下就不出浮窗（不硬塞），列进 dropped；标记仍在
  const narrow = layoutCallouts([1, 2, 3, 4, 5].map(index => item(`n${index}`, index, { row: index, side: 'below', cluster: 'm' })),
    { range: day, width: 450, belowRows: 5 })
  assert.deepEqual([narrow.list.length, narrow.below, narrow.dropped], [4, 4, ['n5']])
  // 上下叠放共用一条竖线：后三张都正对自己（同一列）的标记，不折线绕行
  assert.ok(narrow.list.every(entry => !entry.cross && entry.points.length === 2 && Math.abs(entry.points[0][0] - entry.points[1][0]) < 0.01))
  assert.deepEqual(lineThroughForeignCards(layout), [])
  assert.deepEqual(lineThroughForeignCards(many), [])
  assert.deepEqual(lineThroughForeignCards(narrow), [])
})

test('layoutCallouts：别的列挡住标记时从卡片间隙穿行到外层，仍不压任何卡片', () => {
  const day = { start: toTime(time(0)), end: toTime('2026-12-04T23:59:59+08:00') }
  const at = minute => toTime(`2026-12-04T09:${String(minute).padStart(2, '0')}:00+08:00`)
  const item = (id, minute, extra) => ({ id, at: at(minute), width: 200, height: 60, ...extra })
  // 两个簇的标记相距不到一张卡片宽：后一簇（B）最里层的位置被前一簇（A）的卡片占住，标记也被盖住，
  // 只能到外层、连线从 A 两张卡片之间的空隙穿过去（cross 记下穿越点，points 是折线）
  const layout = layoutCallouts([
    item('a1', 10, { row: 1, side: 'below', cluster: 'A' }), item('a2', 10, { row: 2, side: 'below', cluster: 'A' }),
    item('b1', 40, { row: 1, side: 'below', cluster: 'B' }),
  ], { range: day, width: 700, belowRows: 2 })
  assert.deepEqual(layout.list.map(entry => entry.lane), [1, 1, 2])
  const b1 = layout.list.find(entry => entry.id === 'b1')
  assert.ok(typeof b1.cross?.[1] === 'number' && b1.points.length === 4)
  // 穿越点落在 A 两张卡片的空隙里
  const [a1, a2] = layout.list.filter(entry => entry.id.startsWith('a'))
  assert.ok(b1.cross[1] > a1.left + a1.width && b1.cross[1] < a2.left)
  assert.deepEqual(lineThroughForeignCards(layout), [])
})

test('foldNodes / faultPopupItems：成串的抓拍折成一组，单条抓拍、悬停与其余节点保持逐条', () => {
  const video = id => ({ id: `video:${id}`, kind: 'video' })
  const door = { id: 'door:1', kind: 'door' }
  const items = faultPopupItems([video(1), door, video(2)], true)
  assert.deepEqual(items.map(entry => [entry.kind, entry.key]), [['videoGroup', 'videos:video:1'], ['node', 'door:1']])
  assert.deepEqual(items[0].nodes.map(node => node.id), ['video:1', 'video:2'])
  assert.deepEqual(faultPopupItems([video(1), door, video(2)], false).map(entry => entry.key), ['video:1', 'door:1', 'video:2'])
  assert.deepEqual(faultPopupItems([video(1), door], true).map(entry => entry.kind), ['node', 'node'])
  // 分组键形如「前缀:类型」，类型可含冒号
  const typed = foldNodes([{ id: 'a', kind: 'alarm', type: 'x:y' }, { id: 'b', kind: 'alarm', type: 'x:y' }], node => `alarm:${node.type}`)
  assert.deepEqual(typed.map(entry => [entry.kind, entry.type, entry.key]), [['alarmGroup', 'x:y', 'alarms:x:y:a']])
})

test('faultEventCallouts：关键标记各出一条浮窗（AI 解读、备注、条数与首条抓拍），线索簇不出浮窗', () => {
  const day = { start: toTime(time(0)), end: toTime('2026-12-04T23:59:59+08:00') }
  const at = minute => toTime(`2026-12-04T09:${String(minute).padStart(2, '0')}:00+08:00`)
  const fault = { id: `chain:fault:${at(0)}`, title: '故障开始', at: at(0) }
  const videos = [1, 2].map(minute => ({
    id: `video:${minute}`, kind: 'video', at: at(minute), title: '人脸抓拍告警 · 站房内', eventTypeLabel: '人脸抓拍告警',
    cameraName: '站房内', imageAvailable: minute === 1, alarmId: minute,
  }))
  const door = { id: 'door:1', kind: 'door', at: at(3), title: '王五 入', doorName: '站房门', eventType: '正常' }
  const qcFail = { id: 'qc:0', kind: 'qc', outcome: 'fail', tone: 'fail', at: at(4), title: 'PM2.5 演示核查' }
  const fix = { id: 'process:0', kind: 'process', title: '现场维修', at: at(5), remark: '更换采样泵' }
  const markers = faultEventMarkers([fault, ...videos, door, qcFail, fix], day, 700)
  const callouts = faultEventCallouts(markers, day, 700, { [fault.id]: { title: '故障开始', text: '仪器进液故障，数据异常波动。' } })
  const byKind = Object.fromEntries(callouts.list.map(entry => [entry.kind, entry]))
  // 质控不合格是线索类，留成簇标记、不出浮窗
  assert.deepEqual(callouts.list.map(entry => entry.kind).sort(), ['door', 'fault', 'fix', 'video'])
  assert.equal(byKind.fault.text, '仪器进液故障，数据异常波动。')
  assert.equal(byKind.fix.text, '更换采样泵')
  assert.equal(byKind.fix.title, '现场维修')
  // 成串的抓拍并成一条：条数 + 首条的抓拍图；单条门禁只给门，事件类型留在弹窗里
  assert.deepEqual([byKind.video.count, byKind.video.image?.id, byKind.video.text], [2, 'video:1', '点开看全部抓拍'])
  assert.deepEqual([byKind.door.count, byKind.door.text, byKind.door.title], [1, '站房门', '王五 入'])
  // 平台只给事件类型代码时，浮窗标题不再拖着一串代码
  assert.equal(doorCalloutTitle({ title: '王五 acs.eventType.successCard', eventType: 'acs.eventType.successCard' }), '王五')
  assert.equal(doorCalloutTitle({ title: '门禁记录 acs.eventType.successCard', eventType: 'acs.eventType.successCard' }), '门禁记录')
  assert.equal(recordCalloutText('door', { doorName: '', eventType: 'acs.eventType.successCard' }, 1), 'acs.eventType.successCard')
  // 带图的浮窗比纯文字的高，尺寸与条数进布局
  assert.ok(byKind.video.height > byKind.door.height)
  // 浮窗都排在标记带的外侧
  for (const entry of callouts.list) {
    if (entry.side === 'below') assert.ok(entry.top >= callouts.axisTop + 20 + markers.below * 22)
    else assert.ok(entry.top + entry.height <= callouts.axisTop - markers.above * 22)
  }
  assert.equal(faultDisplayTitle({ id: 'created', title: '工单创建', kind: 'process' }), '创建工单')
  assert.equal(faultDisplayTitle({ id: 'process:1', title: '故障处理-维修', kind: 'process' }), '运维填报')
})
