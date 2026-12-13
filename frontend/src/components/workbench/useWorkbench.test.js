import assert from 'node:assert/strict'
import { test } from 'node:test'
import { nextTick } from 'vue'

import { LAYOUT_DEFAULTS } from './workbenchCore.js'
import { useWorkbench } from './useWorkbench.js'

const WorkSurface = { render() {} }
const DetailTab = { render() {} }

const row = (subjectId, stage, extra = {}) => ({ subjectId, stage, ...extra })

function createWorkbench(overrides = {}) {
  return useWorkbench({
    id: 'demo',
    title: '演示',
    queue: {
      fetch: async () => ({ items: [] }),
      stageOf: item => item.stage,
      sourceOf: item => item.source
    },
    work: { component: WorkSurface },
    ...overrides
  }, { storage: null })
}

function workbenchOver(rows) {
  return createWorkbench({
    queue: { fetch: async () => ({ items: rows.map(item => ({ ...item })) }), stageOf: item => item.stage }
  })
}

const ids = workbench => workbench.visibleItems.map(item => item.subjectId)

test('加载后按阶段排序并选中队首，统计各阶段数量', async () => {
  const workbench = workbenchOver([row('a', 'done'), row('b', 'working'), row('c', 'review')])
  await workbench.load()
  assert.deepEqual(ids(workbench), ['c', 'b'])
  assert.equal(workbench.currentId, 'c')
  assert.equal(workbench.total, 3)
  assert.equal(workbench.position, 1)
  assert.deepEqual(workbench.counts, { review: 1, blocked: 0, working: 1, queued: 0, done: 1 })
})

test('只有切到已结束才看到已结束的项', async () => {
  const workbench = workbenchOver([row('a', 'done'), row('b', 'review')])
  await workbench.load()
  assert.deepEqual(ids(workbench), ['b'])
  await workbench.setStageFilter('done')
  assert.deepEqual(ids(workbench), ['a'])
  assert.equal(workbench.currentId, 'a')
  await workbench.setStageFilter('')
  assert.equal(workbench.currentId, 'b')
})

test('上一条/下一条在队列内移动，两端不可再移', async () => {
  const workbench = workbenchOver([row('a', 'review'), row('b', 'review'), row('c', 'working')])
  await workbench.load()
  assert.equal(workbench.hasPrev, false)
  await workbench.next()
  assert.equal(workbench.currentId, 'b')
  await workbench.next()
  assert.equal(workbench.currentId, 'c')
  assert.equal(workbench.hasNext, false)
  await workbench.next()
  assert.equal(workbench.currentId, 'c')
  await workbench.prev()
  assert.equal(workbench.currentId, 'b')
  await workbench.prev()
  await workbench.prev()
  assert.equal(workbench.currentId, 'a')
})

test('处置后进入刚处置那条之后下一条仍等人的项，而不是简单回到队首', async () => {
  const rows = [row('a', 'working'), row('b', 'review'), row('c', 'review'), row('d', 'review')]
  const workbench = workbenchOver(rows)
  await workbench.load()
  workbench.select('c')
  rows.find(item => item.subjectId === 'c').stage = 'done'
  await workbench.onDecided({ action: 'confirm' })
  assert.deepEqual(ids(workbench), ['b', 'd', 'a'])
  assert.equal(workbench.currentId, 'd')
})

test('只剩一条待处理时处置后落到队列剩余的首位', async () => {
  const rows = [row('only', 'review'), row('other', 'working')]
  const workbench = workbenchOver(rows)
  await workbench.load()
  rows[0].stage = 'done'
  await workbench.onDecided({})
  assert.deepEqual(ids(workbench), ['other'])
  assert.equal(workbench.currentId, 'other')
})

test('场景可以用 afterDecide 改写处置后的去向', async () => {
  const received = []
  const rows = [row('a', 'review'), row('b', 'review')]
  const workbench = createWorkbench({
    queue: { fetch: async () => ({ items: rows.map(item => ({ ...item })) }), stageOf: item => item.stage },
    afterDecide: async (item, result) => {
      received.push([item.subjectId, result])
      return { advance: false }
    }
  })
  await workbench.load()
  await workbench.onDecided({ action: 'reject' })
  assert.deepEqual(received, [['a', { action: 'reject' }]])
  assert.equal(workbench.currentId, 'a')
  assert.equal(workbench.deciding, false)
})

test('取数失败时保留上一次的列表并显式报错', async () => {
  let failing = false
  const workbench = createWorkbench({
    queue: {
      fetch: async () => {
        if (failing) throw new Error('网络异常')
        return { items: [row('a', 'review')] }
      },
      stageOf: item => item.stage
    }
  })
  await workbench.load()
  failing = true
  await workbench.load()
  assert.equal(workbench.error, '网络异常')
  assert.deepEqual(ids(workbench), ['a'])
  assert.equal(workbench.currentId, 'a')
  assert.equal(workbench.loading, false)
})

test('后台刷新保留刚处置或已移出当前页的详情，手动换项正常', async () => {
  let finishRefresh
  let wait = false
  let rows = [row('a', 'review'), row('b', 'review'), row('c', 'review')]
  const workbench = createWorkbench({
    queue: {
      fetch: async () => wait ? new Promise(resolve => { finishRefresh = resolve }) : { items: rows },
      stageOf: item => item.stage
    }
  })
  await workbench.load()
  rows = [row('b', 'review'), row('c', 'review')]
  await workbench.load({ retainSelection: true })
  assert.deepEqual(ids(workbench), ['b', 'c'])
  assert.equal(workbench.currentItem.subjectId, 'a')
  workbench.select('c')
  assert.equal(workbench.currentItem.subjectId, 'c')

  wait = true
  const refresh = workbench.load({ retainSelection: true })
  workbench.select('b')
  finishRefresh({ items: [row('c', 'review')] })
  await refresh
  assert.equal(workbench.currentItem.subjectId, 'b')
  wait = false
  await workbench.setStageFilter('done')
  assert.equal(workbench.currentItem, null)
})

test('先发后到的取数结果被丢弃', async () => {
  let resolveSlow
  const workbench = createWorkbench({
    queue: {
      fetch: ({ filters }) => (filters.slow
        ? new Promise(resolve => { resolveSlow = resolve })
        : Promise.resolve({ items: [row('fast', 'review')] })),
      stageOf: item => item.stage
    }
  })
  const slow = workbench.setFilters({ slow: true })
  await workbench.setFilters({ slow: false })
  assert.deepEqual(ids(workbench), ['fast'])
  assert.equal(workbench.loading, false)

  resolveSlow({ items: [row('slow', 'review')] })
  await slow
  assert.deepEqual(ids(workbench), ['fast'])
  assert.equal(workbench.loading, false)
})

test('页签随当前项变化，对新的项不可用时自动关闭', async () => {
  const workbench = createWorkbench({
    queue: {
      fetch: async () => ({ items: [row('a', 'review', { source: 'rerun' }), row('b', 'review')] }),
      stageOf: item => item.stage,
      sourceOf: item => item.source
    },
    tabs: [{ id: 'history', label: '历史', component: DetailTab, when: item => item.source === 'rerun' }]
  })
  await workbench.load()
  workbench.openTab('history')
  assert.equal(workbench.activeTab.id, 'history')

  workbench.select('b')
  await nextTick()
  assert.deepEqual(workbench.tabs, [])
  assert.equal(workbench.activeTabId, null)

  workbench.openTab('history')
  assert.equal(workbench.activeTabId, null)
  workbench.closeTab()
  assert.equal(workbench.activeTab, null)
})

test('页签可以随带上下文打开；换了工作项、页签不可用或关闭后上下文清空', async () => {
  const workbench = createWorkbench({
    queue: {
      fetch: async () => ({
        items: [row('a', 'review', { source: 'rerun' }), row('b', 'review'), row('c', 'review', { source: 'rerun' })]
      }),
      stageOf: item => item.stage,
      sourceOf: item => item.source
    },
    tabs: [
      { id: 'history', label: '历史', component: DetailTab, when: item => item.source === 'rerun' },
      { id: 'notes', label: '备注', component: DetailTab }
    ]
  })
  await workbench.load()
  assert.equal(workbench.tabPayload, null)

  workbench.openTab('history', { round: 2 })
  assert.equal(workbench.activeTab.id, 'history')
  assert.equal(workbench.tabPayload.round, 2)

  // 上下文属于打开时的那个工作项：换了项就清空，即使页签对新项仍然可用
  workbench.openTab('notes', { note: 'x' })
  workbench.select('b')
  await nextTick()
  assert.equal(workbench.activeTab.id, 'notes')
  assert.equal(workbench.tabPayload, null)

  // 换到页签不可用的项：页签关闭，上下文一并清空
  workbench.select('a')
  await nextTick()
  workbench.openTab('history', { round: 1 })
  workbench.select('b')
  await nextTick()
  assert.equal(workbench.activeTab, null)
  assert.equal(workbench.tabPayload, null)

  workbench.openTab('notes', { note: 'y' })
  workbench.closeTab()
  assert.equal(workbench.tabPayload, null)

  // 没有声明的页签打不开，也不会留下上下文
  workbench.openTab('missing', { note: 'z' })
  assert.equal(workbench.activeTabId, null)
  assert.equal(workbench.tabPayload, null)
})

test('队列到页尾时翻到下一页，回到页首时翻回上一页', async () => {
  const all = Array.from({ length: 60 }, (_, index) => row(`r${String(index).padStart(2, '0')}`, 'review'))
  const workbench = createWorkbench({
    queue: {
      fetch: async ({ offset, limit }) => ({ items: all.slice(offset, offset + limit), total: all.length }),
      stageOf: item => item.stage
    }
  })
  await workbench.load()
  assert.equal(workbench.page, 1)
  assert.equal(workbench.visibleItems.length, 50)
  assert.equal(workbench.pageCount, 2)

  workbench.select('r49')
  await workbench.next()
  assert.equal(workbench.page, 2)
  assert.equal(workbench.visibleItems.length, 10)
  assert.equal(workbench.currentId, 'r50')

  await workbench.prev()
  assert.equal(workbench.page, 1)
  assert.equal(workbench.currentId, 'r49')
})

test('重新取数后当前页已不存在时回到末页，不停在空页上', async () => {
  let all = Array.from({ length: 60 }, (_, index) => row(`r${String(index).padStart(2, '0')}`, 'review'))
  const workbench = createWorkbench({
    queue: {
      fetch: async ({ offset, limit }) => ({ items: all.slice(offset, offset + limit), total: all.length }),
      stageOf: item => item.stage
    }
  })
  await workbench.load()
  workbench.select('r49')
  await workbench.next()
  assert.equal(workbench.page, 2)

  // 停在末页时处置完了这一页的项（或别处归档、日期条件滚动了），前面的页还有项
  all = all.slice(0, 50)
  await workbench.load()
  assert.equal(workbench.page, 1)
  assert.equal(workbench.visibleItems.length, 50)
  assert.equal(workbench.currentId, 'r00')
  assert.equal(workbench.loading, false)
})

test('场景给出的各阶段数量优先于本页统计，total 缺省取本页条数', async () => {
  const reported = createWorkbench({
    queue: {
      fetch: async () => ({ items: [row('a', 'review')], total: 120, counts: { review: 7, done: 90 } }),
      stageOf: item => item.stage
    }
  })
  await reported.load()
  assert.equal(reported.total, 120)
  assert.equal(reported.counts.review, 7)
  assert.equal(reported.counts.done, 90)
  assert.equal(reported.counts.working, 0)

  const plain = workbenchOver([row('a', 'review'), row('b', 'review')])
  await plain.load()
  assert.equal(plain.total, 2)
})

test('布局按工作台记忆', () => {
  const store = new Map()
  const storage = { getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value) }
  const options = { storage }
  const first = useWorkbench({ id: 'layout-demo', queue: { stageOf: () => 'review' }, work: {} }, options)
  first.setLayout({ queueWidth: 300, queueCollapsed: true })
  first.toggleQueue()

  const second = useWorkbench({ id: 'layout-demo', queue: { stageOf: () => 'review' }, work: {} }, options)
  assert.deepEqual({ ...second.layout }, {
    queueWidth: 300, queueCollapsed: false, sideWidth: 420, conversationBall: { x: 24, y: 180 }
  })
  second.resetLayout()
  assert.equal(second.layout.queueWidth, LAYOUT_DEFAULTS.queueWidth)
  assert.equal(JSON.parse(store.get('workbench.layout.v1.layout-demo')).queueWidth, LAYOUT_DEFAULTS.queueWidth)
})


test('筛选项的 initial 作为默认条件；带编号直达某工作项时不叠加默认', async () => {
  const calls = []
  const definition = {
    id: 'demo', title: '演示',
    queue: {
      filters: [
        { key: 'keyword', type: 'text' },
        { key: 'dateRange', type: 'dateRange', initial: () => ({ start: '2026-12-06', end: '2026-12-12' }) },
        { key: 'site', type: 'select', initial: '全部' }
      ],
      fetch: async ({ filters }) => { calls.push(filters); return { items: [] } },
      stageOf: item => item.stage
    },
    work: { component: WorkSurface }
  }
  // 普通进入：initial 求值后作为默认筛选，没声明的不补；改筛选只动被改的键
  const plain = useWorkbench(definition, { storage: null })
  await plain.load()
  assert.deepEqual(calls.at(-1), { dateRange: { start: '2026-12-06', end: '2026-12-12' }, site: '全部' })
  await plain.setFilters({ keyword: 'FA-1' })
  assert.deepEqual(calls.at(-1), { keyword: 'FA-1', dateRange: { start: '2026-12-06', end: '2026-12-12' }, site: '全部' })
  // 清空时间后可以看到更早的
  await plain.setFilters({ dateRange: { start: '', end: '' } })
  assert.deepEqual(calls.at(-1).dateRange, { start: '', end: '' })
  // 带编号直达某工作项：不叠加默认，目标不会被默认时间范围筛掉
  const direct = useWorkbench(definition, { storage: null, initialFilters: { keyword: 'FA-1', subjectId: 'FA-1' }, initialStage: 'all' })
  await direct.load()
  assert.deepEqual(calls.at(-1), { keyword: 'FA-1', subjectId: 'FA-1' })
})

test('cross-stage filters and a specific stage replace one another', async () => {
  const wb = createWorkbench({ queue: {
    filters: [{ key: 'exceptions', resetStage: true }],
    fetch: async () => ({ items: [] })
  } })
  await wb.setStageFilter('done')
  await wb.setFilters({ exceptions: 'blocked' })
  assert.equal(wb.stageFilter, '')
  await wb.setStageFilter('working')
  assert.equal(wb.filters.exceptions, '')
})
