import test from 'node:test'
import assert from 'node:assert/strict'
import {
  alarmReading, bundleRows, clueSignature, impactTone, levelTone, niceTicks, pushRows, pushView, sanitizeText, selectEntries, stamp,
} from './jiangsuSmartEventPush.js'

const time = '2026-12-04T09:00:00'
const at = Date.parse(time)
const clue = { kind: 'clue', type: '低值', core: true, title: 'PM10小时值3', at }

test('仅归并同规则同因子线索（其他类型穿插也不打断），保留最新读数、次数与区间', () => {
  const rows = pushRows([clue, { ...clue, at: at + 3600000, title: 'PM10小时值4' },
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
  const rows = pushRows([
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

test('多轮研判去重：合并连续相同结论；最新一轮结论头部已完整展示，时间线只留标记，结论变化的更早轮次保留一句话', () => {
  const event = {
    site_name: '示例站', event_start_time: '2026-12-04T09:00:00', event_end_time: '2026-12-04T12:00:00',
    ai_event_type: '疑似仪器故障', ai_data_impact: '无数据影响', ai_suggested_level: 'P2',
    judgment_history: [
      { round: 1, completed_at: '2026-12-04T09:30:00', event_type: '数据异常待研判', data_impact: '待确认',
        final_response: '示例站09时起 PM2.5 持续偏低，原因待查。' },
      { round: 2, completed_at: '2026-12-04T10:00:00', event_type: '数据异常待研判', data_impact: '待确认',
        final_response: '示例站09时起 PM2.5 仍偏低，原因待查。' },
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
  assert.deepEqual([judgments[0].label, judgments[0].count, judgments[0].end, judgments[0].detail],
    // 更早的不同结论保留一句话（取该组最新一轮的文字），开头的站名去掉
    ['AI 研判 · 数据异常待研判', 2, Date.parse('2026-12-04T10:00:00'), '09时起 PM2.5 仍偏低，原因待查。'])
  assert.deepEqual([judgments[1].label, judgments[1].count, judgments[1].end, judgments[1].detail],
    ['AI 研判 · 疑似仪器故障', 3, Date.parse('2026-12-04T11:30:00'), ''])
  assert.equal(view.meta.type, '疑似仪器故障')
  assert.equal(view.meta.period, '12/04 09:00 – 12/04 12:00')
  // 图上最新一条事实是最后一轮研判；轮次 = 历史轮 + 当前轮
  assert.deepEqual(view.asOf, { time: '12/04 11:30', rounds: 5 })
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
  // 结论区只出一条完整意见（人工复核建议优先），不做三段拆分；sections 字段不再进结论区
  assert.equal(view.conclusion.length, 1)
  assert.equal(view.conclusion[0].label, '完整意见')
  assert.match(view.conclusion[0].text, /^建议检查采样泵/)
  assert.doesNotMatch(JSON.stringify(view), /测试人员|13800138000|https|照片|站房/)
  assert.equal(sanitizeText('正常结论。13800138000', new Set()), '正常结论。')
  assert.equal(sanitizeText('测试人员甲已到场', new Set(['测试人员甲'])), '')
})

test('完整意见与工作台同口径：复核建议优先，与结论相同视为未写，缺失时回退结论与结构化结果', () => {
  const event = { site_name: '示例站', event_start_time: time, ai_event_type: '疑似仪器故障', ai_data_impact: '无数据影响' }
  const both = pushView({ event, review: { summary: '研判为仪器故障，无数据影响。', comment: '建议检查采样泵并复测流量。' } }).conclusion
  assert.deepEqual(both, [{ label: '完整意见', text: '建议检查采样泵并复测流量。' }])
  const same = pushView({ event, review: { summary: '同一句话结论。', comment: '同一句话结论。' } }).conclusion
  assert.deepEqual(same, [{ label: '完整意见', text: '同一句话结论。' }])
  const onlySummary = pushView({ event, review: { summary: '只有一句话结论。' } }).conclusion
  assert.deepEqual(onlySummary, [{ label: '完整意见', text: '只有一句话结论。' }])
  // 无审核记录：回退本轮结构化结果的诊断备注与复核建议
  const structured = pushView({ event: { ...event, ai_structured_judgment: { diagnosis_note: '结构化诊断备注。', manual_review_suggestion: '结构化复核建议。' } } }).conclusion
  assert.deepEqual(structured, [{ label: '完整意见', text: '结构化复核建议。' }])
  // 都没有：结论区留空
  const empty = pushView({ event })
  assert.deepEqual(empty.conclusion, [])
  assert.equal(empty.summary, '')
})

test('正文不按字数截断：长文完整保留', () => {
  const long = '采样流量持续偏低。'.repeat(60)
  assert.equal(sanitizeText(long), long)
  const event = {
    site_name: '示例站', event_start_time: time,
    ai_diagnosis_note: long,
    clue_tags: [{ clue_id: '1', tag_name: '监测数据实时报警', tag_start_time: time, tag_object: `PM2.5小时值偏低。${long}` }],
  }
  const view = pushView({ event })
  assert.equal(view.conclusion[0].text, long)
  assert.equal(view.rows[0].detail, `PM2.5小时值偏低。${long}`)
})

test('时刻组不超过上限（16 组）时全部展示；同一时刻的条目先合并、不占名额', () => {
  const hour = 60 * minute
  const clueRow = (offset, i) => flowRow(offset, { kind: 'clue', iconKind: 'clue', icon: 'alert', label: `线索${i}`, detail: `事件${i}` })
  const within = bundleRows(Array.from({ length: 16 }, (_, i) => clueRow(i * hour, i)))
  assert.deepEqual([selectEntries(within).omitted, selectEntries(within).entries.length], [0, 16])
  const spaced = bundleRows(Array.from({ length: 18 }, (_, i) => clueRow(i * hour, i)))
  const selected = selectEntries(spaced)
  // 没有主线节点时等距抽取：首尾都留，中间均匀省
  assert.deepEqual([selected.omitted, selected.entries.length], [2, 16])
  assert.deepEqual(selected.omittedBy, [{ label: '线索4', count: 1 }, { label: '线索13', count: 1 }])
  const sameMoment = bundleRows(Array.from({ length: 18 }, (_, i) => clueRow(0, i)))
  assert.deepEqual([selectEntries(sameMoment).omitted, sameMoment.length], [0, 18])
})

test('超过上限时按整组取舍：必保触发与各轮研判，主线等距补齐，省略的组数与构成明示且间隔重算', () => {
  const step = 20 * minute
  const nodes = Array.from({ length: 20 }, (_, i) => ({ ...clue, title: `事件${i} ${i}时`, at: at + i * step, trigger: i === 2 }))
  nodes[5].kind = 'judgment'
  nodes[15].kind = 'judgment'
  const rows = pushRows(nodes)
  assert.equal(rows.length, 20)
  const { entries, omitted, omittedBy } = selectEntries(bundleRows(rows))
  // 触发之前的前两组是先行线索，让给触发之后的主线；主线 15 组放不下 13 个名额，等距省掉中间两组
  assert.equal(omitted, 4)
  assert.deepEqual(entries.map(entry => (entry.at - at) / step), [2, 3, 4, 5, 6, 8, 9, 10, 11, 12, 13, 15, 16, 17, 18, 19])
  assert.deepEqual(omittedBy, [{ label: '低值', count: 4 }])
  assert.equal(entries.filter(entry => entry.kind === 'judgment').length, 2)
  assert.ok(entries.some(entry => entry.trigger))
  assert.equal(entries[0].detail, '事件2 2时')
  assert.equal(entries.at(-1).detail, '事件19 19时')
  // 完整列表里相邻两组都只隔 20 分钟、不留白；省略中间组后 120→160、260→300 分钟这两处要按重算后的间隔留白
  assert.deepEqual(entries.map(entry => entry.gap), [false, false, false, false, false, true, false, false, false, false, false, true, false, false, false, false])
})

test('记录行同义合并：同名同义的数采、仪器行不限时间间隔合成一条，首个时刻入轴、「至」标到末次', () => {
  const instrument = (offset, title) => ({ kind: 'instrument', core: true, at: at + offset * minute, title })
  const rows = pushRows([
    instrument(0, 'PM10 · 采样流量'), instrument(5, 'PM2.5 · 采样流量'), instrument(10, 'PM10 · 采样流量'),
    instrument(35, 'PM10 · 采样流量'), instrument(180, 'PM10 · 采样流量'), instrument(181, 'PM10 · 采样流量'),
  ])
  assert.equal(rows.length, 2)
  const pm10 = rows.find(row => row.detail.startsWith('PM10'))
  assert.deepEqual([pm10.count, pm10.at - at, pm10.end - at], [5, 0, 181 * minute])
  assert.deepEqual([rows.find(row => row.detail.startsWith('PM2.5')).count, rows.find(row => row.detail.startsWith('PM2.5')).end],
    [1, null])
  // 数采正文末尾的记录时刻去掉（左列已有时间）；读数范围不同不算同一条
  const flow = pushRows([
    { kind: 'acquisition', core: true, at: at, title: '采样流量异常：当前值0.0000 L/min，超出范围[15.8~17.5] L/min（16:10）' },
    { kind: 'acquisition', core: true, at: at + 60 * minute, title: '采样流量异常：当前值0.0000 L/min，超出范围[15.8~17.5] L/min（17:15）' },
    { kind: 'acquisition', core: true, at: at + 2 * 60 * minute, title: '采样流量异常：当前值0.0000 L/min，超出范围[10~12] L/min（18:30）' },
  ])
  assert.equal(flow.length, 2)
  // sanitizeText 会在数字与单位之间插 NBSP 防拆行，断言前归一
  assert.deepEqual([flow[0].count, flow[0].detail.replace(/\u00a0/g, ' '), flow[0].end - at],
    [2, '采样流量异常：当前值0.0000 L/min，超出范围[15.8~17.5] L/min', 60 * minute])
  // 人的处置与工单类不合并
  const orders = pushRows([
    { kind: 'operation', core: true, at: at, action: 'archive_event', summary: '归档' },
    { kind: 'operation', core: true, at: at + 60 * minute, action: 'archive_event', summary: '归档' },
  ])
  assert.equal(orders.length, 2)
})

test('超预算时全天背景告警与恢复之后的行先让位：主线保住，省略提示给出构成', () => {
  const minuteOf = offset => at + offset * minute
  const nodes = [
    ...[8, 101, 242, 300, 380].map(offset => ({ kind: 'acquisition', core: true, at: minuteOf(offset), title: '【空调控制】等监测设备离线' })),
    { ...clue, type: '偏差报警', title: '07时偏差', at: minuteOf(420) },
    { ...clue, type: '偏差报警', title: '08时偏差', at: minuteOf(480) },
    { id: `chain:onset:${minuteOf(540)}`, kind: 'chain', stage: 'onset', core: true, at: minuteOf(540), note: '09时起六项小时数据缺失。' },
    ...Array.from({ length: 11 }, (_, i) => ({ kind: 'acquisition', core: true, at: minuteOf(550 + i * 10), title: `主线告警${i}` })),
    { id: `chain:recovered:${minuteOf(690)}`, kind: 'chain', stage: 'recovered', core: true, at: minuteOf(690), note: '11时30分数据恢复。' },
    ...['PM10 · 采样流量', 'PM2.5 · 采样流量', 'NO2 · 臭氧流量'].map((title, i) => ({ kind: 'instrument', core: true, at: minuteOf(720 + i * 60), title })),
  ]
  const rows = pushRows(nodes)
  const background = rows.find(row => row.detail.startsWith('【空调控制】'))
  assert.deepEqual([background.count, background.at - at, background.end - at], [5, 8 * minute, 380 * minute])
  // 两条偏差报警在 1 小时窗口内先合并成一行
  assert.equal(rows.filter(row => row.label === '偏差报警').length, 1)
  const { entries, omitted, omittedBy } = selectEntries(bundleRows(rows))
  // 18 组放不下：背景告警（档位最低）与恢复后中间一组让位；先行线索与主线全保
  assert.equal(omitted, 2)
  assert.deepEqual(omittedBy.map(item => item.label).sort(), ['仪器异常', '数采告警'])
  assert.deepEqual(entries.map(entry => entry.label),
    ['偏差报警', '异常开始', ...Array(11).fill('数采告警'), '数据恢复', '仪器异常', '仪器异常'])
  assert.ok(!entries.some(entry => entry.detail.startsWith('【空调控制】')))
})

test('结束时刻与开始同一分钟时不标「至」', () => {
  const [line, titleOnly, later] = bundleRows([
    flowRow(0, { detail: '甲', end: at + 20 * 1000 }),
    flowRow(0, { kind: 'door', iconKind: 'door', icon: 'door', label: '门禁记录', end: at + 40 * 1000 }),
    flowRow(0, { kind: 'door', iconKind: 'door', icon: 'door', label: '安防告警', end: at + 90 * 1000 }),
  ])
  assert.deepEqual([line.lines[0].until, titleOnly.until, later.until], ['', '', '至 09:01'])
})

test('小时趋势的纵轴刻度取整：顶刻度不低于峰值，步长取 1/2/2.5/5×10ⁿ', () => {
  assert.deepEqual([69, 95, 34, 1.23, 183, 11].map(niceTicks), [
    [75, 50, 25, 0], [100, 50, 0], [40, 20, 0], [1.5, 1, 0.5, 0], [200, 100, 0], [15, 10, 5, 0],
  ])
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

test('仪器状态报警：去掉与标题重复的规则名外壳，读数拆成参数、设备、读数与限值', () => {
  const shell = '报警：仪器状态超上下限报警（NO2-TE-42-转换炉温度的值为227.667℃，低于限定值【305.000】）'
  assert.deepEqual(alarmReading(shell, '仪器状态超上下限报警'),
    { name: '转换炉温度', device: 'NO2-TE-42', value: '227.667℃', limit: '低于限定值 305.000' })
  assert.deepEqual(alarmReading('PM10-TH-2002PM-采样流量的值为801.238 ml/min，超过限定值【800.000】', '任意标题'),
    { name: '采样流量', device: 'PM10-TH-2002PM', value: '801.238ml/min', limit: '超过限定值 800.000' })
})

test('仪器状态报警：规则名与标题不一致或格式对不上时保留原文，不硬拆', () => {
  const detail = '报警：仪器状态超上下限报警（NO2-TE-42-转换炉温度的值为227.667℃，低于限定值【305.000】）'
  assert.equal(alarmReading(detail, '别的规则'), null)
  assert.equal(alarmReading('PM2.5小时值 8μg/m3，低于预警阈值 15μg/m3', '监测数据实时报警'), null)
  assert.deepEqual(alarmReading('报警：数据恒值异常（SO2 连续 5 小时几乎不变）', '数据恒值异常'), { text: 'SO2 连续 5 小时几乎不变' })
  const event = {
    site_name: '示例站', event_start_time: time,
    clue_tags: [{ clue_id: '1', tag_name: '数据恒值异常', tag_start_time: time,
      tag_object: '示例站，2026-12-04 09时报警：数据恒值异常（SO2 连续 5 小时几乎不变）' }],
  }
  const row = pushView({ event }).rows.find(item => item.kind === 'clue')
  assert.deepEqual([row.label, row.detail, row.reading], ['数据恒值异常', 'SO2 连续 5 小时几乎不变', undefined])
})

test('线索正文去掉落单的右括号', () => {
  const event = {
    site_name: '示例站', event_start_time: time,
    clue_tags: [{ clue_id: '1', tag_name: '断数报警', tag_start_time: time,
      tag_object: '示例站，2026-12-04 09时至2026-12-04 08时六项监测物全部断数。）' }],
  }
  const row = pushView({ event }).rows.find(item => item.kind === 'clue')
  assert.equal(row.detail, '至2026-12-04 08时六项监测物全部断数。')
})

const minute = 60000
const flowRow = (offset, extra = {}) => ({
  kind: 'acquisition', iconKind: 'acquisition', icon: 'radio', at: at + offset, end: null, label: '数采告警', detail: '', count: 1, ...extra,
})

test('时间轴条目：同一时刻的相邻节点归为一组，同名同类的合成一条并逐行列出结束时刻', () => {
  const entries = bundleRows([
    flowRow(0, { detail: 'NO监测设备离线', end: at + 16 * minute }),
    flowRow(0, { detail: 'SO2监测设备离线', end: at + 17 * minute }),
    flowRow(0, { kind: 'clue', iconKind: 'clue', icon: 'alert', label: '负值或无效值', detail: 'NO2小时值 -2，出现负值' }),
    flowRow(20 * minute, { detail: '其他监测数据异常' }),
    flowRow(20 * minute, { detail: '其他监测数据异常' }),
    flowRow(3 * 60 * minute, { detail: '很晚的告警' }),
  ])
  assert.equal(entries.length, 4)
  assert.deepEqual(entries.map(entry => [entry.groupStart, entry.gap, entry.clock]), [[true, false, ''], [false, false, ''], [true, false, ''], [true, true, '']])
  assert.equal(entries[0].count, 2)
  assert.deepEqual(entries[0].lines.map(line => [line.text, line.until]), [['NO监测设备离线', '至 09:16'], ['SO2监测设备离线', '至 09:17']])
  assert.deepEqual([entries[1].label, entries[1].lines.length], ['负值或无效值', 1])
  assert.deepEqual([entries[2].count, entries[2].lines[0].count], [2, 2])
  assert.equal(entries[3].until, '')
})

test('时间轴条目：同文明细合并为一条并保留已知的结束时刻，读数不同则不合并', () => {
  const [flow, reading] = bundleRows([
    flowRow(0, { detail: 'SO2监测设备离线' }),
    flowRow(0, { detail: 'NO监测设备离线' }),
    flowRow(0, { detail: 'SO2监测设备离线', end: at + 16 * minute }),
    flowRow(0, { kind: 'clue', iconKind: 'clue', icon: 'alert', label: '仪器状态超上下限报警', detail: '甲读数为1', reading: { name: '甲' } }),
    flowRow(0, { kind: 'clue', iconKind: 'clue', icon: 'alert', label: '仪器状态超上下限报警', detail: '乙读数为2', reading: { name: '乙' } }),
  ])
  assert.equal(flow.count, 3)
  assert.deepEqual(flow.lines.map(line => [line.text, line.count, line.until]), [['SO2监测设备离线', 2, '至 09:16'], ['NO监测设备离线', 1, '']])
  assert.deepEqual([reading.count, reading.lines.map(line => line.reading.name)], [2, ['甲', '乙']])
})

test('时间轴条目：同组不同分钟标出分钟，间隔不足的组与同名远组不合并，跨日的结束时刻带日期', () => {
  const entries = bundleRows([
    flowRow(50 * 1000, { detail: '甲' }),
    flowRow(80 * 1000, { detail: '乙' }),
    flowRow(80 * 1000, { kind: 'door', iconKind: 'door', icon: 'door', label: '门禁记录', end: at + 10 * minute }),
    flowRow(29 * minute, { detail: '丙' }),
    flowRow(60 * minute, { detail: '丁' }),
  ])
  assert.deepEqual(entries.map(entry => [entry.groupStart, entry.gap, entry.clock]), [[true, false, ''], [false, false, '09:01'], [true, false, ''], [true, true, '']])
  assert.deepEqual([entries[0].count, entries[0].lines.map(line => line.text)], [2, ['甲', '乙']])
  assert.deepEqual([entries[1].until, entries[2].lines[0].text, entries[3].lines[0].text], ['至 09:10', '丙', '丁'])
  const [overnight] = bundleRows([flowRow(0, { detail: '甲', end: at + 24 * 60 * minute })])
  assert.equal(overnight.lines[0].until, '至 12/05 09:00')
})

test('没有明细的条目把结束时刻放在标题行', () => {
  const [entry] = bundleRows([flowRow(0, { kind: 'door', iconKind: 'door', icon: 'door', label: '门禁记录', end: at + 10 * minute })])
  assert.deepEqual([entry.lines.length, entry.until], [0, '至 09:10'])
})

test('等级与数据影响的强调色只认取值本身', () => {
  assert.deepEqual(['P1', 'P2', 'P3', '', '待研判'].map(levelTone), ['p1', 'p2', 'p3', '', ''])
  assert.deepEqual(['有数据影响', '无数据影响', '待确认', ''].map(impactTone), ['has', 'none', 'pending', ''])
  const view = pushView({ event: { event_start_time: time, ai_suggested_level: 'P1', ai_data_impact: '有数据影响' } })
  assert.deepEqual([view.meta.levelTone, view.meta.impactTone], ['p1', 'has'])
  assert.deepEqual(pushView({ event: {} }).entries, [])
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

test('同区没有其他省控站回退同市最近站时，对比曲线叫「同市对比」', () => {
  const event = {
    site_name: '示例站', site_id: '3093A', event_start_time: '2026-12-04T09:00:00',
    event_end_time: '2026-12-04T11:00:00', clue_tags: [],
  }
  const comparisonRows = [
    { timePoint: '2026-12-04 09:00:00', stationCode: '3092A', stationName: '同市对比站', pM2_5: 20 },
    { timePoint: '2026-12-04 10:00:00', stationCode: '3092A', stationName: '同市对比站', pM2_5: 22 },
  ]
  const build = scope => ({
    time_windows: {
      day: { start: '2026-12-04 00:00:00', end: '2026-12-04 23:59:59' },
      event: { start: '2026-12-04 09:00:00', end: '2026-12-04 11:00:00' },
    },
    collection_policy: { instrument_target_pollutants: ['PM2.5'] },
    sources: {
      monitoring: { status: 'success', data: { station_hour: { data: [{ timePoint: '2026-12-04 10:00:00', pM2_5: 8 }] } } },
      comparison: { status: 'success', comparison_scope: scope, data: comparisonRows },
    },
  })
  const fallback = pushView({ event, evidencePackage: build('same_city_nearest') })
  assert.equal(fallback.peerRelation, '同市对比')
  assert.equal(fallback.tracks[0].peers[0].relation, '同市对比')
  const district = pushView({ event, evidencePackage: build('same_district') })
  assert.equal(district.peerRelation, '同区对比')
  assert.equal(district.tracks[0].peers[0].relation, '同区对比')
  assert.equal(pushView({ event, evidencePackage: { sources: {} } }).peerRelation, '同区对比')
})
