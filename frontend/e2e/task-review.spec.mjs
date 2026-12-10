import { test, expect } from 'playwright/test'

const base = {
  review_id: 'review_123', task_id: 't', task_name: '审核任务', execution_id: 'run', subject_id: '业务-1',
  category: '工单审核', title: '故障处理需确认', summary: '已核验设备记录', decision: 'approve', comment: '建议通过',
  status: 'pending_review', version: 1, checks: [{ name: '事实一致性', status: 'pass', basis: '记录一致', missing_evidence: [] }],
  review_basis: ['SOP-01'], data_impact: [], evidence: [], actions: ['复核后归档'], sections: [],
}

test('generic review renders and persists human decision without a business renderer', async ({ page }) => {
  let record = structuredClone(base)
  const errors = []
  page.on('pageerror', e => errors.push(e.message))
  await page.route('**/task-reviews/**', async route => {
    if (route.request().method() === 'POST') {
      const body = route.request().postDataJSON()
      expect(body.version).toBe(1)
      expect(body.comment).toBe('核验完成')
      record = { ...record, status: 'archived', version: 2, human_decision: { ...body, actor: { username: '审核员' }, occurred_at: '2026-09-10' } }
    }
    await route.fulfill({ json: { review: record } })
  })
  await page.route('**/__task_review_test__', route => route.fulfill({ contentType: 'text/html', body: `<div id="app" style="height:900px"></div><script type="module" src="/e2e/taskReviewHarness.js"></script>` }))
  await page.goto('/__task_review_test__')
  await expect(page.getByRole('heading', { name: '故障处理需确认' })).toBeVisible()
  await page.getByLabel('审核意见', { exact: true }).fill('核验完成')
  await page.getByRole('button', { name: '确认归档' }).click()
  await expect(page.getByRole('heading', { name: '人工处理记录' })).toBeVisible()
  await expect(page.getByRole('button', { name: '确认归档' })).toHaveCount(0)
  expect(errors).toEqual([])
})

test('historical Jiangsu fault review is read-only and links to its work order', async ({ page }) => {
  const record = { ...base, subject_id: 'FA-123' }
  const posted = []
  await page.route('**/task-reviews/**', route => {
    if (route.request().method() === 'POST') posted.push(route.request().url())
    return route.fulfill({ json: { review: record } })
  })
  await page.route('**/__historical_fault_review__', route => route.fulfill({
    contentType: 'text/html',
    body: '<div id="app" data-jiangsu="true" style="height:900px"></div><script type="module" src="/e2e/taskReviewHarness.js"></script>'
  }))
  await page.goto('/__historical_fault_review__')
  await expect(page.getByRole('heading', { name: '故障处理需确认' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'AI 结论' })).toBeVisible()
  await expect(page.getByRole('heading', { name: '人工处理', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '确认归档' })).toHaveCount(0)
  await page.getByRole('button', { name: '前往故障工单审核工作台' }).click()
  await expect(page.getByText('已打开工单 FA-123')).toBeVisible()
  expect(posted).toEqual([])
})

test('scheduler omits Jiangsu fault work orders and keeps other review tasks', async ({ page }) => {
  const today = new Date().toISOString()
  const records = [
    { ...structuredClone(base), task_id: 'ops_conversational_review', title: '设备使用核查', updated_at: today },
    { ...structuredClone(base), review_id: 'review_fault_legacy', subject_id: 'FA-5', title: '历史故障工单', updated_at: today },
    { ...structuredClone(base), review_id: 'review_fault_current', task_id: 'jiangsu_fault_work_order_review', title: '新版故障工单', updated_at: today },
    { ...structuredClone(base), review_id: 'review_456', category: '智能事件', title: '站点告警需确认', updated_at: today },
  ]
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    if (url.pathname.endsWith('/scheduled-tasks')) return route.fulfill({ json: [{ task: { task_id: 'scheduled', name: '定时巡检', trigger_type: 'schedule', enabled: true } }, { task: { task_id: 'event', name: '告警研判', trigger_type: 'event', enabled: true } }] })
    // 真实后端 pending_only=false：列表返回全部状态（含已归档/已退回），由前端状态筛选聚焦。
    if (url.pathname.endsWith('/task-reviews')) return route.fulfill({ json: { reviews: records, total: records.length } })
    const record = records.find(record => url.pathname.includes(record.review_id))
    if (record) {
      if (route.request().method() === 'POST') Object.assign(record, { status: 'archived', version: 2, human_decision: { ...route.request().postDataJSON(), actor: { username: '审核员' }, occurred_at: '2026-09-10' } })
      return route.fulfill({ json: { review: record } })
    }
    return route.fulfill({ status: 404, json: { detail: 'unexpected request' } })
  })
  await page.route('**/__scheduler_review_test__', route => route.fulfill({ contentType: 'text/html', body: `<div id="app" data-scheduler="true" style="height:900px"></div><script type="module" src="/e2e/taskReviewHarness.js"></script>` }))
  await page.goto('/__scheduler_review_test__')
  const reviewRows = page.locator('.review-list tbody tr')
  await expect(reviewRows).toHaveCount(2)
  await expect(reviewRows.first()).toContainText('设备使用核查')
  await expect(page.getByText('历史故障工单')).toHaveCount(0)
  await expect(page.getByText('新版故障工单')).toHaveCount(0)
  await expect(reviewRows.first()).not.toContainText('SOP-01')
  await expect(page.locator('.status-grid, .scheduler-tabs, .task-cards-grid, .section-header')).toHaveCount(0)
  await page.getByLabel('任务类型').selectOption('智能事件')
  await expect(reviewRows).toHaveCount(1)
  await expect(reviewRows.first()).toContainText('站点告警需确认')
  // 智能事件仍有查看详情、快速审核和进入对话区。
  const rowOps = reviewRows.first().locator('.review-row-actions')
  await expect(rowOps.getByRole('button', { name: '查看详情' })).toHaveCount(1)
  await expect(rowOps.getByRole('button', { name: '快速审核' })).toHaveCount(1)
  await expect(rowOps.getByRole('button', { name: '进入对话区' })).toHaveCount(1)
  await page.getByLabel('任务类型').selectOption('工单审核')
  await expect(reviewRows).toHaveCount(1)
  await expect(reviewRows.first().getByRole('button', { name: '查看详情' })).toHaveCount(0)
  await page.getByRole('button', { name: '快速审核' }).click()
  await page.getByLabel('审核意见', { exact: true }).fill('已核验')
  await page.getByRole('button', { name: '确认归档' }).click()
  await expect(page.getByRole('heading', { name: '人工处理记录' })).toBeVisible()
  await page.getByRole('button', { name: '关闭', exact: true }).click()
  // 归档后记录保留在列表中并显示"已归档"徽章；状态筛选可聚焦待办/已归档。
  // （label 文本含 option 文本，getByLabel exact 匹配不到，用 combobox 角色定位。）
  const statusFilter = page.getByRole('combobox', { name: '状态' })
  await expect(reviewRows).toHaveCount(1)
  await expect(reviewRows.first()).toContainText('已归档')
  await statusFilter.selectOption('archived')
  await expect(reviewRows).toHaveCount(1)
  await expect(reviewRows.first()).toContainText('设备使用核查')
  await statusFilter.selectOption('pending')
  await expect(reviewRows).toHaveCount(0)
  await statusFilter.selectOption('')
  await expect(reviewRows).toHaveCount(1)
  // 已归档记录的快速审核为只读：无人工处理表单，展示人工处理记录。
  await page.getByRole('button', { name: '快速审核' }).first().click()
  await expect(page.getByRole('heading', { name: '人工处理记录' })).toBeVisible()
  await expect(page.getByRole('button', { name: '确认归档' })).toHaveCount(0)
  await page.getByRole('button', { name: '关闭', exact: true }).click()
  expect(errors).toEqual([])
})

test('scheduler fits long records and all row actions without horizontal scrolling', async ({ page }) => {
  const record = {
    ...structuredClone(base),
    title: '兴化人武部 NO 自动质控跨度不合格工单审核（FA261107179401929027665）',
    summary: '建议退回（修正剔除申报）：首检跨度不合格经核验需要修正申报，长结论应在限定列宽内完整换行。',
    decision: 'reject',
    updated_at: '2026-11-09T09:14:55',
    data_impact: [
      { pollutant: 'NO', decision: 'keep' },
      { pollutant: 'NO2', decision: 'keep' },
      { pollutant: 'NOx', decision: 'keep' },
    ],
  }
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url())
    if (url.pathname.endsWith('/task-reviews')) return route.fulfill({ json: { reviews: [record], total: 1 } })
    return route.fulfill({ status: 404, json: { detail: 'unexpected request' } })
  })
  await page.route('**/__scheduler_responsive__', route => route.fulfill({ contentType: 'text/html', body: '<div id="app" data-scheduler="true" style="height:100vh"></div><script type="module" src="/e2e/taskReviewHarness.js"></script>' }))
  await page.goto('/__scheduler_responsive__')
  const dates = page.locator('.filter-bar input[type="date"]')
  await dates.nth(0).fill('2026-11-09')
  await dates.nth(1).fill('2026-11-09')
  await expect(page.locator('.col-time')).toHaveText(/^2026\/11\/9 \d{2}:\d{2}:55$/)
  await expect(page.locator('.col-time')).not.toContainText('完成于')
  for (const width of [1920, 1440, 1280, 1024, 768, 390, 320]) {
    await page.setViewportSize({ width, height: 900 })
    const overflow = await page.evaluate(() => [...document.querySelectorAll('body, .task-scheduler-center, .center-content, .review-list-wrap, .review-list')].map(element => ({
      className: element.className,
      clientWidth: element.clientWidth,
      scrollWidth: element.scrollWidth,
    })).filter(element => element.scrollWidth > element.clientWidth))
    expect(overflow, `horizontal overflow at ${width}px`).toEqual([])
    for (const button of await page.locator('.review-row-actions button').all()) {
      await expect(button).toBeVisible()
      const box = await button.boundingBox()
      expect(box.x).toBeGreaterThanOrEqual(0)
      expect(box.x + box.width).toBeLessThanOrEqual(width)
    }
  }
})

test('scheduler defaults completion-date filter to the last three days', async ({ page }) => {
  const daysAgo = n => new Date(Date.now() - n * 86_400_000).toISOString()
  const records = [
    { ...structuredClone(base), title: '今日完成需确认', updated_at: daysAgo(0) },
    { ...structuredClone(base), review_id: 'review_789', title: '四天前完成需确认', updated_at: daysAgo(4) },
  ]
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    if (url.pathname.endsWith('/task-reviews')) return route.fulfill({ json: { reviews: records, total: records.length } })
    return route.fulfill({ status: 404, json: { detail: 'unexpected request' } })
  })
  await page.route('**/__scheduler_default_dates__', route => route.fulfill({ contentType: 'text/html', body: `<div id="app" data-scheduler="true" style="height:900px"></div><script type="module" src="/e2e/taskReviewHarness.js"></script>` }))
  await page.goto('/__scheduler_default_dates__')
  // 完成日期默认近三日（含今天）：4 天前的审核结果默认隐藏，把开始日期放宽到 4 天前才出现。
  const reviewRows = page.locator('.review-list tbody tr')
  await expect(reviewRows).toHaveCount(1)
  await expect(reviewRows.first()).toContainText('今日完成需确认')
  const localDay = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
  const start = new Date(); start.setDate(start.getDate() - 2)
  const dates = page.locator('.filter-bar input[type="date"]')
  await expect(dates.nth(0)).toHaveValue(localDay(start))
  await expect(dates.nth(1)).toHaveValue(localDay(new Date()))
  const fourDaysAgo = new Date(); fourDaysAgo.setDate(fourDaysAgo.getDate() - 4)
  await dates.nth(0).fill(localDay(fourDaysAgo))
  await expect(reviewRows).toHaveCount(2)
  expect(errors).toEqual([])
})
