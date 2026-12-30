import assert from 'node:assert/strict'
import test from 'node:test'
import {
  OPERATION_ACTION_LABELS, SMART_EVENT_NODE_LEGEND, buildSmartEventNodes, clueTitle,
  foldClueNodes, foldPopupNodes, operationActionLabel, pollutantMeta, smartEventCallouts, smartEventChainEvents,
  smartEventEvidenceWindow, smartEventLegend,
  smartEventGroups, smartEventMarkers, smartEventNarrative, smartEventNodeIcon, smartEventRange, smartEventReviewRange,
  smartEventTargetCodes, smartEventTracks, smartEventWindow, targetPollutant,
} from './jiangsuSmartEventTimeline.js'

import { smartEventAlarms, SMART_EVENT_ICON_PATHS } from './jiangsuSmartEventTimeline.js'

test('触发告警按事件编号定位，与白天的异常开始分别保留', () => {
  const event = { event_id: 'alarm:123', event_start_time: '2026-12-17T22:00:00', clue_tags: [
    { clue_id: 'other', tag_start_time: '2026-12-17T23:20:01', tag_category: '合规' },
    { clue_id: '123', tag_start_time: '2026-12-17T22:00:00', tag_name: '仪器状态超上下限报警', tag_object: '参考PMT信号超限' },
  ] }
  const nodes = buildSmartEventNodes({ event })
  const narrative = smartEventNarrative([{ fields: [{ key: 'event_onset@2026-12-17T11:00:00', value: '小时数据带 H' }] }], nodes)
  const chain = smartEventChainEvents(nodes, narrative)
  assert.deepEqual(chain.filter(node => node.trigger).map(node => node.id), ['clue:123'])
  assert.equal(chain.find(node => node.trigger).at, Date.parse(event.event_start_time))
  assert.equal(chain.find(node => node.stage === 'onset').at, Date.parse('2026-12-17T11:00:00'))
})

test('foldClueNodes folds same-type clues into one group at the first appearance', () => {
  const nodes = [
    { id: 'clue:1', kind: 'clue', type: '仪器状态超上下限报警', title: 'A' },
    { id: 'judgment:1', kind: 'judgment', title: '第 1 轮研判' },
    { id: 'clue:2', kind: 'clue', type: '仪器状态超上下限报警', title: 'B' },
    { id: 'clue:3', kind: 'clue', type: '监测数据实时报警', title: 'C' },
    { id: 'clue:4', kind: 'clue', title: '无类型线索' },
    { id: 'clue:5', kind: 'clue', type: '   ', title: '空类型线索' },
    { id: 'clue:6', kind: 'clue', type: '仪器状态超上下限报警', title: 'D' },
  ]
  const items = foldClueNodes(nodes)
  assert.deepEqual(items.map(item => item.kind), ['clueGroup', 'node', 'node', 'node', 'node'])
  assert.equal(items[0].type, '仪器状态超上下限报警')
  assert.deepEqual(items[0].nodes.map(node => node.id), ['clue:1', 'clue:2', 'clue:6'])
  assert.equal(items[0].key, 'clues:仪器状态超上下限报警:clue:1')
  assert.deepEqual(items.slice(1).map(item => item.node.id), ['judgment:1', 'clue:3', 'clue:4', 'clue:5'])
  // 只有同类型且多于一条才折叠
  assert.deepEqual(foldClueNodes([{ id: 'clue:x', kind: 'clue', type: '同类型', title: 'X' }])
    .map(item => item.kind), ['node'])
  assert.deepEqual(foldClueNodes([]), [])
})

test('foldClueNodes leaves non-clue duplicates alone', () => {
  const items = foldClueNodes([
    { id: 'judgment:1', kind: 'judgment', title: '第 1 轮研判' },
    { id: 'judgment:2', kind: 'judgment', title: '第 2 轮研判' },
  ])
  assert.deepEqual(items.map(item => item.node.id), ['judgment:1', 'judgment:2'])
})

test('告警原文保留秒、同刻多条、跨日和无时间记录，只有有效时间参与联动', () => {
  const time = '2026-12-07 11:23:45'
  const event = { evidence: { alarms: [
    { id: 1, alarmTime: time, content: '站点，原文\n第二行' },
    { id: 2, alarmTime: time, content: '同刻' },
    { id: 3, alarmTime: '2026-12-08 01:00:00', content: '次日' },
    { id: 4, content: '时间缺失' }, { id: 5, alarmTime: '未知', content: '不可解析' },
  ] }, clue_tags: [{ clue_id: 1, tag_name: '重复' }] }
  const rows = smartEventAlarms(event, smartEventRange(baseEvent()))
  assert.equal(rows.length, 5)
  assert.equal(rows.find(row => row.id === 'clue:1').content, '站点，原文\n第二行')
  assert.equal(rows.filter(row => row.time === time).length, 2)
  assert.deepEqual(rows.filter(row => row.outside).map(row => row.id), ['clue:3'])
  assert.equal(rows.filter(row => row.at === null).length, 2)
  assert.deepEqual(rows.filter(row => row.at !== null).map(row => row.id).sort(), buildSmartEventNodes({ event }).map(node => node.id).sort())
  assert.equal(smartEventAlarms({ alarm_content: '旧告警' })[0].at, null)
  for (const item of SMART_EVENT_NODE_LEGEND) assert.match(SMART_EVENT_ICON_PATHS[item.icon], /^[Mm]/)
})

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
      instrument_status: { data: { five_minute: { series: [{ p: 'PM2.5', param: '采样流量', first_t: '2026-12-07T10:00:00', last_t: '2026-12-07T11:00:00', unit: 'L/min', abnormal: [{ t: '2026-12-07T10:15:00', v: '0.4', m: 'L' }] }] } } },
      environment: { success: true, data: [{ id: 9, lauchTime: '2026-12-07T10:30:00', descriptionDE: '站房温度异常', processStatusStr: '未处理' }], gate: { alarms: [{ id: 9, lauchTime: '2026-12-07T10:30:00', descriptionDE: '站房温度异常', processStatusStr: '未处理' }] } },
      acquisition_alarm: { data: [{ id: 9, lauchTime: '2026-12-07T10:30:00', descriptionDE: '总管静压突变', typeStr: '警报', source: '动环监控', processStatusStr: '未处理' }] },
    },
  }
  const nodes = buildSmartEventNodes({ event, review, evidencePackage })
  const kinds = {}
  for (const node of nodes) (kinds[node.kind] ||= []).push(node)

  // 线索：两条，系统侧，核心节点
  assert.equal(kinds.clue.length, 2)
  assert.ok(kinds.clue.every(node => node.side === 'system' && node.tone === 'clue' && node.core))
  assert.equal(kinds.clue[0].source, '子站报警')
  assert.match(kinds.clue[0].title, /^PM2\.5小时值/)

  // 研判轮次：历史一轮 + 当前一轮；都是核心节点
  assert.equal(kinds.judgment.length, 2)
  assert.equal(kinds.judgment[0].title, '第 1 轮研判')
  assert.equal(kinds.judgment[1].title, '第 2 轮研判')
  assert.equal(kinds.judgment[1].response, '第二轮结论')
  assert.ok(kinds.judgment.every(node => node.core))
  // 质控不合格、仪器状态、数采告警、数据处置都在系统侧；处置沿用工单审核的 tone 语义
  assert.equal(kinds.qc[0].outcome, 'fail')
  assert.equal(kinds.qc[0].core, true)
  assert.equal(kinds.instrument.length, 1)
  assert.equal(kinds.instrument[0].title, 'PM2.5 · 采样流量')
  assert.equal(kinds.instrument[0].at, new Date('2026-12-07T10:15:00').getTime())
  assert.equal(kinds.instrument[0].resolution, 'five_minute')
  assert.deepEqual(kinds.instrument[0].abnormal, [{ t: '2026-12-07T10:15:00', v: '0.4', m: 'L' }])
  assert.equal(kinds.instrument[0].core, true)
  assert.equal(kinds.environment.length, 1)
  assert.equal(kinds.environment[0].title, '站房温度异常')
  assert.equal(kinds.environment[0].source, '动力环境告警')
  assert.equal(kinds.environment[0].at, new Date('2026-12-07T10:30:00').getTime())
  assert.equal(kinds.acquisition[0].title, '总管静压突变')
  assert.equal(kinds.acquisition[0].core, false)
  assert.equal(kinds.disposition[0].tone, 'keep')
  assert.ok(['qc', 'instrument', 'environment', 'acquisition', 'disposition', 'clue', 'judgment'].every(kind => kinds[kind].every(node => node.side === 'system')))

  // 人的处置：合规工单、门禁、操作；没有时间的操作不进时间线。派单与平台流转是核心节点
  assert.equal(kinds.operation.length, 2)
  assert.deepEqual(kinds.operation.map(node => node.core), [true, true])
  assert.equal(kinds.compliance[0].orderCode, 'WO1')
  assert.equal(kinds.door[0].title, '王五 入')
  assert.equal(kinds.door[0].personName, '王五')
  assert.ok(['operation', 'compliance', 'door'].every(kind => kinds[kind].every(node => node.side === 'people')))
  assert.ok(kinds.compliance.every(node => !node.core) && kinds.door.every(node => node.core))

  // 全部节点按时间升序
  const starts = nodes.map(node => node.start)
  assert.deepEqual(starts, [...starts].sort((a, b) => a - b))
})

test('仪器仅将有异常标记和有效时间的点作为节点，普通五分钟监测不产生节点', () => {
  const evidencePackage = { sources: { instrument_status: { data: {
    five_minute: { series: [
      { p: 'PM2.5', param: 'sampleFlow', first_t: '2026-12-07T10:00:00', last_t: '2026-12-07T11:00:00', abnormal: [] },
      { p: 'PM2.5', param: 'pressure', abnormal: [{ t: '无效时间', v: 1, m: 'E' }] },
      { p: 'PM2.5', param: 'sampleFlow', unit: 'L/min', abnormal: [
        { t: '2026-12-07T10:15:00', v: 0.4, m: 'L' },
        { t: '2026-12-07T10:15:00', v: 0.5, m: 'H' },
      ] },
    ] },
    monitoring: { data: { station_5minute: { data: [{ timePoint: '2026-12-07T10:15:00', pM2_5: 5 }] } } },
  } } } }
  const nodes = buildSmartEventNodes({ event: {}, evidencePackage })
  assert.equal(nodes.length, 1)
  assert.equal(nodes[0].at, new Date('2026-12-07T10:15:00').getTime())
  assert.equal(nodes[0].abnormal.length, 2)
  assert.equal(nodes[0].core, true)
})

test('直接指向数据异常的节点默认是核心节点，其余仍收在更多事件里', () => {
  const evidencePackage = { sources: {
    acquisition_alarm: { data: [
      { id: 1, lauchTime: '2026-12-07T10:01:00', descriptionDE: 'PM2.5监测设备离线' },
      { id: 2, lauchTime: '2026-12-07T10:02:00', descriptionDE: '跨度检查：不合格，相对误差超控制限' },
      { id: 3, lauchTime: '2026-12-07T10:03:00', descriptionDE: '工控机异常重启' },
      { id: 4, lauchTime: '2026-12-07T10:04:00', descriptionDE: 'PM2.5污染物浓度值突变' },
      { id: 5, lauchTime: '2026-12-07T10:05:00', descriptionDE: '采样流量异常：当前值0.0000 L/min，超出范围' },
      { id: 6, lauchTime: '2026-12-07T10:06:00', descriptionDE: '总管静压突变' },
      { id: 7, lauchTime: '2026-12-07T10:07:00', descriptionDE: '网络异常' },
    ] },
    qc_history: { data: [
      { createTime: '2026-12-07T10:08:00', qcType: '跨度检查', qcResult: '不合格，相对误差超警告限' },
      { createTime: '2026-12-07T10:09:00', qcType: '零点检查', qcResult: '合格' },
      { createTime: '2026-12-07T10:10:00', qcType: '零点检查', qcResult: '任务终止：用户终止' },
    ] },
    instrument_status: { data: { five_minute: { series: [
      { p: 'PM2.5', param: '采样流量', first_t: '2026-12-07T10:00:00', last_t: '2026-12-07T11:00:00', abnormal: [{ t: '2026-12-07T10:11:00', v: '0.4', m: 'L' }] },
      { p: 'SO2', param: '样气流量', first_t: '2026-12-07T10:00:00', last_t: '2026-12-07T11:00:00', abnormal: [{ t: '2026-12-07T10:12:00', v: '0.2', m: 'L' }] },
      { p: 'SO2', param: 'PMT信号', first_t: '2026-12-07T10:00:00', last_t: '2026-12-07T11:00:00', abnormal: [{ t: '2026-12-07T10:13:00', v: '1', m: 'H' }] },
    ] } } },
  } }
  const nodes = buildSmartEventNodes({ event: {}, evidencePackage })
  const acquisition = nodes.filter(node => node.kind === 'acquisition')
  assert.deepEqual(acquisition.map(node => node.core), [true, true, true, true, true, false, false])
  const qc = nodes.filter(node => node.kind === 'qc')
  assert.deepEqual(qc.map(node => node.title), ['跨度检查', '零点检查', '零点检查'])
  assert.deepEqual(qc.map(node => node.resultText),
    ['不合格，相对误差超警告限', '合格', '任务终止：用户终止'])
  assert.deepEqual(qc.map(node => node.core), [true, false, false])
  const instrument = nodes.filter(node => node.kind === 'instrument')
  assert.deepEqual(instrument.map(node => node.core), [true, true, false])
})

test('动环节点只接受有时间的告警并去重，普通状态不生成节点', () => {
  const evidencePackage = { sources: { environment: {
    data: [
      { id: 'env-1', eventTime: '2026-12-07T10:30:00', description: '温度过高' },
      { id: 'env-2', description: '无时间告警' },
    ],
    gate: { alarms: [
      { id: 'env-1', eventTime: '2026-12-07T10:30:00', description: '温度过高' },
      { id: 'env-3', status: 'normal', description: '正常状态' },
    ] },
  } } }
  const nodes = buildSmartEventNodes({ event: {}, evidencePackage })
  assert.equal(nodes.length, 1)
  assert.equal(nodes[0].kind, 'environment')
  assert.equal(nodes[0].title, '温度过高')
})

test('安防告警节点按抓拍时间落点，保留 alarm_id 与图片信息并使用独立图标', () => {
  const evidencePackage = { sources: { video: { data: [
    { alarm_id: 101, event_type: 'FaceStrange', event_type_label: '人脸抓拍告警', captured_at: '2026-12-07 11:05:00',
      camera_name: '站房内摄像机', camera_index_code: 'cam1', image_available: true,
      image_path: 'backend/registry/video_media/101.jpg', process_result: '运维人员', process_user_name: '张三' },
    { id: 102, event_type: 'BehavioralAnalysis', captured_at: '2026-12-07 11:10:00', image_available: false },
    { event_type: 'FaceStrange', captured_at: '' },
  ] } } }
  const nodes = buildSmartEventNodes({ event: baseEvent(), evidencePackage })
  const video = nodes.filter(node => node.kind === 'video')
  assert.equal(video.length, 2)
  assert.equal(video[0].id, 'video:101')
  assert.match(video[0].title, /人脸抓拍告警 · 站房内摄像机/)
  assert.equal(video[0].alarmId, 101)
  assert.equal(video[0].imageAvailable, true)
  assert.equal(video[0].imagePath, 'backend/registry/video_media/101.jpg')
  assert.equal(video[0].core, true)
  assert.equal(video[0].side, 'system')
  assert.equal(video[1].title, 'BehavioralAnalysis')
  assert.equal(video[1].imageAvailable, false)
  assert.deepEqual(smartEventNodeIcon(video[0]), { kind: 'video', icon: 'video', label: '安防告警' })
  assert.match(SMART_EVENT_ICON_PATHS.video, /^M/)
})

test('门禁节点兼容投影字段：事件名称优先于类型码，设备名兜底门禁点', () => {
  const evidencePackage = { sources: { door: { data: { list: [
    { eventId: 'd1', personName: '李四', eventTime: '2026-12-07 10:55:00',
      eventName: '合法卡比对通过', eventType: 'successCard', devName: '东门闸机', doorName: '' },
  ] } } } }
  const nodes = buildSmartEventNodes({ event: {}, evidencePackage })
  const door = nodes.find(node => node.kind === 'door')
  assert.equal(door.id, 'door:d1')
  assert.equal(door.title, '李四 合法卡比对通过')
  assert.equal(door.doorName, '东门闸机')
  assert.equal(door.personName, '李四')
  assert.equal(door.core, true)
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

test('node icons and legend tell every event kind apart', () => {
  const icon = node => smartEventNodeIcon(node)
  assert.deepEqual(icon({ id: 'chain:onset:1000' }), { kind: 'onset', icon: 'zap', label: '异常开始' })
  assert.deepEqual(icon({ id: 'chain:recovered:1000' }), { kind: 'recovered', icon: 'trending', label: '数据恢复' })
  assert.deepEqual(icon({ kind: 'clue' }).kind, 'clue')
  assert.deepEqual(icon({ kind: 'judgment' }).kind, 'judgment')
  assert.deepEqual(icon({ kind: 'qc', outcome: 'fail' }).kind, 'qc-fail')
  assert.deepEqual(icon({ kind: 'qc', outcome: 'pass' }).kind, 'qc')
  assert.deepEqual(icon({ kind: 'acquisition' }).kind, 'acquisition')
  assert.deepEqual(icon({ kind: 'operation', action: 'dispatch_order' }).kind, 'dispatch')
  assert.deepEqual(icon({ kind: 'operation', action: 'platform_order_sync' }).kind, 'platform')
  assert.deepEqual(icon({ kind: 'operation', action: 'event_feedback' }).kind, 'feedback')
  assert.deepEqual(icon({ kind: 'operation', action: 'archive_event' }).kind, 'closed')
  assert.deepEqual(icon({ kind: 'operation', action: 'anything_else' }).kind, 'operation')
  assert.deepEqual(icon({ kind: 'alarm_push' }), { kind: 'push', icon: 'send', label: '推送告警' })
  assert.deepEqual(icon({ kind: 'app_order' }), { kind: 'order', icon: 'clipboard', label: '运维建单' })
  assert.deepEqual(icon({ kind: 'order_form' }), { kind: 'submit', icon: 'check', label: '提交处理' })
  assert.deepEqual(icon({ kind: 'mystery' }).kind, 'other')
  assert.deepEqual(SMART_EVENT_NODE_LEGEND.map(item => item.kind),
    ['onset', 'clue', 'recovered', 'judgment', 'push', 'order', 'submit', 'review', 'approve', 'feedback', 'dispatch', 'platform'])
})

test('研判轮次的结果短词：历史轮取落库事件类型，最新轮取事件类型或结论兜底', () => {
  const event = {
    event_start_time: '2026-12-07T11:00:00',
    judgment_history: [
      { round: 1, completed_at: '2026-12-07T11:30:00', event_type: '数据异常待研判', final_response: '第一轮很长的正文' },
    ],
    ai_judgment: { completed_at: '2026-12-07T12:00:00', final_response: '第二轮很长的正文' },
    ai_event_type: '疑似仪器故障',
  }
  const nodes = buildSmartEventNodes({ event })
  const judgments = nodes.filter(node => node.kind === 'judgment')
  assert.deepEqual(judgments.map(node => [node.title, node.result]), [
    ['第 1 轮研判', '数据异常待研判'],
    ['第 2 轮研判', '疑似仪器故障'],
  ])
  // 历史轮没有 event_type 时留空，不乱用当前事件类型；最新轮可以从事件结论的 event_type 兜底
  const fallback = buildSmartEventNodes({
    event: { ...event, ai_event_type: '', judgment_history: [{ round: 1, completed_at: '2026-12-07T11:30:00' }] },
    review: { sections: [{ title: '事件结论', fields: [{ key: 'event_type', value: '合规运维核查' }] }] },
  })
  assert.deepEqual(fallback.filter(node => node.kind === 'judgment').map(node => node.result),
    ['', '合规运维核查'])
})

test('推送告警与运维故障单：建单、提交处理各成节点，群名与送达状态进摘要', () => {
  const event = {
    event_start_time: '2026-12-07T11:00:00',
    clue_tags: [],
    alarm_pushes: [
      { message_id: 'wx-alarm-aaa', queued_at: '2026-12-07T12:30:00+08:00', group: '江苏苏力', delivery: 'sent', count: 2, tag_ids: ['t1', 't2'], judgment: 'success',
        content: '【智能事件告警】江阴迎阳桥\n12-07 12:30 · 本次合并 2 条\nPM2.5 小时值连续 3 个时次低于 2μg/m³，判断为采样异常。' },
      { message_id: 'wx-alarm-bbb', queued_at: '2026-12-07T13:40:00+08:00', group: '江苏苏力', delivery: 'pending', count: 1, tag_ids: ['t3'] },
      { message_id: 'wx-alarm-ccc', queued_at: '2026-12-07T15:40:00+08:00', group: '江苏苏力', delivery: 'sent', count: 1, tag_ids: ['t4'], judgment: 'failed' },
    ],
    app_fault_orders: {
      F1: {
        workingOrderCode: 'F1', orderTitle: '江阴迎阳桥故障单', orderStatus: 'Finish', orderStatusStr: '已完成',
        createTime: '2026-12-07T13:30:00', creator: '王五', orderContent: '采样流量异常，现场查看',
        forms: [
          { step: 'g1', operator: '李四', processed_at: '2026-12-07T13:55:00', remark: '更换采样泵', process_type_label: '现场维修', remote: 0 },
          { step: 'g2', operator: '李四', processed_at: '2026-12-07T23:59:00', remark: '', remote: 1 },
        ],
      },
    },
  }
  const nodes = buildSmartEventNodes({ event })
  const byId = Object.fromEntries(nodes.map(node => [node.id, node]))
  assert.equal(byId['push:wx-alarm-aaa'].kind, 'alarm_push')
  assert.equal(byId['push:wx-alarm-aaa'].side, 'people')
  assert.equal(byId['push:wx-alarm-aaa'].summary, '江苏苏力 · 已发送 · 合并 2 条')
  assert.equal(byId['push:wx-alarm-bbb'].summary, '江苏苏力 · 待发送')
  // 研判没成功时发的是告警原文：节点摘要里带出来
  assert.equal(byId['push:wx-alarm-ccc'].summary, '江苏苏力 · 已发送 · 研判未成功，发的是告警原文')
  assert.equal(byId['push:wx-alarm-ccc'].judgment, 'failed')
  // 推送正文进节点 content（后端按 message_id 取回），点开固定弹窗展示；没有正文的条目留空
  assert.equal(byId['push:wx-alarm-aaa'].content.includes('判断为采样异常'), true)
  assert.equal(byId['push:wx-alarm-bbb'].content, '')
  assert.equal(byId['order:F1:create'].kind, 'app_order')
  assert.equal(byId['order:F1:create'].summary, 'F1 · 江阴迎阳桥故障单 · 已完成')
  assert.equal(byId['order:F1:create'].who, '王五')
  assert.equal(byId['order:F1:create'].orderContent, '采样流量异常，现场查看')
  assert.equal(byId['order:F1:form:g1'].kind, 'order_form')
  assert.equal(byId['order:F1:form:g1'].summary, '更换采样泵 · 现场维修')
  assert.equal(byId['order:F1:form:g2'].summary, '未填处理说明 · 远程处理')
  const added = nodes.filter(node => ['alarm_push', 'app_order', 'order_form'].includes(node.kind))
  assert.equal(added.length, 6)
  assert.ok(added.every(node => node.core && node.side === 'people'))
  // 新节点是摊开的关键节点：推送、建单、提交各有一类标记
  const markers = smartEventMarkers(nodes, smartEventRange(event, nodes), 900)
  const kinds = markers.list.flatMap(group => (group.kind ? [group.kind] : group.nodes.map(node => smartEventNodeIcon(node).kind)))
  for (const kind of ['push', 'order', 'submit']) assert.ok(kinds.includes(kind), kind)
  // 推送告警浮窗：标题与时间同一行，摘要（群名与送达状态）仍保留
  const pushCallouts = smartEventCallouts(markers, smartEventRange(event, nodes), 900)
    .list.filter(item => item.kind === 'push')
  assert.equal(pushCallouts.length, 3)
  assert.ok(pushCallouts.every(item => item.inlineTime && item.title === '推送告警'))
  assert.ok(pushCallouts.some(item => item.text.includes('已发送 · 合并 2 条')))
  assert.ok(pushCallouts.some(item => item.text.includes('研判未成功，发的是告警原文')))
})

test('structured narrative synthesizes chain nodes for timed fields and keeps the rest', () => {
  const events = [
    { id: 'clue:1', kind: 'clue', title: 'PM2.5 低于检出限', at: new Date('2026-12-07T11:00:00').getTime(), core: true },
    { id: 'clue:2', kind: 'clue', title: 'PM2.5 持续偏低', at: new Date('2026-12-07T12:00:00').getTime(), core: false },
    { id: 'judgment:2', kind: 'judgment', title: '第 2 轮研判', at: new Date('2026-12-07T13:13:48').getTime(), core: true },
  ]
  const sections = [
    { title: '事件脉络', fields: [
      // 与线索同一时刻（±30s）：异常开始仍单独合成节点，不被线索合并
      { key: 'event_onset@2026-12-07T11:00:00', label: '异常开始', value: '11 时起 PM2.5 降至 1μg/m³' },
      // 记录里没有的时刻：合成 chain 节点
      { key: 'event_recovered@2026-12-07T13:00:00', label: '数据恢复', value: '13 时回升至 6μg/m³' },
      // 不带时刻：挂到最新一轮研判
      { key: 'event_cause', label: '成因判断', value: '仪器采样流量不足' },
      { key: 'event_alarm', label: '告警与数据', value: '两条子站告警与数据偏低对得上' },
      // 认不出的 key：留在 rest
      { key: 'event_unknown_thing', label: '其他', value: '未识别内容' },
      { key: 'plain_field', label: '普通字段', value: '保留在完整意见里' },
    ] },
    { title: '事件结论', fields: [{ key: 'event_type', label: '事件类型', value: '疑似仪器故障' }] },
  ]
  const narrative = smartEventNarrative(sections, events)
  assert.equal(narrative.structured, true)
  const onsetAt = new Date('2026-12-07T11:00:00').getTime()
  const recoveredAt = new Date('2026-12-07T13:00:00').getTime()
  // 合成的 chain 节点也带自己的解读（弹窗按节点 id 取），线索节点不再承载异常开始解读
  assert.deepEqual(Object.keys(narrative.byNode).sort(),
    [`chain:onset:${onsetAt}`, `chain:recovered:${recoveredAt}`, 'judgment:2'].sort())
  assert.match(narrative.byNode[`chain:onset:${onsetAt}`].text, /降至 1μg\/m³/)
  assert.match(narrative.byNode[`chain:recovered:${recoveredAt}`].text, /回升至 6μg\/m³/)
  assert.match(narrative.byNode['judgment:2'].text, /仪器采样流量不足/)
  assert.match(narrative.byNode['judgment:2'].text, /子站告警与数据偏低对得上/)
  assert.equal(narrative.byNode['clue:1'], undefined)
  assert.equal(narrative.nodes.length, 2)
  const [onset, recovered] = narrative.nodes
  assert.equal(onset.id, `chain:onset:${onsetAt}`)
  assert.deepEqual([onset.title, onset.kind, onset.core], ['异常开始', 'chain', true])
  assert.equal(recovered.id, `chain:recovered:${recoveredAt}`)
  assert.deepEqual([recovered.title, recovered.kind, recovered.core], ['数据恢复', 'chain', true])
  assert.deepEqual(narrative.rest.map(group => group.title), ['事件脉络', '事件结论'])
  assert.deepEqual(narrative.rest[0].fields.map(field => field.label), ['其他', '普通字段'])
  assert.deepEqual(narrative.rest[1].fields[0], { label: '事件类型', value: '疑似仪器故障' })

  // 合并后的全部节点仍按时间排序；同刻时合成的脉络节点排在记录节点前（事件带以它作图例）
  const chainEvents = smartEventChainEvents(events, narrative)
  assert.deepEqual(chainEvents.map(node => node.id),
    [`chain:onset:${onsetAt}`, 'clue:1', 'clue:2', `chain:recovered:${recoveredAt}`, 'judgment:2'])

  // 存量研判（没有「事件脉络」区块）不做文本兜底：不挂节点，内容全部去完整意见里看
  const legacy = smartEventNarrative([{ title: '事件结论', fields: [{ key: 'event_type', label: '事件类型', value: '疑似仪器故障' }] }], events)
  assert.equal(legacy.structured, false)
  assert.deepEqual(legacy.byNode, {})
  assert.deepEqual(legacy.nodes, [])
  assert.deepEqual(legacy.rest.map(group => group.title), ['事件结论'])
})

test('合并组优先以异常开始、安防告警、门禁、处置操作作领头图标，线索类节点排后', () => {
  const range = { start: new Date('2026-12-07T00:00:00').getTime(), end: new Date('2026-12-07T23:59:59').getTime() }
  // 一整天画在 700px 上，30px 约一小时：08:59~09:03 的节点并成一簇
  const at = time => new Date(`2026-12-07T${time}`).getTime()
  const mutation = { id: 'acquisition:1', kind: 'acquisition', at: at('08:59:00'), title: 'PM2.5污染物浓度值突变' }
  const clue = { id: 'clue:1', kind: 'clue', at: at('09:00:00'), title: '告警线索', trigger: true }
  const onset = { id: `chain:onset:${at('09:00:30')}`, kind: 'chain', at: at('09:00:30'), title: '异常开始' }
  const video = { id: 'video:1', kind: 'video', at: at('09:01:00'), title: '人脸抓拍告警' }
  const door = { id: 'door:1', kind: 'door', at: at('09:02:00'), title: '王五 入' }
  const dispatch = { id: 'operation:1', kind: 'operation', action: 'dispatch_order', at: at('09:03:00'), title: '派单处置' }
  const leadOf = events => smartEventGroups(events, range, 700).map(group => [smartEventNodeIcon(group.lead).kind, group.at])

  // 线索更早也不抢：整簇画的是异常开始，时刻跟着它走；节点都还在，浮窗仍逐条列出
  const [group] = smartEventGroups([mutation, clue, onset, video, door, dispatch], range, 700)
  assert.deepEqual([smartEventNodeIcon(group.lead).kind, group.at, group.id], ['onset', onset.at, mutation.id])
  assert.deepEqual(group.nodes.map(node => node.id), [mutation.id, clue.id, onset.id, video.id, door.id, dispatch.id])

  // 没有异常开始：依次轮到安防告警 → 门禁 → 处置操作
  assert.deepEqual(leadOf([mutation, clue, video, door, dispatch]), [['video', video.at]])
  assert.deepEqual(leadOf([mutation, clue, door, dispatch]), [['door', door.at]])
  assert.deepEqual(leadOf([mutation, clue, dispatch]), [['dispatch', dispatch.at]])
  // 数据恢复同样是关键时刻：先于安防告警、门禁、处置操作；与异常开始同簇时仍是异常开始
  const recoveredAt = at('09:01:00')
  const recovered = { ...onset, id: `chain:recovered:${recoveredAt}`, stage: 'recovered', at: recoveredAt, title: '数据恢复' }
  assert.deepEqual(leadOf([video, door, dispatch, recovered]), [['recovered', recoveredAt]])
  assert.deepEqual(leadOf([video, onset, door, dispatch, recovered]), [['onset', onset.at]])
  // AI 研判、数据处置也先于线索
  assert.deepEqual(leadOf([mutation, { id: 'judgment:1', kind: 'judgment', at: at('09:01:00') }]), [['judgment', at('09:01:00')]])
  assert.deepEqual(leadOf([mutation, { id: 'impact:0', kind: 'disposition', at: at('09:01:00') }]), [['disposition', at('09:01:00')]])

  // 只有线索类节点时维持原样：质控不合格领头，否则取最早的
  const qcFail = { id: 'qc:0', kind: 'qc', outcome: 'fail', tone: 'fail', at: at('09:01:00') }
  assert.deepEqual(leadOf([mutation, clue, qcFail]), [['qc-fail', qcFail.at]])
  assert.deepEqual(leadOf([mutation, clue]), [['acquisition', mutation.at]])

  // 相隔够远的节点仍是两簇，各画各的图标
  const late = { ...door, id: 'door:2', at: at('10:30:00') }
  assert.deepEqual(leadOf([mutation, clue, late]), [['acquisition', mutation.at], ['door', late.at]])
})

test('事件带标记：簇里的关键节点按类型摊开、上下错行，线索留成簇标记', () => {
  const range = { start: new Date('2026-12-07T00:00:00').getTime(), end: new Date('2026-12-07T23:59:59').getTime() }
  const at = time => new Date(`2026-12-07T${time}`).getTime()
  const mutation = { id: 'acquisition:1', kind: 'acquisition', at: at('08:59:00'), title: 'PM2.5污染物浓度值突变' }
  const clue = { id: 'clue:1', kind: 'clue', at: at('09:00:00'), title: '告警线索', trigger: true }
  const onset = { id: `chain:onset:${at('09:00:30')}`, kind: 'chain', at: at('09:00:30'), title: '异常开始' }
  const video = { id: 'video:1', kind: 'video', at: at('09:01:00'), title: '人脸抓拍告警' }
  const door = { id: 'door:1', kind: 'door', at: at('09:02:00'), title: '王五 入' }
  const dispatch = { id: 'operation:1', kind: 'operation', action: 'dispatch_order', at: at('09:03:00'), title: '派单处置' }
  const judgment = { id: 'judgment:1', kind: 'judgment', at: at('11:00:00'), title: '第 1 轮研判' }

  // 09:00 前后的一簇：异常开始落在轴线；安防告警、门禁、派单（人在现场与处置）依次排到下方；
  // 数采突变与告警线索留成簇标记，排在上方
  const markers = smartEventMarkers([mutation, clue, onset, video, door, dispatch, judgment], range, 700)
  assert.deepEqual(markers.list.map(marker => [smartEventNodeIcon(marker.lead).kind, marker.nodes.length, marker.row]), [
    ['acquisition', 2, -1], ['onset', 1, 0], ['video', 1, 1], ['door', 1, 2], ['dispatch', 1, 3], ['judgment', 1, 0],
  ])
  assert.deepEqual([markers.above, markers.below], [1, 3])
  // 标记 id：单个节点沿用节点自己的 id，同类合并的关键标记带类型，多节点的簇标记带 rest: 前缀
  assert.deepEqual(markers.list.map(marker => marker.id), [
    'rest:acquisition:1', `chain:onset:${at('09:00:30')}`, 'video:1', 'door:1', 'operation:1', 'judgment:1',
  ])

  // 单个节点自成一簇时都落在轴线，上下不占行
  const apart = smartEventMarkers([onset, judgment], range, 700)
  assert.deepEqual(apart.list.map(marker => [marker.row, marker.at]), [[0, onset.at], [0, judgment.at]])
  assert.deepEqual([apart.above, apart.below], [0, 0])
})

test('foldPopupNodes：同类线索与成串抓拍各折成一组，其余节点逐条、顺序不变', () => {
  const nodes = [
    { id: 'clue:1', kind: 'clue', type: '仪器状态超上下限报警' },
    { id: 'video:1', kind: 'video' },
    { id: 'judgment:1', kind: 'judgment' },
    { id: 'clue:2', kind: 'clue', type: '仪器状态超上下限报警' },
    { id: 'video:2', kind: 'video' },
    { id: 'door:1', kind: 'door' },
  ]
  const items = foldPopupNodes(nodes)
  assert.deepEqual(items.map(item => [item.kind, item.key]), [
    ['clueGroup', 'clues:仪器状态超上下限报警:clue:1'], ['videoGroup', 'videos:video:1'], ['node', 'judgment:1'], ['node', 'door:1'],
  ])
  assert.deepEqual(items[1].nodes.map(node => node.id), ['video:1', 'video:2'])
  // 单条抓拍不折叠
  assert.deepEqual(foldPopupNodes([{ id: 'video:1', kind: 'video' }, { id: 'door:1', kind: 'door' }]).map(item => item.kind), ['node', 'node'])
})

test('smartEventCallouts：关键标记各出一条内容浮窗（AI 解读、研判结论、门禁条数），线索簇不出浮窗', () => {
  const range = { start: new Date('2026-12-07T00:00:00').getTime(), end: new Date('2026-12-07T23:59:59').getTime() }
  const at = time => new Date(`2026-12-07T${time}`).getTime()
  const mutation = { id: 'acquisition:1', kind: 'acquisition', at: at('08:59:00'), title: 'PM2.5污染物浓度值突变' }
  const clue = { id: 'clue:1', kind: 'clue', at: at('09:00:00'), title: '告警线索', trigger: true }
  const onset = { id: `chain:onset:${at('09:00:30')}`, kind: 'chain', at: at('09:00:30'), title: '异常开始' }
  const videos = [1, 2].map(index => ({
    id: `video:${index}`, kind: 'video', at: at(`09:0${index}:00`), title: '人脸抓拍告警 · 站房内', eventTypeLabel: '人脸抓拍告警',
    cameraName: '站房内', imageAvailable: index === 1, alarmId: index,
  }))
  const doors = [1, 2].map(index => ({ id: `door:${index}`, kind: 'door', at: at(`09:0${index + 2}:00`), title: `王五 ${index === 1 ? '入' : '出'}`, doorName: '站房门', eventType: '正常' }))
  const dispatch = { id: 'operation:1', kind: 'operation', action: 'dispatch_order', at: at('09:05:00'), title: '派单处置', summary: '派单处置：靖江监测站智能事件处置工单', who: '审核员' }
  const platform = { id: 'operation:2', kind: 'operation', action: 'platform_dispatch', at: at('09:06:00'), title: '平台工单创建', summary: '平台告警工单已创建：IF2612070001' }
  const judgment = { id: 'judgment:1', kind: 'judgment', at: at('11:00:00'), title: '第 1 轮研判', response: '综合判断为合规运维。\n依据：门禁记录与抓拍都在场。', result: '合规运维核查' }

  const markers = smartEventMarkers([mutation, clue, onset, ...videos, ...doors, dispatch, platform, judgment], range, 700)
  const narrative = { [onset.id]: { title: '异常开始', text: '09:00 起 PM2.5 小时值降到 1μg/m³，采样流量同步偏低。' } }
  const callouts = smartEventCallouts(markers, range, 700, narrative)
  const byKind = Object.fromEntries(callouts.list.map(item => [item.kind, item]))
  // 数采突变与告警线索留成簇标记、不出浮窗；其余关键标记各一条
  assert.deepEqual(callouts.list.map(item => item.kind).sort(), ['dispatch', 'door', 'judgment', 'onset', 'platform', 'video'])
  assert.deepEqual([byKind.onset.title, byKind.onset.text], ['异常开始', narrative[onset.id].text])
  // 成串的抓拍并成一条：条数 + 文案，卡片不带图（点开弹窗后才看抓拍）；成串的门禁给条数
  assert.deepEqual([byKind.video.count, byKind.video.text, byKind.video.title], [2, '点开看全部抓拍', '人脸抓拍告警'])
  assert.equal(byKind.video.image, undefined)
  assert.deepEqual([byKind.door.count, byKind.door.text, byKind.door.title], [2, '等 2 条门禁记录', '王五 入'])
  // 单条门禁：标题留人名与方向，正文只给门；平台只给事件类型代码时标题不拖代码
  const coded = { id: 'door:9', kind: 'door', at: at('09:03:00'), title: '赵六 acs.eventType.successCard', doorName: '站房门', eventType: 'acs.eventType.successCard' }
  const single = smartEventCallouts(smartEventMarkers([clue, coded], range, 700), range, 700, {})
  const singleDoor = single.list.find(item => item.kind === 'door')
  assert.deepEqual([singleDoor.title, singleDoor.text], ['赵六', '站房门'])
  // 派单处置与平台工单只给标题，不再带「…工单 · 操作人」这类摘要；研判只给结果短词，标题与时间同一行
  assert.deepEqual([byKind.dispatch.text, byKind.platform.text, byKind.judgment.text, byKind.judgment.inlineTime],
    ['', '', '合规运维核查', true])
  for (const item of callouts.list) assert.equal(item.fromX, item.toX)
  // 浮窗都在标记带外侧，两两不相交（首选侧同层被占时会翻到对侧或叠到更外一层）
  assert.ok(byKind.onset.top + byKind.onset.height <= callouts.axisTop - markers.above * 22)
  for (const item of callouts.list.filter(entry => entry.side === 'below')) assert.ok(item.top >= callouts.axisTop + 20 + markers.below * 22)
  for (const [first, second] of callouts.list.flatMap((item, index) => callouts.list.slice(index + 1).map(other => [item, other]))) {
    const overlap = Math.min(first.left + first.width, second.left + second.width) - Math.max(first.left, second.left) > 0.5
      && Math.min(first.top + first.height, second.top + second.height) - Math.max(first.top, second.top) > 0.5
    assert.equal(overlap, false)
  }
  // 没有关键节点时不出浮窗，只给标记带的高度
  const bare = smartEventCallouts(smartEventMarkers([mutation, clue], range, 700), range, 700, narrative)
  assert.deepEqual([bare.list, bare.height], [[], 20])

  // 研判只给结果短词：历史轮取节点落库的事件类型，最新轮缺事件类型时从「事件结论」的 event_type 兜底；
  // 不展示研判正文，标题与时间同一行
  const rounds = [1, 2].map(round => ({
    id: `judgment:${round}`, kind: 'judgment', at: at(`11:0${round}:00`), title: `第 ${round} 轮研判`,
    response: `第${round}轮正文。`,
  }))
  rounds[0].result = '数据异常待研判'
  const mergedMarkers = smartEventMarkers([mutation, clue, onset, ...rounds], range, 700)
  const full = smartEventNarrative([{ title: '事件结论', fields: [
    { key: 'event_type', label: '类型', value: '合规运维' },
    { key: 'data_impact', value: '无' }, { key: 'suggested_level', value: 'P3' },
  ] }], rounds)
  const judgments = smartEventCallouts(mergedMarkers, range, 700, full).list.filter(item => item.kind === 'judgment')
  assert.equal(judgments.length, 2)
  assert.deepEqual(judgments.map(item => item.text), ['数据异常待研判', '合规运维'])
  assert.ok(judgments.every(item => item.inlineTime && item.title.startsWith('第 ')))
  const mergedJudgment = judgments[1]
  assert.deepEqual(
    [mergedJudgment.count, mergedJudgment.lead.id, mergedJudgment.title],
    [1, 'judgment:2', '第 2 轮研判'],
  )
  // 没有「事件结论」区块且历史轮缺事件类型：仍给一个短词，不回退到研判正文
  const legacyJudgment = smartEventCallouts(mergedMarkers, range, 700, { byNode: { 'judgment:2': { title: '第 2 轮研判', text: '解读' } } })
    .list.find(item => item.lead.id === 'judgment:2')
  assert.equal(legacyJudgment.text, '已研判')
})

test('smartEventLegend lists present node kinds in a stable order for the toggleable legend', () => {
  const at = new Date('2026-12-07T09:00:00').getTime()
  const legend = smartEventLegend([
    { id: 'judgment:1', kind: 'judgment', at },
    { id: 'door:1', kind: 'door', at, title: '王五 入' },
    { id: 'video:1', kind: 'video', at, title: '人脸抓拍告警 · 站房内', eventTypeLabel: '人脸抓拍告警' },
    { id: 'clue:1', kind: 'clue', at, title: '告警线索' },
    { id: `chain:onset:${at}`, kind: 'chain', at },
    { id: 'judgment:2', kind: 'judgment', at: at + 1000, title: '第 2 轮研判' },
  ])
  assert.deepEqual(legend.map(item => [item.kind, item.label]), [
    ['onset', '异常开始'], ['clue', '告警线索'], ['judgment', 'AI 研判'], ['video', '安防告警'], ['door', '门禁记录'],
  ])
  assert.deepEqual(smartEventLegend([]), [])
})

test('timeline range covers the evidence natural day; ongoing days clip at now', () => {
  const day = { start: '2026-12-07 00:00:00', end: '2026-12-07 23:59:59' }
  const range = smartEventReviewRange(baseEvent(), { time_windows: { day } })
  assert.equal(range.start, new Date('2026-12-07T00:00:00').getTime())
  assert.equal(range.end, new Date('2026-12-07T23:59:59').getTime())
  // 当天尚未结束：右端截到当前时刻
  const now = new Date('2026-12-07T10:30:00').getTime()
  const ongoing = smartEventReviewRange(baseEvent(), { time_windows: { day } }, [], now)
  assert.equal(ongoing.start, new Date('2026-12-07T00:00:00').getTime())
  assert.equal(ongoing.end, now)
  // 无证据窗口时退到事件自然日，同样按当前时刻截断
  const fallback = smartEventReviewRange(baseEvent(), {}, [], now)
  assert.equal(fallback.end, now)
  // 没有证据窗口且已过当日时保持完整自然日
  assert.equal(smartEventReviewRange(baseEvent(), {}).start, new Date('2026-12-07T00:00:00').getTime())

  assert.deepEqual(smartEventEvidenceWindow(baseEvent(), {
    time_windows: { event: { start: '2026-12-07 11:00:00', end: '2026-12-07 12:00:00' } },
  }), { start: new Date('2026-12-07T11:00:00').getTime(), end: new Date('2026-12-07T12:00:00').getTime() })
  // 证据包缺事件时段时退到事件自己的起止时间
  assert.deepEqual(smartEventEvidenceWindow(baseEvent(), {}), smartEventWindow(baseEvent()))
  assert.equal(smartEventEvidenceWindow({}, {}), null)
})

test('target codes prefer the collection policy then the alarm text', () => {
  const policy = { collection_policy: { instrument_target_pollutants: ['PM2.5', 'pm10', 'PM2_5', 'XX'] } }
  assert.deepEqual(smartEventTargetCodes(baseEvent(), policy), ['PM2.5', 'PM10'])
  assert.deepEqual(smartEventTargetCodes(baseEvent(), {}), ['PM2.5'])
  assert.deepEqual(smartEventTargetCodes({ alarm_content: 'CO 超限' }, {}), ['CO'])
  assert.deepEqual(smartEventTargetCodes({}, {}), [])
})

test('hourly tracks keep the target rows even without data and pair the comparison station', () => {
  const range = { start: new Date('2026-12-07T00:00:00').getTime(), end: new Date('2026-12-07T23:59:59').getTime() }
  const window = { start: new Date('2026-12-07T11:00:00').getTime(), end: new Date('2026-12-07T12:00:00').getTime() }
  const hourlyRecords = [
    { timePoint: '2026-12-07T10:00:00', pM2_5: 4, pM10: 30, sO2: 5 },
    { timePoint: '2026-12-07T11:00:00', pM2_5: 1, pM10: 28, sO2: 5 },
    { timePoint: '2026-12-07T12:00:00', pM2_5: 6, pM10: -99, sO2: 5 },
  ]
  const comparisonRecords = [
    { timePoint: '2026-12-07T11:00:00', code: '3005A', name: '本站', pM2_5: 1 },
    { timePoint: '2026-12-07T11:00:00', code: '3006A', name: '靖江中专', pM2_5: 7 },
    { timePoint: '2026-12-07T12:00:00', code: '3006A', name: '靖江中专', pM2_5: 9 },
  ]
  const { main, rest } = smartEventTracks({
    hourlyRecords, comparisonRecords, range, window, targets: ['PM2.5'], siteCode: '3005A',
  })
  // 目标污染物恒留；其余有观测的指标进 rest
  assert.deepEqual(main.map(track => track.code), ['PM2.5'])
  assert.deepEqual(rest.map(track => track.code), ['PM10', 'SO2'])
  const pm = main[0]
  assert.equal(pm.unit, 'μg/m³')
  assert.deepEqual(pm.samples.map(([, value]) => value), [4, 1, 6])
  assert.equal(pm.readAt.get(window.start), 1)
  // 行首写事件时段内的峰值
  assert.deepEqual(pm.notesBySource[0].notes.map(note => note.text), ['峰值 6 μg/m³'])
  // 同区对比站作为伴随曲线，本站自己不当对比站；同市回退时叫法随 peerRelation 走
  assert.deepEqual(pm.peers.map(peer => peer.label), ['靖江中专'])
  assert.deepEqual(pm.peers[0].samples.map(([, value]) => value), [7, 9])
  assert.equal(pm.peers[0].relation, '同区对比')
  const cityFallback = smartEventTracks({
    hourlyRecords, comparisonRecords, range, window, targets: ['PM2.5'], siteCode: '3005A', peerRelation: '同市对比',
  })
  assert.equal(cityFallback.main[0].peers[0].relation, '同市对比')

  // 目标污染物全天没有观测：行仍然保留（仪器故障/断数本身就是结论）
  const missing = smartEventTracks({ hourlyRecords, comparisonRecords, range, window, targets: ['CO'], siteCode: '3005A' })
  assert.deepEqual(missing.main.map(track => track.code), ['CO'])
  assert.equal(missing.main[0].hasData, false)
  assert.deepEqual(missing.main[0].notesBySource, [])

  // 没有目标污染物时，有观测的指标全部作为主行
  const all = smartEventTracks({ hourlyRecords, range, window, targets: [], siteCode: '3005A' })
  assert.deepEqual(all.main.map(track => track.code), ['PM10', 'PM2.5', 'SO2'])
  assert.deepEqual(all.rest, [])
})

test('质控节点带任务标识：点「查看质控详情」时按 rId 现查；没有 rId 的行标识为空、不出入口', () => {
  const evidencePackage = { sources: { qc_history: { data: [
    { rId: ' qc-0001 ', qcType: '跨度检查', qcResult: '不合格，相对误差超控制限', createTime: '2026-12-07 10:00:00' },
    { qcType: '流量检查', qcResult: '不合格', createTime: '2026-12-07 11:00:00' },
  ] } } }
  const [withTask, withoutTask] = buildSmartEventNodes({ event: baseEvent(), evidencePackage }).filter(node => node.kind === 'qc')
  assert.equal(withTask.taskId, 'qc-0001')
  assert.equal(withTask.outcome, 'fail')
  assert.equal(withoutTask.taskId, '')
})

test('跨日故障单按实际提交展示退回、重填与两级复核，重复行去重', () => {
  const at = hour => `2026-12-08T${hour}:00:00`
  const review = { stage: 'review', at: at(11), passed: false, note: '补充说明' }
  const event = { app_fault_orders: { F: { workingOrderCode: 'F', createTime: '2026-12-07T23:30:00',
    rounds: [{ stage: 'approve', at: at(14), passed: true }, review, review,
      { stage: 'process', at: at(10) }, { stage: 'process', at: at(12) },
      { stage: 'review', at: at(13), passed: true }, { stage: 'approve', at: at(15), passed: false }] } } }
  const nodes = buildSmartEventNodes({ event })
  assert.deepEqual(nodes.map(n => n.title),
    ['运维建单', '提交处理', '运维单位复核 · 退回', '提交处理', '运维单位复核 · 通过', '省中心复核 · 通过', '省中心复核 · 退回'])
  const range = smartEventReviewRange(event, { time_windows: { day: {
    start: '2026-12-07T00:00:00', end: '2026-12-07T23:59:59' } } }, nodes, Date.parse(at(16)))
  assert.ok(range.end >= Date.parse(at(15)))
})
