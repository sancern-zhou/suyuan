import test from 'node:test'
import assert from 'node:assert/strict'
import { clueSignature, pushRows, pushView, sanitizeText, stamp } from './jiangsuSmartEventPush.js'

const time = '2026-12-04T09:00:00'
const at = Date.parse(time)
const clue = { kind: 'clue', type: '低值', core: true, title: 'PM10小时值3', at }

test('仅归并同规则同因子线索（其他类型穿插也不打断），保留最新读数、次数与区间', () => {
  const { rows } = pushRows([clue, { ...clue, at: at + 3600000, title: 'PM10小时值4' },
    { ...clue, at: at + 3600000, title: 'PM2.5小时值4' }, { ...clue, at: at + 7200000 },
    { ...clue, at: at + 14400000 }])
  assert.equal(rows.length, 3)
  assert.equal(rows[0].count, 3)
  assert.equal(rows[0].end, at + 2 * 3600000)
  assert.equal(rows[0].detail, 'PM10小时值3')
  assert.match(rows[1].detail, /^PM2\.5/)
  assert.equal(rows[2].at, at + 4 * 3600000)
})

test('不同因子、阈值或异常原因不合并', () => {
  const { rows } = pushRows([
    { ...clue, type: '超限报警', title: 'PM2.5小时值3μg/m3，阈值 ＜35μg/m3', at },
    { ...clue, type: '超限报警', title: 'PM2.5小时值4μg/m3，阈值 ＜35μg/m3', at: at + 3600000 },
    { ...clue, type: '超限报警', title: 'PM2.5小时值5μg/m3，阈值 ＜50μg/m3', at: at + 2 * 3600000 },
    { ...clue, type: '超限报警', title: 'PM10小时值6μg/m3，阈值 ＜35μg/m3', at: at + 3 * 3600000 },
    { ...clue, type: '超限报警', title: 'PM2.5小时值7μg/m3，阈值 ＜35μg/m3 首次超上限', at: at + 4 * 3600000 },
  ])
  assert.equal(rows.length, 4)
  assert.deepEqual([rows[0].count, rows[0].detail.replace(/\u2060/g, '')], [2, 'PM2.5小时值4μg/m3，阈值 ＜35μg/m3'])
  assert.match(rows[1].detail, /50μg/)
  assert.match(rows[2].detail, /^PM10/)
  assert.match(rows[3].detail, /首次超上限/)
  assert.notEqual(clueSignature('PM2.5小时值3μg/m3，阈值 ＜35μg/m3'), clueSignature('PM2.5小时值3μg/m3，阈值 ＜50μg/m3'))
})

test('安防、门禁和相关线索不输出原始媒体、身份和链接', () => {
  const event = { event_start_time: time, clue_tags: [
    { clue_id: 'a', tag_name: '安防告警', tag_object: '测试姓名 13800138000 https://example.org/a.jpg', tag_start_time: time },
  ], ai_diagnosis_note: '门禁 测试姓名 https://example.org/a.jpg' }
  const evidencePackage = { sources: {
    door: { data: [{ time, personName: '测试姓名' }] },
    video: { data: [{ time, camera_name: '测试摄像头', image_path: 'secret.jpg' }] },
  } }
  const result = pushView({ event, evidencePackage })
  assert.equal(result.rows.length, 3)
  assert.deepEqual(result.rows.map(row => row.label), ['安防线索', '门禁记录', '安防告警'])
  assert.ok(result.rows.every(row => row.detail === ''))
  assert.doesNotMatch(JSON.stringify(result), /测试姓名|测试摄像头|secret|https|13800138000/)
  event.ai_diagnosis_note = '测试姓名已到场'
  assert.equal(pushView({ event, evidencePackage }).summary, '')
})

test('门禁与安防只保留时间和类型统计，连续多条合并计数', () => {
  const event = { event_start_time: time, event_end_time: '2026-12-04T12:00:00' }
  const evidencePackage = { sources: {
    door: { data: [
      { eventTime: '2026-12-04 09:10:00', personName: '测试人员甲', direction: '入', doorName: '测试门' },
      { eventTime: '2026-12-04 09:20:00', personName: '测试人员乙', direction: '出', doorName: '测试门' },
    ] },
    video: { data: [
      { captured_at: '2026-12-04 09:15:00', event_type_label: '人脸抓拍告警', camera_name: '测试摄像头', image_path: 'secret.jpg' },
      { captured_at: '2026-12-04 09:25:00', event_type_label: '人脸抓拍告警', camera_name: '测试摄像头' },
    ] },
  } }
  const result = pushView({ event, evidencePackage })
  const door = result.rows.find(row => row.kind === 'door')
  const video = result.rows.find(row => row.kind === 'video')
  assert.deepEqual([door.label, door.detail, door.count, door.end], ['门禁记录', '', 2, Date.parse('2026-12-04T09:20:00')])
  assert.deepEqual([video.label, video.detail, video.count], ['安防告警', '', 2])
  assert.doesNotMatch(JSON.stringify(result), /测试人员|测试摄像头|测试门|secret|抓拍/)
})

test('多轮研判去重：合并连续相同结论，保留首次、变化与最新', () => {
  const event = {
    site_name: '示例站', event_start_time: '2026-12-04T09:00:00', event_end_time: '2026-12-04T12:00:00',
    ai_event_type: '疑似仪器故障', ai_data_impact: '无数据影响', ai_suggested_level: 'P2',
    judgment_history: [
      { round: 1, completed_at: '2026-12-04T09:30:00', event_type: '数据异常待研判', data_impact: '待确认',
        final_response: '09时起 PM2.5 持续偏低，原因待查。' },
      { round: 2, completed_at: '2026-12-04T10:00:00', event_type: '数据异常待研判', data_impact: '待确认',
        final_response: '09时起 PM2.5 持续偏低，原因待查。' },
      { round: 3, completed_at: '2026-12-04T10:30:00', event_type: '疑似仪器故障', data_impact: '无数据影响',
        final_response: '采样流量同步偏低，研判为疑似仪器故障。' },
      { round: 4, completed_at: '2026-12-04T11:00:00', event_type: '疑似仪器故障', data_impact: '无数据影响',
        final_response: '复测采样流量仍偏低，维持疑似仪器故障。' },
    ],
    ai_judgment: { completed_at: '2026-12-04T11:30:00', final_response: '多轮核查后维持疑似仪器故障，无数据影响。' },
  }
  const view = pushView({ event })
  const judgments = view.rows.filter(row => row.kind === 'judgment')
  assert.equal(judgments.length, 2)
  assert.deepEqual([judgments[0].label, judgments[0].count, judgments[0].end], ['AI 研判 · 数据异常待研判', 2, Date.parse('2026-12-04T10:00:00')])
  assert.deepEqual([judgments[1].label, judgments[1].count, judgments[1].end, judgments[1].detail], [
    'AI 研判 · 疑似仪器故障', 3, Date.parse('2026-12-04T11:30:00'), '多轮核查后维持疑似仪器故障，无数据影响。',
  ])
  assert.equal(view.meta.type, '疑似仪器故障')
  assert.equal(view.meta.period, '12/04 09:00 – 12/04 12:00')
})

test('研判摘要与线索文字脱敏：保留安全片段，剔除姓名/联系方式/门禁照片', () => {
  const event = {
    site_name: '示例站', event_start_time: time, event_end_time: '2026-12-04T12:00:00',
    ai_event_type: '疑似仪器故障', ai_data_impact: '无数据影响',
    clue_tags: [{ clue_id: '1', tag_name: '仪器状态超限', tag_object: 'PM2.5 小时值偏低', tag_start_time: time }],
  }
  const review = {
    summary: 'PM2.5 小时值偏低。测试人员甲到场处置，联系电话 13800138000。',
    comment: '建议检查采样泵。测试人员甲确认现场照片。',
    actions: ['现场检查采样泵', '复测采样流量'],
    sections: [
      { title: '事件脉络', fields: [
        { key: 'event_onset@2026-12-04T09:00:00', label: '异常开始',
          value: 'PM2.5 小时值持续偏低。测试人员甲进入站房，现场照片 https://example.invalid/a.jpg。' },
        { key: 'event_cause', label: '成因判断', value: '采样泵压力不足，导致采样流量下降。' },
      ] },
    ],
  }
  const evidencePackage = { sources: { door: { data: [{ eventTime: time, personName: '测试人员甲' }] } } }
  const view = pushView({ event, review, evidencePackage })
  assert.deepEqual(view.conclusion, [
    { label: '异常情况', text: 'PM2.5 小时值持续偏低。' },
    { label: '可能原因', text: '采样泵压力不足，导致采样流量下降。' },
    { label: '处置建议', text: '现场检查采样泵；复测采样流量' },
  ])
  assert.doesNotMatch(JSON.stringify(view), /测试人员|13800138000|https|照片|站房/)
  assert.equal(sanitizeText('正常结论。13800138000', new Set(), 40), '正常结论。')
  assert.equal(sanitizeText('测试人员甲已到场', new Set(['测试人员甲']), 40), '')
})

test('过长时保留触发节点、研判、最新线索并明示省略数', () => {
  const nodes = Array.from({ length: 20 }, (_, i) => ({ ...clue, title: '事件' + i, at: at + i, trigger: i === 2 }))
  nodes[1].kind = 'judgment'
  const { rows, omitted } = pushRows(nodes)
  assert.equal(omitted, 8)
  assert.ok(rows.some(r => r.trigger))
  assert.ok(rows.some(r => r.kind === 'judgment'))
  assert.equal(rows.at(-1).detail, '事件19')
})

test('没有证据的空事件不编造曲线或节点', () => {
  const view = pushView({ event: {} })
  assert.deepEqual(view.rows, [])
  assert.deepEqual(view.tracks, [])
  assert.deepEqual(view.conclusion, [])
})

test('线索正文去掉重复的站点与日期前缀，保留具体读数与阈值', () => {
  const event = {
    site_name: '示例站', event_start_time: time,
    clue_tags: [{
      clue_id: '1', tag_name: '监测数据实时报警',
      tag_object: '示例站，2026-12-04 09时 PM2.5小时值 8μg/m3，低于预警阈值 15μg/m3',
      tag_start_time: time, tag_source: '子站报警',
    }],
  }
  const row = pushView({ event }).rows.find(item => item.kind === 'clue')
  assert.equal(row.detail, 'PM2.5小时值 8μg/m3，低于预警阈值 15μg/m3')
})

test('小时趋势沿用 Web 端污染物配色与同区对比浅灰蓝色，并保留事件时段', () => {
  const event = {
    site_name: '示例站', site_id: '3093A', event_start_time: '2026-12-04T09:00:00',
    event_end_time: '2026-12-04T11:00:00', clue_tags: [],
  }
  const evidencePackage = {
    time_windows: {
      day: { start: '2026-12-04 00:00:00', end: '2026-12-04 23:59:59' },
      event: { start: '2026-12-04 09:00:00', end: '2026-12-04 11:00:00' },
    },
    collection_policy: { instrument_target_pollutants: ['PM2.5'] },
    sources: {
      monitoring: { status: 'success', data: { station_hour: { data: [
        { timePoint: '2026-12-04 09:00:00', pM2_5: 12 },
        { timePoint: '2026-12-04 10:00:00', pM2_5: 8 },
        { timePoint: '2026-12-04 11:00:00', pM2_5: 15 },
      ] } } },
      comparison: { status: 'success', data: [
        { timePoint: '2026-12-04 09:00:00', stationCode: '3092A', stationName: '示例对比站', pM2_5: 20 },
        { timePoint: '2026-12-04 10:00:00', stationCode: '3092A', stationName: '示例对比站', pM2_5: 22 },
        { timePoint: '2026-12-04 11:00:00', stationCode: '3092A', stationName: '示例对比站', pM2_5: 19 },
      ] },
    },
  }
  const view = pushView({ event, evidencePackage })
  assert.equal(view.tracks.length, 1)
  assert.equal(view.tracks[0].code, 'PM2.5')
  assert.equal(view.tracks[0].color, '#0e8576')
  assert.equal(view.tracks[0].peers.length, 1)
  assert.equal(view.tracks[0].peers[0].color, '#8a9bb0')
  assert.equal(view.window.start, Date.parse('2026-12-04T09:00:00'))
  assert.equal(stamp(view.window.start), '12/04 09:00')
})
