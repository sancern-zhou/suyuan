import { expect, test } from 'playwright/test'

// 江苏两个场景工作台的验收：选一条 → 看证据 → 决策 → 自动进入下一条，全程不离开工作台；
// 以及两个详情面板在工作台之外保持原有呈现。接口按后端契约模拟：列表接口只返回基础字段
// （没有 sections），人工处置的校验规则与 services/task_review.py 的 decide_review 一致。

const LIST_KEYS = ['review_id', 'task_id', 'task_name', 'execution_id', 'category', 'title', 'summary',
  'status', 'updated_at', 'version', 'subject_id', 'decision', 'review_basis', 'data_impact']
const DECISION_LABELS = { approve: '建议通过', reject: '建议退回', needs_evidence: '需要补证', needs_action: '需要处置' }
const at = hour => `2026-12-05T${String(hour).padStart(2, '0')}:00:00+08:00`
const listShape = record => Object.fromEntries(LIST_KEYS.filter(key => key in record).map(key => [key, record[key]]))
const EXPECTED_4XX = ['/decision', '/video-image']

function makeReview({ category, subjectId, title, site, hour, decision, comment, dataImpact = [], level }) {
  return {
    review_id: `review_${subjectId}`, task_id: `task_${category}`, task_name: category,
    execution_id: `run_${subjectId}`, category, subject_id: subjectId, title, site_name: site,
    summary: comment, status: 'pending_review', version: 1, decision, comment,
    review_basis: ['SOP-01'], checks: [], data_impact: dataImpact, evidence: [], actions: [],
    sections: [{ title: category === '工单审核' ? '故障事实' : '事件类型与等级', fields: [
      { label: '申报情况', value: '运维已填报处理反馈' },
      { key: 'suggested_level', label: '建议等级', value: level || 'P2' }
    ] }],
    updated_at: at(hour), human_decision: null
  }
}

// 与后端 decide_review 相同的三条校验：版本一致、退回必填意见、涉及剔除必须核验区间。
function applyDecision(record, body) {
  if (body.version !== record.version) return '结果已更新，请刷新后审核'
  if (body.action === 'reject' && !String(body.comment || '').trim()) return '退回工单必须填写审核意见说明原因'
  const excludes = [...record.data_impact, ...body.data_impact].some(item => ['exclude', 'partial_exclude'].includes(item.decision))
  if (body.action === 'confirm' && excludes && !body.intervals_confirmed) return '涉及数据剔除，必须人工核验时间区间与合理性'
  record.status = body.action === 'confirm' ? 'archived' : 'rejected'
  record.human_decision = { ...body, actor: { username: '审核员' }, occurred_at: at(12) }
  record.version += 1
  record.updated_at = at(12)
  return null
}

// 一条审核结果同时对应三种视图：列表行、详情记录，以及项目侧的业务对象（证据包 / 事件）。
function world() {
  const records = [
    makeReview({
      category: '工单审核', subjectId: 'FA-3', title: '兴化站 自动质控跨度不合格工单审核', site: '兴化站', hour: 11,
      decision: 'reject', comment: '首检跨度不合格，建议退回并修正剔除申报。',
      dataImpact: [{ pollutant: 'NO', station_code: 'XH', granularity: 'hour', decision: 'keep', basis: '无数据影响' }]
    }),
    makeReview({
      category: '工单审核', subjectId: 'FA-2', title: '靖江站 故障期间数据缺失工单审核', site: '靖江站', hour: 10,
      decision: 'approve', comment: '申报的故障时段与监测曲线一致，建议归档并剔除受影响时段。',
      dataImpact: [{ pollutant: 'SO2', station_code: 'JJ', granularity: 'hour', decision: 'partial_exclude',
        start: '2026-12-04T08:00:00+08:00', end: '2026-12-04T10:00:00+08:00', basis: '期间污染物浓度归零', boundary_sources: ['小时值'] }]
    }),
    makeReview({
      category: '工单审核', subjectId: 'FA-1', title: '泰兴站 采样管路堵塞工单审核', site: '泰兴站', hour: 9,
      decision: 'needs_evidence', comment: '缺少恢复复测记录，需要补证。'
    }),
    makeReview({
      category: '智能事件', subjectId: 'EVT-2', title: '靖江站疑似仪器故障', site: '靖江站', hour: 11,
      decision: 'approve', comment: 'SO2 与 NO 同步归零且站房温度异常，判定为仪器故障，无数据影响。', level: 'P3'
    }),
    makeReview({
      category: '智能事件', subjectId: 'EVT-1', title: '泰兴站疑似站房环境影响', site: '泰兴站', hour: 10,
      decision: 'needs_action', comment: 'PM10 突升与站房门禁记录同时出现，建议派单现场核查。', level: 'P2'
    })
  ]
  return { records, decisions: [], packRequests: {}, eventRequests: {}, resultQueries: [], sessionRequests: [], resourceRequests: [], analyzeCalls: [] }
}

// 会话消息：用户提问、过程消息（页签不展开）、助手结论。
const conversationOf = sessionId => [
  { sequence_number: 1, type: 'user', content: `请审核 ${sessionId} 对应的业务对象` },
  { sequence_number: 2, type: 'thought', content: '先看证据包' },
  { sequence_number: 3, type: 'final', content: '**结论**：申报与曲线一致，建议归档。' }
]

// 事件任务卡片：每一轮研判一张。EVT-1 跑过两轮（第一轮失败），EVT-2 一轮。
const eventCards = {
  'EVT-1': [
    { task_id: 'task:evt1-r1', event_id: 'EVT-1', task_type: 'ai_judgment', scheduled_task_id: 'sched-ai',
      title: 'AI研判：泰兴站疑似站房环境影响', status: '执行失败', execution_id: 'run_EVT-1-r1',
      created_at: at(8), updated_at: at(8), automatic_attempts: 3, retry_exhausted: true },
    { task_id: 'task:evt1-r2', event_id: 'EVT-1', task_type: 'ai_judgment', scheduled_task_id: 'sched-ai',
      title: 'AI研判：泰兴站疑似站房环境影响', status: '已完成', execution_id: 'run_EVT-1',
      created_at: at(9), updated_at: at(10), final_response: 'PM10 突升与站房门禁记录同时出现，建议派单现场核查。' }
  ],
  'EVT-2': [
    { task_id: 'task:evt2-r1', event_id: 'EVT-2', task_type: 'ai_judgment', scheduled_task_id: 'sched-ai',
      title: 'AI研判：靖江站疑似仪器故障', status: '已完成', execution_id: 'run_EVT-2',
      created_at: at(10), updated_at: at(11), final_response: 'SO2 与 NO 同步归零且站房温度异常，判定为仪器故障，无数据影响。' }
  ]
}

// 定时任务的执行记录（/scheduled-tasks/results 的条目）。
const executionResult = (executionId, taskId, overrides = {}) => ({
  execution_id: executionId, task_id: taskId, task_name: taskId === 'sched-ai' ? '智能事件AI研判' : '故障工单审核',
  session_id: null, status: 'success', started_at: at(10), completed_at: at(10),
  station_id: 'TX', station_name: '泰兴市监测站', conclusion: '', has_report: false, has_broadcast: false, ...overrides
})
const executionResults = [
  executionResult('run_EVT-1-r1', 'sched-ai', { status: 'failed', started_at: at(8), completed_at: at(8) }),
  executionResult('run_EVT-1', 'sched-ai', {
    conclusion: 'PM10 突升与站房门禁记录同时出现，建议派单现场核查。',
    has_report: true, report_preview_url: '/api/scheduled-tasks/results/run_EVT-1/report/_t/ticket-evt1/report.html', preview_ticket: 'ticket-evt1',
    has_broadcast: true, broadcast_message: '处置提醒：请核实站房门禁'
  }),
  executionResult('run_EVT-2', 'sched-ai', {
    station_id: 'JJ', station_name: '靖江市监测站',
    has_report: true, report_preview_url: '/api/scheduled-tasks/results/run_EVT-2/report/_t/ticket-evt2/report.html', preview_ticket: 'ticket-evt2'
  }),
  executionResult('run_FA-3', 'task_工单审核', {
    started_at: at(11), completed_at: at(11), conclusion: '首检跨度不合格，建议退回。',
    has_report: true, report_preview_url: '/api/scheduled-tasks/results/run_FA-3/report/_t/ticket-fa3/report.html', preview_ticket: 'ticket-fa3'
  }),
  executionResult('run_FA-2', 'task_工单审核'),
  executionResult('run_FA-1', 'task_工单审核')
]

const packOf = record => {
  const entry = {
    working_order_code: record.subject_id, title: record.title, site_name: record.site_name,
    pollutant: record.data_impact[0]?.pollutant || 'NO',
    window_start: '2026-12-04 08:00:00', window_end: '2026-12-04 12:00:00',
    status: { archived: '已归档', rejected: '已退回' }[record.status] || '待归档'
  }
  const human = record.human_decision
  return {
    entry,
    index: {
      ...entry,
      judgment: {
        review_id: record.review_id, version: record.version, decision: record.decision,
        decision_label: DECISION_LABELS[record.decision], comment: record.comment,
        data_impact: record.data_impact, sections: record.sections, review_basis: record.review_basis,
        title: record.title, summary: record.summary, judged_at: record.updated_at
      },
      // 与后端 apply_human_decision 回写的操作记录一致
      operations: human ? [{ action: human.action, label: human.action === 'confirm' ? '归档' : '退回',
        comment: human.comment, actor: human.actor, at: human.occurred_at, source: 'task_review_decision' }] : [],
      sources: { work_order: { status: 'success', record_count: 1, summary: '工单 1 条' } }
    }
  }
}

const eventOf = record => ({
  event_id: record.subject_id, event_name: record.title, site_name: record.site_name, site_id: record.subject_id,
  event_type: '疑似仪器故障',
  // 智能事件的业务状态：人工退回后仍是待复核（等待增量研判），与 jiangsuReviewStatus 一致
  event_status: record.status === 'archived' ? '已归档' : '待复核',
  review_id: record.review_id, archived: record.status === 'archived',
  latest_occurrence_time: '2026-12-04 09:00:00', event_start_time: '2026-12-04 08:00:00', event_end_time: '2026-12-04 10:00:00',
  ai_event_type: '疑似仪器故障', ai_suggested_level: record.sections[0].fields[1].value,
  ai_judgment: { final_response: record.comment }, judgment_history: [], operation_records: [],
  evidence_package: { sources: {}, gaps: [] }
})

// 装上接口模拟并打开夹具页。没有模拟到的请求记入 unexpected：场景包不该调用列表与详情之外的接口。
async function open(page, { workbench, panel, code }) {
  const state = world()
  const errors = []
  const unexpected = []
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', message => {
    if (message.type() !== 'error') return
    // 开发服务器的热更新连接被浏览器的本地网络访问策略拦截，与被测代码无关。
    if (/WebSocket connection to 'ws:\/\/127\.0\.0\.1|\[vite\] failed to connect to websocket|your current setup:|\(browser\) 127\.0\.0\.1:|Check out your Vite \/ network configuration/.test(message.text())) return
    // 浏览器对 4xx 响应一律记一条资源加载失败；这两类 4xx 是用例有意触发的——校验不通过的处置、没有视频证据。
    if (/^Failed to load resource/.test(message.text()) && EXPECTED_4XX.some(suffix => message.location().url.endsWith(suffix))) return
    errors.push(message.text())
  })
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    const { pathname } = url
    // 源码模块的路径里也有 /api/（src/api/*），不是接口请求
    if (pathname.includes('/src/api/')) return route.continue()
    const json = payload => route.fulfill({ json: payload })
    const recordBy = regex => state.records.find(record => record.review_id === regex.exec(pathname)?.[1])

    const decision = recordBy(/\/task-reviews\/(review_[^/]+)\/decision$/)
    if (decision) {
      const body = route.request().postDataJSON()
      const problem = applyDecision(decision, body)
      if (problem) return route.fulfill({ status: 400, json: { detail: problem } })
      state.decisions.push(body)
      return json({ review: decision })
    }
    if (pathname.endsWith('/task-reviews')) {
      return json({ reviews: state.records.map(listShape), total: state.records.length })
    }
    const review = recordBy(/\/task-reviews\/(review_[^/]+)$/)
    // 审核详情按权限解析后给出执行会话；列表接口不带这个字段
    if (review) return json({ review: { ...review, conversation_session_id: `sess_${review.subject_id}` } })

    if (pathname.endsWith('/work-order-reviews')) return json({ orders: [], statuses: ['待归档'], total: 0 })
    const source = /\/work-order-reviews\/([^/]+)\/sources\/([^/]+)$/.exec(pathname)
    if (source) {
      return json({ source: source[2], data: { order: { orderTitle: source[1] }, attachments: [] } })
    }
    const pack = /\/work-order-reviews\/([^/]+)$/.exec(pathname)
    if (pack) {
      state.packRequests[pack[1]] = (state.packRequests[pack[1]] || 0) + 1
      return json(packOf(state.records.find(item => item.subject_id === pack[1])))
    }

    if (pathname.endsWith('/smart-events')) {
      return json({ events: [], page: 1, total: 0, stats: { total: 0, pending: 0, stations: 0 }, filters: { statuses: [], types: [], levels: [] } })
    }
    if (pathname.endsWith('/smart-events/demo-window')) return json({})
    if (pathname.endsWith('/smart-events/config/current')) return json({ config: {} })
    if (pathname.endsWith('/smart-events/tasks')) {
      const tasks = eventCards[url.searchParams.get('event_id')] || []
      return json({ tasks, total: tasks.length })
    }
    const event = /\/smart-events\/(EVT-[^/]+)$/.exec(pathname)?.[1]
    if (event) {
      state.eventRequests[event] = (state.eventRequests[event] || 0) + 1
      return json({ event: eventOf(state.records.find(record => record.subject_id === event)), platform_order_types: [] })
    }
    // 详情加载时总会取一次视频截图；没有视频证据时接口回 404
    if (/\/smart-events\/EVT-[^/]+\/video-image$/.test(pathname)) {
      return route.fulfill({ status: 404, json: { detail: 'video_not_found' } })
    }

    // 对话记录页签：会话消息按 sequence 倒序分页，资源目录给出会话里的图表
    const sessionMessages = /\/sessions\/(sess_[^/]+)\/messages$/.exec(pathname)
    if (sessionMessages) {
      state.sessionRequests.push(sessionMessages[1])
      return json({ messages: conversationOf(sessionMessages[1]), has_more: false, total_count: 3, oldest_sequence: 1 })
    }
    const sessionResources = /\/sessions\/([^/]+)\/resources$/.exec(pathname)
    if (sessionResources) {
      state.resourceRequests.push(sessionResources[1])
      return json({ session_id: sessionResources[1], resources: [], total: 0, next_cursor: null })
    }

    // 工作台对话浮窗：回流式应答，session_id 回传请求里的那个，事件才落回同一条对话
    if (pathname.endsWith('/agent/analyze')) {
      const body = route.request().postDataJSON()
      state.analyzeCalls.push(body)
      const sessionId = body.session_id || 'workbench-conversation'
      return route.fulfill({ contentType: 'text/event-stream', body:
        `data: ${JSON.stringify({ type: 'start', data: { session_id: sessionId, mode: body.mode } })}\n\n` +
        `data: ${JSON.stringify({ type: 'complete', data: { session_id: sessionId, answer: `关于 ${body.work_item?.subject_id} 的研判结论：证据一致。` } })}\n\n` })
    }

    // 执行记录只能按任务和日期段查
    if (pathname.endsWith('/scheduled-tasks/results')) {
      state.resultQueries.push(url)
      const results = executionResults.filter(record => record.task_id === url.searchParams.get('task_id'))
      return json({ results, total: results.length, page: 1, page_size: results.length, total_pages: 1 })
    }
    if (/\/scheduled-tasks\/results\/[^/]+\/report\/formats$/.test(pathname)) {
      const executionId = pathname.split('/').at(-3)
      return json({ formats: [{ format: 'pdf', label: 'PDF 文档', filename: 'report.pdf', size_bytes: 2048,
        url: `/api/scheduled-tasks/results/${executionId}/report/report.pdf` }] })
    }

    unexpected.push(`${route.request().method()} ${pathname}${url.search}`)
    return route.fulfill({ status: 404, json: { detail: 'unexpected request' } })
  })
  const attributes = workbench ? `data-workbench="${workbench}"` : `data-panel="${panel}" data-code="${code}"`
  await page.route('**/__workbench_e2e__', route => route.fulfill({
    contentType: 'text/html',
    body: `<div id="app" ${attributes} style="height:900px"></div><script type="module" src="/e2e/jiangsuWorkbenchHarness.js"></script>`
  }))
  await page.goto('/__workbench_e2e__')
  return { state, errors, unexpected }
}

test('故障工单审核：选一条 → 看证据 → 决策 → 自动进入下一条，全程不离开工作台', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const rows = page.locator('.wbq-option')
  const code = page.locator('.wb-work .detail-header .order-code')
  const bar = page.locator('.wb-decision')

  // 紧凑外壳：骨架不渲染标题行与工作项工具行（首屏整段留给证据时间线），换条都在队列里。
  // 队列只收工单审核，默认视图不含已结束，按完成时间倒序；行上带 AI 建议
  await expect(page.locator('.wb-header')).toHaveCount(0)
  await expect(page.locator('.wb-item-head')).toHaveCount(0)
  await expect(page.locator('.wb-queue-title em')).toHaveText('3')
  await expect(rows).toHaveCount(3)
  await expect(rows.first()).toContainText('兴化站')
  await expect(rows.first()).toContainText('建议退回')
  await page.evaluate(() => { window.__frame = document.querySelector('.workbench') })

  // 选中队首：证据包详情直接在主工作面里，不再跳到另一个页面
  await expect(code).toHaveText('FA-3')
  await expect(page.locator('#wor-section-judgment')).toContainText('首检跨度不合格')
  await expect(page.locator('.wb-work .action-hint')).toHaveCount(0)
  await expect(page.locator('.wor-header')).toHaveCount(0)
  await expect(bar.locator('textarea')).toBeVisible()
  await expect(bar.getByRole('button', { name: '确认归档' })).toBeVisible()
  await expect(bar.getByRole('button', { name: '退回工单' })).toBeVisible()
  await expect(bar.locator('.review-header')).toBeHidden()
  await expect(bar).not.toContainText('首检跨度不合格', { useInnerText: true })
  await expect(bar).not.toContainText('兴化站 自动质控跨度不合格工单审核', { useInnerText: true })

  // 退回必须说明原因：沿用审核卡片自身的校验，不会发出请求
  await bar.getByRole('button', { name: '退回工单' }).click()
  await expect(bar.getByRole('alert')).toContainText('退回工单必须填写审核意见说明原因')
  expect(state.decisions).toHaveLength(0)

  // 在队列里选第二条，确认归档；涉及数据剔除时后端要求先核验区间
  await rows.nth(1).click()
  await expect(code).toHaveText('FA-2')
  await bar.getByRole('button', { name: '确认归档' }).click()
  await expect(bar.getByRole('alert')).toContainText('涉及数据剔除，必须人工核验时间区间与合理性')
  await bar.getByLabel('已核验结论中涉及的数据剔除区间及合理性').check()
  await bar.getByRole('button', { name: '确认归档' }).click()

  await expect(rows).toHaveCount(2)
  // 自动进入刚处置那条之后下一条仍等人的工单，而不是回到队首
  await expect(code).toHaveText('FA-1')
  await expect(bar.getByRole('button', { name: '确认归档' })).toBeVisible()
  // 焦点交还队列，方向键可以直接继续
  expect(await page.evaluate(() => document.activeElement?.hasAttribute('data-workbench-queue'))).toBe(true)
  // 没有上一条/下一条按钮了：从队列选回第一条
  await rows.first().click()
  await expect(code).toHaveText('FA-3')
  expect(state.decisions).toEqual([
    expect.objectContaining({ action: 'confirm', version: 1, intervals_confirmed: true, decision: 'approve' })
  ])

  // 切到已结束：刚处置的工单在这里，证据包状态已同步，没有决策栏
  await page.locator('.wbq-filter', { hasText: '阶段' }).locator('select').selectOption('done')
  await expect(rows).toHaveCount(1)
  await expect(code).toHaveText('FA-2')
  await expect(page.locator('.wb-work .detail-header .status-badge')).toHaveText('已归档')
  await expect(page.locator('.wb-decision')).toHaveCount(0)

  // 全程没有离开工作台：外壳一直是同一个元素
  expect(await page.evaluate(() => document.querySelector('.workbench') === window.__frame)).toBe(true)
  // 每换到一条只取一次证据包：处置后自动进入下一条不多取，从队列选回会重取
  expect(state.packRequests).toEqual({ 'FA-3': 2, 'FA-2': 2, 'FA-1': 1 })
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('智能事件研判：决策后自动进入下一条；退回后留在原项，详情按最新状态重新取数', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-smart-event-review' })
  const rows = page.locator('.wbq-option')
  const eventName = page.locator('.wb-work .event-detail .detail-header h3')
  const work = page.locator('.wb-work')
  const bar = page.locator('.wb-decision')

  // 紧凑外壳：骨架不渲染标题行与工作项工具行，首屏整段留给事件时间线
  await expect(page.locator('.wb-header')).toHaveCount(0)
  await expect(page.locator('.wb-item-head')).toHaveCount(0)
  await expect(rows).toHaveCount(2)
  await expect(eventName).toHaveText('靖江站疑似仪器故障')
  // 研判结论在顶部摘要条里；完整分节依据在「AI 梳理」页签
  await expect(page.getByRole('region', { name: 'AI 研判摘要' })).toContainText('判定为仪器故障')

  // 工作台内：没有面板自带的标题栏；派单、反馈在「处置」页签里；审核与归档改由决策栏承担；
  // 关联任务要跳到任务执行工作区，工作台里暂未接入，不列出
  await expect(work.locator('.panel-header')).toHaveCount(0)
  await work.getByRole('tab', { name: '处置' }).click()
  await expect(work.getByRole('button', { name: '派单处理' })).toBeVisible()
  await expect(work.getByRole('button', { name: '事件反馈' })).toBeVisible()
  await expect(work.getByRole('button', { name: '审核与归档' })).toHaveCount(0)

  // 关联任务留在「处置」页签里：点卡片在右区页签里打开这一轮的执行详情，当前工作项不变
  const side = page.locator('.wb-side')
  const focused = side.locator('.wb-task-round.is-focused')
  await work.locator('.task-card').first().click()
  await expect(side).toBeVisible()
  await expect(side.locator('.wb-side-tab.is-active')).toHaveText('任务执行详情')
  await expect(focused).toContainText('第 1 轮')
  await expect(focused).toContainText('本轮审核来源')
  await expect(focused).toContainText('已完成')
  await expect(focused.getByRole('link', { name: '查看报告' })).toHaveAttribute('href', /run_EVT-2\/report\/_t\/ticket-evt2/)
  await expect(eventName).toHaveText('靖江站疑似仪器故障')
  await side.getByRole('button', { name: '关闭附属材料' }).click()
  await expect(side).toHaveCount(0)
  await expect(eventName).toHaveText('靖江站疑似仪器故障')

  // 确认归档后进入下一条待处理的事件
  await bar.getByRole('button', { name: '确认归档' }).click()
  await expect(rows).toHaveCount(1)
  await expect(eventName).toHaveText('泰兴站疑似站房环境影响')

  // 换条后面板重建，回到「处置」页签再从卡片打开页签：列出全部研判轮次，标出哪一轮产出了本次审核
  await work.getByRole('tab', { name: '处置' }).click()
  await work.locator('.task-card').first().click()
  const rounds = side.locator('.wb-task-round')
  await expect(rounds).toHaveCount(2)
  await expect(rounds.nth(0)).toContainText('第 1 轮')
  await expect(rounds.nth(0)).toContainText('执行失败')
  await expect(rounds.nth(0)).toContainText('已达重试上限，请人工处理')
  await expect(rounds.nth(1)).toContainText('本轮审核来源')
  await expect(focused).toContainText('第 1 轮')
  await expect(focused).toContainText('执行失败')
  await side.getByRole('button', { name: '关闭附属材料' }).click()
  await expect(side).toHaveCount(0)

  // 退回最后一条：智能事件退回后仍是待复核，留在原项；证据详情要按最新状态重新取数
  const detailRequests = () => state.eventRequests['EVT-1']
  // 进入下一条时只取一次详情
  expect(detailRequests()).toBe(1)
  const before = detailRequests()
  await bar.getByPlaceholder('确认归档可不填；退回重判请说明证据缺口、结论冲突或需要修正的事件类型与等级').fill('现场核查后补充说明')
  await bar.getByRole('button', { name: '退回重判' }).click()
  await expect(bar.getByRole('heading', { name: '人工处理记录' })).toBeVisible()
  await expect(rows).toHaveCount(1)
  await expect(page.locator('.wb-work .detail-header .status-badge')).toHaveText('待复核')
  await expect(eventName).toHaveText('泰兴站疑似站房环境影响')
  await expect.poll(detailRequests).toBe(before + 1)
  expect(state.decisions.map(body => [body.action, body.comment])).toEqual([
    ['confirm', ''], ['reject', '现场核查后补充说明']
  ])

  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('视觉验收：工单首屏与数据区间展开时主操作始终在视口内', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const bar = page.locator('.wb-decision')
  const confirm = bar.getByRole('button', { name: '确认归档' })
  await expect(page.locator('.wb-work .detail-header .order-code')).toHaveText('FA-3')
  await expect(page.getByRole('region', { name: 'AI 研判摘要' })).toBeVisible()
  await expect(confirm).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('fault-workbench-1440.png'), fullPage: true })

  await page.locator('.wbq-option').nth(1).click()
  await expect(page.locator('.wb-work .detail-header .order-code')).toHaveText('FA-2')
  await bar.locator('.data-impact-section > summary').click()
  await expect(bar.locator('.data-impact-section fieldset')).toBeVisible()
  const box = await confirm.boundingBox()
  expect(box).not.toBeNull()
  expect(box.y + box.height).toBeLessThanOrEqual(920)
  await page.screenshot({ path: testInfo.outputPath('fault-data-impact-1440.png'), fullPage: true })
})

test('视觉验收：事件摘要、证据工具栏与任务侧栏层级清晰', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await open(page, { workbench: 'jiangsu-smart-event-review' })
  const bar = page.locator('.wb-decision')
  await expect(page.locator('.wb-work .event-detail .detail-header h3')).toHaveText('靖江站疑似仪器故障')
  await expect(page.getByRole('region', { name: 'AI 研判摘要' })).toBeVisible()
  await expect(page.getByRole('button', { name: '重新获取证据' })).toBeVisible()
  await expect(bar.getByRole('button', { name: '确认归档' })).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('event-workbench-1440.png'), fullPage: true })

  // 关联任务在「处置」页签里，点卡片打开右区的任务执行详情
  await page.locator('.wb-work').getByRole('tab', { name: '处置' }).click()
  await page.locator('.wb-work .task-card').first().click()
  await expect(page.locator('.wb-side')).toBeVisible()
  await expect(page.locator('.wb-side-tab.is-active')).toHaveText('任务执行详情')
  await page.screenshot({ path: testInfo.outputPath('event-task-side-1440.png'), fullPage: true })
})

// 工作台自己的对话浮窗：点浮球展开、发问时带上当前事件、切换事件后对话沿用同一条会话，
// 断点续问靠每条消息里的工作项事实（work_item），不在前端切换会话。
test('智能事件研判对话浮窗：浮球展开、发问带当前事件、切换事件后对话延续、新建对话清空', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-smart-event-review' })
  const ball = page.locator('.floating-ball')
  const panel = page.locator('.wbc')
  const textarea = panel.getByLabel('向智能体提问')

  // 工作台有自己的浮球；助手浮窗没有出现在这个夹具里（夹具只挂外壳，不挂应用壳）
  await expect(ball).toHaveCount(1)
  await expect(page.locator('.assistant-floating-host')).toHaveCount(0)
  // 首次出现时在助手浮球的位置附近（默认距右 24、距下 180）
  const style = await ball.getAttribute('style')
  expect(style).toContain('right: 24px')
  expect(style).toContain('bottom: 180px')

  await ball.click()
  await expect(panel).toBeVisible()
  await expect(panel.locator('.wbc-titles strong')).toHaveText('研判智能体')
  await expect(panel.locator('.wbc-item')).toHaveText('靖江站疑似仪器故障')
  await expect(textarea).toBeFocused()

  // 问一句：请求模式是场景声明的智能体，工作项事实是当前事件
  await textarea.fill('这个事件为什么判成仪器故障？')
  await textarea.press('Enter')
  await expect(panel.locator('.message-row.user')).toContainText('这个事件为什么判成仪器故障？')
  await expect(panel.locator('.message-row.assistant')).toContainText('关于 EVT-2 的研判结论：证据一致。')
  expect(state.analyzeCalls).toHaveLength(1)
  const first = state.analyzeCalls[0]
  expect(first.mode).toBe('station_fault_diagnosis')
  expect(first.work_item).toEqual({
    workbench_id: 'jiangsu-smart-event-review',
    workbench_title: '智能事件研判',
    kind: 'smart_event',
    subject_id: 'EVT-2',
    review_id: 'review_EVT-2',
    title: '靖江站疑似仪器故障',
    stage: 'review',
    decision: 'approve'
  })

  // 切换事件：浮窗不关、对话不断，只是"当前事件"变了；会话仍是同一条
  await page.locator('.wbq-option').nth(1).click()
  await expect(panel.locator('.wbc-item')).toHaveText('泰兴站疑似站房环境影响')
  await textarea.fill('当前事件的研判依据是什么？')
  await textarea.press('Enter')
  await expect(panel.locator('.message-row.user')).toHaveCount(2)
  expect(state.analyzeCalls).toHaveLength(2)
  const second = state.analyzeCalls[1]
  expect(second.work_item.subject_id).toBe('EVT-1')
  // 同一条会话：前端把第一轮的 session_id 带回来
  expect(second.session_id).toBe(first.session_id)
  expect(second.session_id).toBeTruthy()

  // 收起后浮球回来，再点开对话还在
  await panel.getByRole('button', { name: '收起对话浮窗' }).click()
  await expect(panel).toHaveCount(0)
  await expect(ball).toBeVisible()
  await ball.click()
  await expect(panel.locator('.message-row.user')).toHaveCount(2)

  // 新建对话：清空消息，下一条从新会话开始
  await panel.getByRole('button', { name: '新建对话' }).click()
  await expect(panel.locator('.message-row')).toHaveCount(0)
  await textarea.fill('重新开始：这条事件的结论是什么？')
  await textarea.press('Enter')
  await expect(panel.locator('.message-row.user')).toHaveCount(1)
  expect(state.analyzeCalls).toHaveLength(3)
  expect(state.analyzeCalls[2].session_id).not.toBe(first.session_id)
  // 工作台上跑完这一轮不会触发任何意料之外的接口
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

// 刷新页面后浮窗续聊。会话指针（activeSessionByMode）只在内存里，刷新后浮窗从本地存储恢复草稿：
// 草稿带着旧会话 ID、内存里却没有对应的会话状态，而续聊事件按 session_id 落进 sessionStates。
// 发送前不把草稿收编为会话状态的话，运行态留在草稿、终态落到另一个对象，
// 浮窗会一直停在「正在分析…」，尽管后端早已回答完。
test('智能事件研判对话浮窗：刷新后接着本地存储恢复的会话续聊，回答照常收尾', async ({ page }) => {
  // 会话状态按账号作用域落本地存储；夹具不挂应用壳（没有登录流程），直接给出账号身份
  await page.addInitScript(() => {
    void import('/src/auth/accountSession.js').then(({ setAccountIdentity }) => setAccountIdentity({ id: 'reviewer' }))
  })
  const ball = page.locator('.floating-ball')
  const panel = page.locator('.wbc')
  const textarea = panel.getByLabel('向智能体提问')

  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-smart-event-review' })
  await ball.click()
  await textarea.fill('这个事件为什么判成仪器故障？')
  await textarea.press('Enter')
  await expect(panel.locator('.message-row.assistant')).toContainText('关于 EVT-2 的研判结论：证据一致。')
  const sessionId = state.analyzeCalls[0].session_id

  // 刷新：会话指针随内存清空，浮窗重开时从本地存储接回上一条会话
  await page.reload()
  await expect(ball).toBeVisible()
  await ball.click()
  await expect(panel.locator('.message-row.user')).toHaveCount(1)
  await expect(panel.locator('.message-row.assistant')).toContainText('关于 EVT-2 的研判结论：证据一致。')

  await textarea.fill('刷新后接着问：结论还成立吗？')
  await textarea.press('Enter')
  await expect(panel.locator('.message-row.user')).toHaveCount(2)
  // 终态事件落回浮窗观察的那份状态：回答出现、进度行消失、发送键回来
  await expect(panel.locator('.message-row.assistant')).toHaveCount(2)
  await expect(panel.locator('.wbc-progress')).toHaveCount(0)
  await expect(panel.getByRole('button', { name: '停止' })).toHaveCount(0)
  expect(state.analyzeCalls).toHaveLength(2)
  expect(state.analyzeCalls[1].session_id).toBe(sessionId)
  expect(state.analyzeCalls[1].mode).toBe('station_fault_diagnosis')
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('工单审核面板在工作台之外保持原有呈现（任务调度中心「查看详情」直达）', async ({ page }) => {
  const { unexpected, errors } = await open(page, { panel: 'work-order', code: 'FA-3' })
  await expect(page.locator('.wor-header h3')).toHaveText('故障工单审核')
  await expect(page.locator('.detail-header .order-code')).toHaveText('FA-3')
  await expect(page.locator('.action-hint')).toHaveText(
    '人工操作（确认归档 / 退回工单，退回需说明原因）统一在任务调度中心的审核卡片中进行，本页仅作证据查看。')
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('智能事件面板在工作台之外保持原有呈现（任务调度中心「查看详情」直达）', async ({ page }) => {
  const { unexpected, errors } = await open(page, { panel: 'smart-event', code: 'EVT-1' })
  await expect(page.locator('.panel-header h2')).toHaveText('智能事件详情')
  await expect(page.getByRole('button', { name: '返回列表' })).toBeVisible()
  await expect(page.locator('.event-detail .detail-header h3')).toHaveText('泰兴站疑似站房环境影响')
  // 派单 / 反馈 / 审核与归档与关联任务收在「处置」页签里
  await page.getByRole('tab', { name: '处置' }).click()
  await expect(page.getByRole('button', { name: '审核与归档' })).toBeVisible()
  await expect(page.locator('.task-card')).toHaveCount(2)
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})
