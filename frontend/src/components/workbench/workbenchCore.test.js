import assert from 'node:assert/strict'
import { test } from 'node:test'

import {
  ALL_STAGES,
  blockedActionDraft,
  openActionDraftToken,
  LAYOUT_DEFAULTS,
  PLATFORM_CELL_CHROME,
  PLATFORM_FLEX_BASE,
  actionFieldOptions,
  actionFields,
  actionPayload,
  actionValuesValid,
  actionsColumnWidth,
  countByStage,
  defaultLayout,
  filterByStage,
  initialActionValues,
  layoutStorageKey,
  nextActionableId,
  nextId,
  normalizeItems,
  normalizeStageFilter,
  platformCellStyle,
  platformRowMinWidth,
  prevId,
  readLayout,
  sanitizeLayout,
  sortItems,
  visibleTabs,
  writeLayout
} from './workbenchCore.js'

const item = (subjectId, stage, occurredAt = '') => ({ subjectId, stage, occurredAt })

test('行内操作表单：reason 简写展开成字段，初始值与提交值按字段类型处理', () => {
  const reject = { key: 'fail', label: '不通过', reason: { label: '不通过原因', placeholder: '说明' } }
  assert.deepEqual(actionFields(reject), [
    { key: 'reason', type: 'textarea', label: '不通过原因', required: true, placeholder: '说明' }
  ])
  assert.deepEqual(actionFields({ key: 'pass', label: '通过' }), [])
  assert.deepEqual(initialActionValues(reject, { subjectId: 'a' }), { reason: '' })
  assert.equal(actionValuesValid(reject, { reason: '  ' }), false)
  assert.equal(actionValuesValid(reject, { reason: ' 需要补证 ' }), true)
  assert.deepEqual(actionPayload(reject, { reason: ' 需要补证 ' }), { reason: '需要补证' })

  const dispatch = {
    key: 'dispatch',
    label: '派单',
    fields: [
      { key: 'orderType', type: 'select', label: '类型', options: target => target.types, value: target => target.defaultType },
      { key: 'title', type: 'text', label: '标题', value: target => `${target.site}工单` },
      { key: 'note', type: 'textarea', label: '说明', required: false }
    ]
  }
  const target = { site: '甲站', types: [{ value: 'b', label: 'B' }, { value: 'a', label: 'A' }], defaultType: 'missing' }
  // 预设值不在选项里时落到第一个选项，不留一个显示空白的下拉框
  assert.deepEqual(initialActionValues(dispatch, target), { orderType: 'b', title: '甲站工单', note: '' })
  assert.equal(initialActionValues(dispatch, { ...target, defaultType: 'a' }).orderType, 'a')
  assert.equal(actionValuesValid(dispatch, { orderType: 'a', title: '', note: '' }), false)
  assert.equal(actionValuesValid(dispatch, { orderType: 'a', title: ' 标题 ', note: '' }), true)
  assert.deepEqual(actionPayload(dispatch, { orderType: 'a', title: ' 标题 ', note: '  说明  ' }), {
    orderType: 'a', title: '标题', note: '说明'
  })
  assert.deepEqual(actionFieldOptions({ options: { Middle: '中等', Urgent: '紧急' } }), [
    { value: 'Middle', label: '中等' }, { value: 'Urgent', label: '紧急' }
  ])
  assert.deepEqual(actionFieldOptions({ options: ['App', 'SMS'] }), [{ value: 'App', label: 'App' }, { value: 'SMS', label: 'SMS' }])
  assert.deepEqual(actionFieldOptions({}), [])
})

test('平台表格列宽：固定列的基准与下限都是放得下内容的宽度，弹性列可以收到下限', () => {
  const site = { key: 'site', label: '站点', width: 130 }
  const title = { key: 'title', label: '事件' }
  const actions = {
    key: '__actions', label: '操作',
    width: actionsColumnWidth([{ label: '派单' }, { label: '事件反馈' }, { label: '归档' }, { label: '详情' }])
  }
  // 固定列：基准 = 下限 = 内容宽度 + 单元格内边距与列线，行宽不够时也不收（收了内容就被截）
  assert.deepEqual(platformCellStyle(site), { flex: `${130 + PLATFORM_CELL_CHROME} 1 0px`, minWidth: `${130 + PLATFORM_CELL_CHROME}px` })
  // 操作列同理：按钮被裁掉就点不到了
  assert.deepEqual(platformCellStyle(actions), { flex: `${210 + PLATFORM_CELL_CHROME} 1 0px`, minWidth: `${210 + PLATFORM_CELL_CHROME}px` })
  // 弹性列（标题）：按默认基准参与分摊，行宽不够时收到下限为止
  assert.deepEqual(platformCellStyle(title), {
    flex: `${PLATFORM_FLEX_BASE + PLATFORM_CELL_CHROME} 1 0px`, minWidth: '160px'
  })
  // 弹性列也收到下限时的行宽：固定列下限 + 弹性列下限，比这还窄就整行横向滚动
  assert.equal(platformRowMinWidth([site, title, actions]), 130 + 210 + 160 + 2 * PLATFORM_CELL_CHROME)
  assert.equal(platformRowMinWidth([]), 0)
})

test('默认视图不含已结束，阶段筛选只留对应阶段，all 显示全部', () => {
  const items = [item('a', 'review'), item('b', 'done'), item('c', 'working')]
  assert.deepEqual(filterByStage(items, '').map(row => row.subjectId), ['a', 'c'])
  assert.deepEqual(filterByStage(items, 'done').map(row => row.subjectId), ['b'])
  assert.deepEqual(filterByStage(items, ALL_STAGES).map(row => row.subjectId), ['a', 'b', 'c'])
})

test('排序先按阶段置顶顺序，同阶段按时间倒序，时间无法解析的排最后', () => {
  const items = [
    item('done', 'done', '2026-12-05T10:00:00Z'),
    item('queued-old', 'queued', '2026-12-01T00:00:00Z'),
    item('review-late', 'review', '2026-12-03T00:00:00Z'),
    item('queued-unknown', 'queued', ''),
    item('blocked', 'blocked', '2026-12-02T00:00:00Z'),
    item('review-early', 'review', '2026-12-04T00:00:00Z'),
    item('queued-new', 'queued', '2026-12-05T00:00:00Z')
  ]
  assert.deepEqual(sortItems(items).map(row => row.subjectId), [
    'review-early', 'review-late', 'blocked', 'queued-new', 'queued-old', 'queued-unknown', 'done'
  ])
})

test('归一化补全字段，并用场景函数映射阶段与来源', () => {
  const items = normalizeItems(
    [{ subjectId: ' FA123 ', title: '故障工单', site: '站点A', occurredAt: '2026-12-05T00:00:00Z' }],
    { stageOf: () => 'review', sourceOf: () => 'manual' }
  )
  assert.deepEqual(items, [{
    subjectId: 'FA123', title: '故障工单', site: '站点A', occurredAt: '2026-12-05T00:00:00Z', stage: 'review', source: 'manual'
  }])
  assert.deepEqual(normalizeItems([{ subjectId: 'x' }], { stageOf: () => 'done' }), [
    { subjectId: 'x', title: '', site: '', occurredAt: '', stage: 'done', source: '' }
  ])
})

test('缺字段、阶段或来源不合法、编号重复时直接报错，不静默丢行', () => {
  assert.throws(() => normalizeItems([{ title: '没有编号' }], { stageOf: () => 'review' }), /缺少 subjectId/)
  assert.throws(() => normalizeItems([{ subjectId: 'a' }], { stageOf: () => 'pending' }), /阶段 "pending" 不合法/)
  assert.throws(
    () => normalizeItems([{ subjectId: 'a' }], { stageOf: () => 'review', sourceOf: () => 'robot' }),
    /来源 "robot" 不合法/
  )
  assert.throws(() => normalizeItems([{ subjectId: 'a' }, { subjectId: 'a' }], { stageOf: () => 'review' }), /subjectId 重复/)
  assert.throws(() => normalizeItems(null, { stageOf: () => 'review' }), /不是数组/)
})

test('上一条/下一条按显示顺序移动且不循环', () => {
  const items = [item('a', 'review'), item('b', 'review'), item('c', 'working')]
  assert.equal(nextId(items, null), 'a')
  assert.equal(nextId(items, 'a'), 'b')
  assert.equal(nextId(items, 'c'), null)
  assert.equal(nextId(items, 'zzz'), null)
  assert.equal(prevId(items, null), null)
  assert.equal(prevId(items, 'a'), null)
  assert.equal(prevId(items, 'b'), 'a')
})

test('处置后进入下一条仍等人的项：队尾没有就回到队首，但不回到刚处置的那一条', () => {
  const items = [item('a', 'review'), item('b', 'working'), item('c', 'review'), item('d', 'queued')]
  assert.equal(nextActionableId(items, 'a'), 'c')
  assert.equal(nextActionableId(items, 'c'), 'a')
  assert.equal(nextActionableId(items, 'b'), 'c')
  assert.equal(nextActionableId([item('only', 'review'), item('other', 'done')], 'only'), null)
  assert.equal(nextActionableId([item('a', 'review'), item('x', 'review')], 'missing'), 'a')
})

test('页签按当前项过滤，没有当前项时为空', () => {
  const tabs = [{ id: 'a', label: 'A' }, { id: 'b', label: 'B', when: row => row.source === 'rerun' }]
  assert.deepEqual(visibleTabs(tabs, null), [])
  assert.deepEqual(visibleTabs(tabs, item('x', 'review')).map(tab => tab.id), ['a'])
  assert.deepEqual(visibleTabs(tabs, { ...item('x', 'review'), source: 'rerun' }).map(tab => tab.id), ['a', 'b'])
  assert.deepEqual(visibleTabs(undefined, item('x', 'review')), [])
})

test('阶段筛选值只接受空、all 或五个阶段之一', () => {
  assert.equal(normalizeStageFilter(''), '')
  assert.equal(normalizeStageFilter(undefined), '')
  assert.equal(normalizeStageFilter('review'), 'review')
  assert.equal(normalizeStageFilter('all'), 'all')
  assert.throws(() => normalizeStageFilter('finished'), /未知的阶段筛选值/)
})

test('各阶段计数', () => {
  assert.deepEqual(countByStage([item('a', 'review'), item('b', 'review'), item('c', 'done')]), {
    review: 2, blocked: 0, working: 0, queued: 0, done: 1
  })
})

test('布局只认已知字段并夹到合法区间', () => {
  assert.deepEqual(sanitizeLayout(null), { ...LAYOUT_DEFAULTS })
  assert.deepEqual(sanitizeLayout([1, 2]), { ...LAYOUT_DEFAULTS })
  assert.deepEqual(
    sanitizeLayout({ queueWidth: 10, sideWidth: 99999, queueCollapsed: 'yes', extra: 1 }),
    { queueWidth: 220, sideWidth: 720, queueCollapsed: false, conversationBall: { x: 24, y: 180 } }
  )
  assert.deepEqual(
    sanitizeLayout({ queueWidth: '400.6', queueCollapsed: true }),
    {
      queueWidth: 401,
      queueCollapsed: true,
      sideWidth: LAYOUT_DEFAULTS.sideWidth,
      conversationBall: { x: 24, y: 180 }
    }
  )
})

test('对话浮球的位置随布局记忆：旧的存储里没有它时取默认，坏值被夹回', () => {
  assert.deepEqual(sanitizeLayout({}).conversationBall, { x: 24, y: 180 })
  assert.deepEqual(sanitizeLayout({ conversationBall: { x: '96.6', y: 40 } }).conversationBall, { x: 97, y: 40 })
  assert.deepEqual(sanitizeLayout({ conversationBall: { x: -5, y: 'abc' } }).conversationBall, { x: 8, y: 180 })
  assert.deepEqual(sanitizeLayout({ conversationBall: 'nope' }).conversationBall, { x: 24, y: 180 })
})

test('每次给出的默认布局互不共用同一个浮球位置对象', () => {
  const first = defaultLayout()
  const second = readLayout({ getItem: () => null }, 'wb')
  first.conversationBall.x = 500
  assert.equal(second.conversationBall.x, 24)
  assert.equal(sanitizeLayout(null).conversationBall.x, 24)
})

test('布局读写经存储往返，内容损坏或存储不可用时退回默认值', () => {
  const store = new Map()
  const storage = { getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value) }
  const ball = { x: 96, y: 240 }
  writeLayout(storage, 'wb', { queueWidth: 333.4, queueCollapsed: true, sideWidth: 500, conversationBall: ball })
  assert.equal(
    store.get(layoutStorageKey('wb')),
    JSON.stringify({ queueWidth: 333, queueCollapsed: true, sideWidth: 500, conversationBall: { x: 96, y: 240 } })
  )
  assert.deepEqual(readLayout(storage, 'wb'), { queueWidth: 333, queueCollapsed: true, sideWidth: 500, conversationBall: { x: 96, y: 240 } })
  assert.deepEqual(readLayout(storage, 'other'), { ...LAYOUT_DEFAULTS })

  // 升级前存下的布局没有浮球位置：读出来时补默认值，其余保持不变。
  store.set(layoutStorageKey('old'), JSON.stringify({ queueWidth: 400, queueCollapsed: true, sideWidth: 500 }))
  assert.deepEqual(readLayout(storage, 'old'), { queueWidth: 400, queueCollapsed: true, sideWidth: 500, conversationBall: { x: 24, y: 180 } })

  store.set(layoutStorageKey('wb'), '{broken')
  assert.deepEqual(readLayout(storage, 'wb'), { ...LAYOUT_DEFAULTS })

  const denied = {
    getItem() { throw new Error('denied') },
    setItem() { throw new Error('quota') }
  }
  assert.doesNotThrow(() => writeLayout(denied, 'wb', LAYOUT_DEFAULTS))
  assert.deepEqual(readLayout(denied, 'wb'), { ...LAYOUT_DEFAULTS })
})

test('action draft gate binds AI prefill to its opening version', () => {
  const action = {
    draftToken: item => item.prefill ? item.version : null,
    draftBlocked: (item, token) =>
      token != null && String(token) !== String(item.version)
        ? '版本已更新，旧 AI 预填不能提交'
        : ''
  }
  // 无预填（纯人工表单）不产生 token，也不拦截。
  assert.equal(openActionDraftToken(action, { prefill: '', version: 2 }), null)
  assert.equal(blockedActionDraft(action, { prefill: '', version: 2 }, null), '')
  // 打开时有预填：版本未变放行，版本变化阻断。
  const token = openActionDraftToken(action, { prefill: 'AI 草稿', version: 1 })
  assert.equal(token, 1)
  assert.equal(blockedActionDraft(action, { prefill: 'AI 草稿', version: 1 }, token), '')
  assert.match(
    blockedActionDraft(action, { prefill: 'AI 草稿', version: 2 }, token),
    /版本已更新/
  )
  // 未声明门禁的动作不受影响。
  assert.equal(openActionDraftToken({}, {}), null)
  assert.equal(blockedActionDraft({}, {}, 'any'), '')
})

test('action draft gate re-resolves the current queue object before submit', () => {
  const action = {
    draftToken: () => '1',
    draftBlocked: (item, token, currentItem) =>
      currentItem == null ? '目标已移出或无法核实' : (String(currentItem.version) !== String(token) ? '版本已变' : '')
  }
  assert.match(blockedActionDraft(action, { subjectId: 'A' }, '1', null), /无法核实/)
  assert.match(blockedActionDraft(action, { subjectId: 'A' }, '1', { subjectId: 'A', version: 2 }), /版本已变/)
  assert.equal(blockedActionDraft(action, { subjectId: 'A' }, '1', { subjectId: 'A', version: 1 }), '')
})
