import assert from 'node:assert/strict'
import test from 'node:test'
import {
  OPERATION_ACTION_LABELS, buildSmartEventNodes, clueTitle, nearbyHourly,
  operationActionLabel, pollutantMeta, smartEventRange, smartEventSlice,
  smartEventWindow, stationHourly, targetPollutant,
} from './jiangsuSmartEventTimeline.js'

const HOUR = 3600000

const baseEvent = () => ({
  event_id: 'alarm:1',
  event_start_time: '2026-12-07T11:00:00',
  event_end_time: '2026-12-07T12:00:00',
  latest_occurrence_time: '2026-12-07T12:00:00',
  alarm_content: '江阴迎阳桥，2026年12月07日 11时 PM2.5小时值1μg/m3，小时值 ＜3μg/m3，且持续2小时',
  clue_tags: [
    { clue_id: '1', tag_name: '监测数据实时报警', tag_object: '江阴迎阳桥，2026年12月07日 11时 PM2.5小时值1μg/m3，小时值 ＜3μg/m3，且持续2小时', tag_source: '子站报警', tag_category: '报警', tag_start_time: '2026-12-07T11:00:00', tag_end_time: '2026-12-07T11:00:00' },
    { clue_id: '2', tag_name: '监测数据实时报警', tag_object: '江阴迎阳桥，2026年12月07日 12时 PM2.5小时值1μg/m3', tag_source: '子站报警', tag_start_time: '2026-12-07T12:00:00', tag_end_time: '2026-12-07T12:00:00' },
  ],
  judgment_history: [
    { round: 1, completed_at: '2026-12-07T12:09:10', final_response: '第一轮结论' },
  ],
  ai_judgment: { round: 2, completed_at: '2026-12-07T13:13:48', final_response: '第二轮结论' },
  operation_records: [
    { operation_id: 'op:1', action: 'dispatch_order', summary: '平台工单已创建', actor: { username: '张三' }, created_at: '2026-12-07T14:00:00+08:00', details: {} },
    { operation_id: 'op:2', action: 'platform_order_sync', summary: '平台工单流转：报警处理', actor: { username: 'system' }, created_at: '2026-12-07T14:10:00+08:00', details: { node: '报警处理' } },
    { operation_id: 'op:3', action: 'unknown_action', summary: '', actor: null, created_at: '' },
  ],
})

test('clueTitle strips the station-and-date prefix from alarm content', () => {
  const row = { type: '监测数据实时报警', content: '江阴迎阳桥，2026年12月07日 11时 PM2.5小时值1μg/m3，小时值 ＜3μg/m3，且持续2小时' }
  assert.equal(clueTitle(row), 'PM2.5小时值1μg/m3，小时值 ＜3μg/m3，且持续2小时')
  assert.equal(clueTitle({ type: '平台告警', content: '' }), '平台告警')
  assert.equal(clueTitle({ type: '', content: '没有时间前缀的内容' }), '没有时间前缀的内容')
})

test('buildSmartEventNodes turns clues, rounds, operations, and package facts into nodes', () => {
  const event = baseEvent()
  const review = { data_impact: [{ start: '2026-12-07T11:00:00', end: '2026-12-07T12:00:00', decision: 'keep', pollutant: 'PM2.5' }] }
  const evidencePackage = {
    sources: {
      qc_history: { data: [{ createTime: '2026-12-07 10:00:00', missionName: '零点跨漂核查', result: '不合格', stationName: '江阴迎阳桥' }] },
      compliance: { data: [{ createTime: '2026-12-07 09:00:00', orderTitle: '站点例行巡检', workingOrderCode: 'WO1', orderStatus: 'Finish', handler: '李四' }] },
      door: { data: { list: [{ eventTime: '2026-12-07 11:30:00', personName: '王五', direction: '入', doorName: '站房门', eventType: '正常' }] } },
      instrument_status: { data: { series: [{ p: 'PM2.5', param: 'sampleFlow', first_t: '2026-12-07T10:00:00', last_t: '2026-12-07T11:00:00', unit: 'L/min' }] } },
    },
  }
  const nodes = buildSmartEventNodes({ event, review, evidencePackage })
  const kinds = {}
  for (const node of nodes) (kinds[node.kind] ||= []).push(node)

  // 线索：两条，系统侧，红色
  assert.equal(kinds.clue.length, 2)
  assert.ok(kinds.clue.every(node => node.side === 'system' && node.tone === 'clue'))
  assert.equal(kinds.clue[0].source, '子站报警')
  assert.match(kinds.clue[0].title, /^PM2\.5小时值/)

  // 研判轮次：历史一轮 + 当前一轮
  assert.equal(kinds.judgment.length, 2)
  assert.equal(kinds.judgment[0].title, '第 1 轮研判')
  assert.equal(kinds.judgment[1].title, '第 2 轮研判')
  assert.equal(kinds.judgment[1].response, '第二轮结论')

  // 质控不合格、仪器状态、数据处置都在系统侧；处置沿用工单审核的 tone 语义
  assert.equal(kinds.qc[0].outcome, 'fail')
  assert.equal(kinds.instrument[0].title, 'PM2.5 · sampleFlow')
  assert.equal(kinds.disposition[0].tone, 'keep')
  assert.ok(['qc', 'instrument', 'disposition', 'clue', 'judgment'].every(kind => kinds[kind].every(node => node.side === 'system')))

  // 人的处置：合规工单、门禁、操作；没有时间的操作不进时间线
  assert.equal(kinds.operation.length, 2)
  assert.equal(kinds.compliance[0].orderCode, 'WO1')
  assert.equal(kinds.door[0].title, '王五 入')
  assert.ok(['operation', 'compliance', 'door'].every(kind => kinds[kind].every(node => node.side === 'people')))

  // 全部节点按时间升序
  const starts = nodes.map(node => node.start)
  assert.deepEqual(starts, [...starts].sort((a, b) => a - b))
})

test('operationActionLabel keeps the shared action labels', () => {
  assert.equal(operationActionLabel('dispatch_order'), '派单处置')
  assert.equal(operationActionLabel('platform_order_sync'), '平台工单流转')
  assert.equal(operationActionLabel('something_else'), 'something_else')
  assert.equal(OPERATION_ACTION_LABELS.event_feedback, '事件反馈')
})

test('smartEventRange covers the event natural day and extends past midnight', () => {
  const dayStart = new Date('2026-12-07T00:00:00').getTime()
  const range = smartEventRange(baseEvent(), buildSmartEventNodes({ event: baseEvent() }))
  assert.equal(range.start, dayStart)
  assert.equal(range.end, dayStart + 24 * HOUR)

  const overnight = { ...baseEvent(), event_start_time: '2026-12-07T23:00:00', event_end_time: '2026-12-08T01:00:00' }
  const late = smartEventRange(overnight, [])
  assert.equal(late.end, new Date('2026-12-08T01:00:00').getTime())

  // 事件时间缺失时退到节点时间跨度
  const fallback = smartEventRange({}, [{ start: dayStart + 3 * HOUR, end: null }])
  assert.ok(fallback.start <= dayStart + 3 * HOUR && fallback.end > dayStart + 3 * HOUR)
})

test('smartEventWindow returns the event start-end span', () => {
  assert.deepEqual(smartEventWindow(baseEvent()), {
    start: new Date('2026-12-07T11:00:00').getTime(),
    end: new Date('2026-12-07T12:00:00').getTime(),
  })
  assert.equal(smartEventWindow({ event_start_time: '2026-12-07T11:00:00' }).end,
    new Date('2026-12-07T11:00:00').getTime())
  assert.equal(smartEventWindow({}), null)
})

test('targetPollutant prefers the collection policy then the alarm content', () => {
  assert.equal(targetPollutant(baseEvent(), { collection_policy: { instrument_target_pollutants: ['CO'] } }).code, 'CO')
  assert.equal(targetPollutant(baseEvent(), null).code, 'PM2.5')
  assert.equal(targetPollutant({ alarm_content: 'NO2超限' }, {}).code, 'NO2')
  assert.equal(targetPollutant({}, {}), null)
  assert.equal(pollutantMeta('co').unit, 'mg/m³')
})

test('hourly series keep missing values and nearby means skip the target station', () => {
  const hourlyRecords = [
    { timePoint: '2026-12-07T11:00:00', pM2_5: 1 },
    { timePoint: '2026-12-07T12:00:00', pM2_5: -99 },
    { timePoint: '2026-12-07T10:00:00', pM2_5: 4 },
  ]
  const station = stationHourly(hourlyRecords, 'pM2_5')
  assert.deepEqual(station.map(point => point.value), [4, 1, null])

  const comparisonRecords = [
    { timePoint: '2026-12-07T11:00:00', stationCode: '3007A', pM2_5: 3 },
    { timePoint: '2026-12-07T11:00:00', stationCode: '3006A', pM2_5: 5 },
    { timePoint: '2026-12-07T11:00:00', stationCode: '3006A', pM2_5: -99 },
    { timePoint: '2026-12-07T11:00:00', stationCode: '3005A', pM2_5: 100 },
    { timePoint: '2026-12-07T12:00:00', stationCode: '3007A', pM2_5: 2 },
  ]
  const nearby = nearbyHourly(comparisonRecords, 'pM2_5', '3005A')
  assert.equal(nearby.length, 2)
  assert.equal(nearby[0].value, 4) // (3 + 5) / 2，目标站 3005A 不参与
  assert.equal(nearby[1].value, 2)
})

test('smartEventSlice reads the target pollutant, nearby mean, and weather at the hour', () => {
  const hourlyRecords = [{ timePoint: '2026-12-07T11:00:00', pM2_5: 1 }]
  const comparisonRecords = [{ timePoint: '2026-12-07T11:00:00', stationCode: '3007A', pM2_5: 3 }]
  const weatherRecords = [{ timePoint: '2026-12-07T11:00:00', temperature: 23, humidity: 66, windSpeed: 3, windDirection: 197, pressure: 1007 }]
  const at = new Date('2026-12-07T11:30:00').getTime()
  const slice = smartEventSlice(at, { hourlyRecords, comparisonRecords, weatherRecords, pollutant: 'pM2_5', targetCode: '3005A' })

  assert.deepEqual(slice.map(item => item.key), ['station', 'nearby', 'weather'])
  assert.equal(slice[0].value, '1 μg/m³')
  assert.equal(slice[1].value, '3 μg/m³（本站 -2）')
  assert.equal(slice[2].secondary, true)
  assert.match(slice[2].value, /风速 3 m\/s/)

  // 缺测与无数据各占一行，不抛错
  const missing = smartEventSlice(at, { hourlyRecords: [{ timePoint: '2026-12-07T11:00:00', pM2_5: -99 }], comparisonRecords: [], weatherRecords: [], pollutant: 'pM2_5', targetCode: '3005A' })
  assert.equal(missing[0].missing, true)
  assert.equal(missing.length, 1)
})
