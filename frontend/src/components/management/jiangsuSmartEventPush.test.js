import test from 'node:test'
import assert from 'node:assert/strict'
import { pushRows, pushView } from './jiangsuSmartEventPush.js'

const time = '2026-12-04T09:00:00'
const at = Date.parse(time)
const clue = { kind: 'clue', type: '低值', core: true, title: 'PM10小时值3', at }

test('仅归并连续同规则同因子线索，保留最新读数、次数与区间', () => {
  const { rows } = pushRows([clue, { ...clue, at: at + 3600000, title: 'PM10小时值4' },
    { ...clue, at: at + 3600000, title: 'PM2.5小时值4' }, { ...clue, at: at + 7200000 },
    { ...clue, at: at + 14400000 }])
  assert.equal(rows.length, 4)
  assert.equal(rows[0].count, 2)
  assert.equal(rows[0].end, at + 3600000)
  assert.equal(rows[0].detail, 'PM10小时值4')
})

test('安防、门禁和相关线索不输出原始媒体、身份和链接', () => {
  const event = { event_start_time: time, clue_tags: [
    { clue_id: 'a', tag_name: '安防告警', tag_object: '测试姓名', tag_start_time: time },
  ], ai_diagnosis_note: '门禁 测试姓名 https://example.org/a.jpg' }
  const evidencePackage = { sources: {
    door: { data: [{ time, personName: '测试姓名' }] },
    video: { data: [{ time, camera_name: '测试摄像头', image_path: 'secret.jpg' }] },
  } }
  const result = pushView({ event, evidencePackage })
  assert.equal(result.rows.length, 3)
  assert.doesNotMatch(JSON.stringify(result), /测试|secret|https/)
  event.ai_diagnosis_note = '测试姓名已到场'
  assert.equal(pushView({ event, evidencePackage }).summary, '')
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
})
