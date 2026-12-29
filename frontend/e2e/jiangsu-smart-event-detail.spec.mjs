import { expect, test } from 'playwright/test'

// 智能事件研判工作台详情面板：两栏（左栏事件档案 / 右栏事件脉络时序图）。
// 面板用 /e2e/jiangsuSmartEventHarness.js 挂载，接口全部由用例模拟（详情接口一次给齐事件与审核记录）。
const daily = values => values.map((value, index) => ({
  timePoint: `2026-12-04 ${String(9 + index).padStart(2, '0')}:00:00`, ...value,
}))

const hourlyRows = [8, 9, 10, 11].map((hour, index) => ({
  timePoint: `2026-12-04 ${String(hour).padStart(2, '0')}:00:00`,
  pM2_5: [12, 1, 2, 11][index], pM10: [30, 28, 29, 31][index], sO2: 5, nO2: 20, o3: 40, co: 0.6,
}))
const comparisonRows = [8, 9, 10, 11].flatMap((hour, index) => [
  { timePoint: `2026-12-04 ${String(hour).padStart(2, '0')}:00:00`, code: '3093A', name: '靖江监测站', pM2_5: [12, 1, 2, 11][index] },
  { timePoint: `2026-12-04 ${String(hour).padStart(2, '0')}:00:00`, code: '3092A', name: '靖江中专', pM2_5: [10, 11, 9, 12][index] },
])
const weatherRows = [8, 9, 10, 11].map(hour => ({
  timePoint: `2026-12-04T${String(hour).padStart(2, '0')}:00:00`,
  windSpeed: 2.5, windDirection: 210, temperature: 5, humidity: 80, pressure: 1020,
}))

const baseEvent = {
  event_id: 'EVT-2', event_name: '靖江站疑似仪器故障', initial_event_name: '靖江监测站仪器状态超上下限线索待研判事件',
  site_name: '靖江监测站', site_id: '3093A', event_status: '待复核',
  latest_occurrence_time: '2026-12-04 10:00:00', event_start_time: '2026-12-04 09:00:00', event_end_time: '2026-12-04 10:00:00',
  event_type: '数据异常', ai_event_type: '数据异常', ai_suggested_level: 'P3', ai_data_impact: '无数据影响',
  source_alarm_rule_type: '仪器状态超上下限报警', primary_clue_tag: '仪器状态超上下限报警', clue_count: 2,
  review_id: 'review_EVT-2',
  clue_tags: [
    { clue_id: '1', tag_name: '仪器状态超上下限报警', tag_source: '子站报警',
      tag_object: '靖江监测站，2026年12月04日 09时 PM2.5小时值1μg/m3，采样流量 0.2L/min',
      tag_start_time: '2026-12-04T09:00:00', tag_end_time: '2026-12-04T09:00:00' },
    { clue_id: '2', tag_name: '监测数据实时报警', tag_source: '子站报警',
      tag_object: '靖江监测站，2026年12月04日 10时 PM2.5小时值2μg/m3',
      tag_start_time: '2026-12-04T10:00:00', tag_end_time: '2026-12-04T10:00:00' },
  ],
  ai_judgment: { final_response: 'PM2.5 小时值降到 1μg/m³，采样流量同步偏低，判定为仪器采样故障。', completed_at: '2026-12-04T11:00:00' },
  ai_structured_judgment: { event_type: '数据异常', data_impact: '无数据影响', suggested_level: 'P3', station_series_analysis: '', data_analysis: {} },
  judgment_history: [],
  operation_records: [],
  dispatch_draft: {
    order_type: 'InstrumentFault', order_type_label: '仪器故障报警', urgency_type: 'Middle',
    issued_types: ['App'], assignee: '运维处置人员',
    title: '靖江监测站智能事件处置工单', description: 'PM2.5 小时值降到 1μg/m³，请核查采样泵与流量计。',
  },
  evidence_package: {
    time_windows: {
      day: { start: '2026-12-04 00:00:00', end: '2026-12-04 23:59:59' },
      event: { start: '2026-12-04 09:00:00', end: '2026-12-04 10:00:00' },
    },
    collection_policy: { instrument_target_pollutants: ['PM2.5'] },
    sources: {
      monitoring: { status: 'success', data: { station_hour: { data: hourlyRows } } },
      comparison: { status: 'success', data: comparisonRows },
      weather: { status: 'success', data: weatherRows },
      acquisition_alarm: { status: 'success', data: [
        { id: 1, lauchTime: '2026-12-04T08:31:06', descriptionDE: '总管静压突变', typeStr: '警报', source: '动环监控', processStatusStr: '未处理' },
      ] },
      instrument_status: { status: 'success', data: { series: [
        { p: 'PM2.5', param: 'sampleFlow', first_t: '2026-12-04T08:00:00', last_t: '2026-12-04T10:00:00', unit: 'L/min' },
      ] } },
      qc_history: { status: 'empty', data: [] },
      door: { status: 'empty', data: { list: [] } },
      compliance: { status: 'empty', data: [] },
    },
  },
}

const reviewOf = {
  review_id: 'review_EVT-2', subject_id: 'EVT-2', category: '智能事件', status: 'pending_review',
  decision: 'approve', version: 2, summary: '判定为仪器采样故障，无数据影响。', title: '靖江站疑似仪器故障',
  sections: [
    { title: '事件结论', fields: [
      { key: 'event_type', label: '事件类型', value: '数据异常' },
      { key: 'data_impact', label: '数据影响', value: '无数据影响' },
      { key: 'suggested_level', label: '建议等级', value: 'P3' },
    ] },
    { title: '事件脉络', fields: [
      { key: 'event_onset@2026-12-04T09:00:00', label: '异常开始', value: '09:00 起 PM2.5 小时值降到 1μg/m³，采样流量同步偏低。' },
      { key: 'event_cause', label: '成因判断', value: '采样流量不足，判定为仪器采样故障。' },
      { key: 'event_alarm', label: '告警与数据', value: '两条子站报警都落在 09~10 时，与数据偏低对得上。' },
      { key: 'event_impact', label: '数据影响', value: '仅 PM2.5 受影响，同区对比站无同步变化。' },
    ] },
    { title: '数据分析', fields: [
      { key: 'station_series_analysis', label: '本站时序', value: 'PM2.5 从 12 降到 1，10 时后回升。' },
    ] },
  ],
  human_decision: null,
}

const itemOf = overrides => ({
  kind: 'smart_event', subjectId: 'EVT-2', reviewId: 'review_EVT-2', title: '靖江站疑似仪器故障',
  site: '靖江监测站', stage: 'review', decision: 'approve',
  row: { status: '待复核', review_version: 2, updated_at: '2026-12-04T11:00:00', actions: { dispatch: true, archive: true } },
  ...overrides,
})

// 1×1 透明 PNG：视频抓拍与关联故障单附件的接口替身共用
const PNG_PIXEL = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFgwJ/lD2w0QAAAABJRU5ErkJggg==', 'base64')

async function mountDetail(page, { event = baseEvent, review = reviewOf, item = itemOf(), qcTask = null, qcStatus = 200 } = {}) {
  const details = []
  const attachments = []
  const qcTasks = []
  await page.route('**/api/**', route => {
    const pathname = new URL(route.request().url()).pathname
    if (pathname.includes('/src/api/')) return route.continue()
    if (pathname.endsWith('/video-image')) return route.fulfill({ contentType: 'image/png', body: PNG_PIXEL })
    // 关联故障单的附件文件：只认已下载成功的附件序号
    if (/\/app-fault-orders\/[^/]+\/attachments\/\d+$/.test(pathname)) {
      attachments.push(pathname)
      return route.fulfill({ contentType: 'image/png', body: PNG_PIXEL })
    }
    // 质控详情：点开才按任务标识现查，用例按需给回包（不给则空对象）
    if (/\/qc-tasks\/[^/]+$/.test(pathname)) {
      qcTasks.push(pathname)
      return route.fulfill({ status: qcStatus, json: qcTask || {} })
    }
    if (!pathname.endsWith('/workbench')) return route.fulfill({ json: {} })
    details.push(pathname)
    return route.fulfill({ json: { event, review, platform_order_types: [
      { value: 'InstrumentFault', label: '仪器故障报警' },
      { value: 'FogCannon', label: '雾炮喷淋报警' },
      { value: 'PersonIntrusion', label: '人员入侵报警' },
    ] } })
  })
  await page.route('**/__smart_event_detail__', route => route.fulfill({
    // 注入的队列行带中文：显式声明 UTF-8，否则浏览器按本地编码解码成乱码
    contentType: 'text/html; charset=utf-8',
    body: `<div id="app" style="height:900px"></div>`
      + `<script>window.__SMART_EVENT_CODE__ = 'EVT-2'; window.__SMART_EVENT_ITEM__ = ${JSON.stringify(item)}</script>`
      + `<script type="module" src="/e2e/jiangsuSmartEventHarness.js"></script>`,
  }))
  await page.goto('/__smart_event_detail__')
  return { details, attachments, qcTasks }
}

test('详情两栏：左栏事件档案、右栏事件带与目标污染物曲线', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await mountDetail(page)

  const pane = page.getByRole('complementary', { name: '事件档案' })
  await expect(pane).toBeVisible()
  await expect(pane).toContainText('靖江站疑似仪器故障')
  await expect(pane).not.toContainText('告警内容')
  await expect(pane).not.toContainText('线索标签')
  // 未派单：显示系统预填的待派发工单
  await expect(pane).toContainText('待派发工单')
  await expect(pane).toContainText('靖江监测站智能事件处置工单')
  await expect(pane).toContainText('PM2.5 小时值降到 1μg/m³，请核查采样泵与流量计。')
  await expect(pane.locator('.sep-operations')).toHaveCount(0)

  // 页签行只留事件脉络与状态；完整意见直接展示在时间线卡片顶部（原协作条位置）；没有决策栏
  await expect(page.getByRole('tab', { name: '事件脉络', exact: true })).toBeVisible()
  await expect(page.locator('.sep-tab-meta')).toContainText('待复核')
  await expect(page.locator('.sep-tab-meta')).not.toContainText('AI ·')
  await expect(page.locator('.wb-decision')).toHaveCount(0)

  // 时序图：节点图例、事件带与目标污染物曲线（同区对比站并进同一行，默认显示）
  const timeline = page.getByRole('region', { name: '事件脉络', exact: true })
  const opinion = timeline.locator('.sev-opinion')
  await expect(opinion).toContainText('完整意见')
  await expect(opinion).toContainText('判定为仪器采样故障，无数据影响。')
  await expect(timeline.locator('.sev-node-legend-item').filter({ hasText: '告警触发' })).toContainText('09:00告警触发 · 仪器状态超上下限报警')
  // 已有浮窗的节点不在标题行重复列：异常开始和最新研判直接看内容
  await expect(timeline.locator('.sev-node-legend-item').filter({ hasText: '异常开始' })).toHaveCount(0)
  await expect(timeline.locator('.sev-callout[data-kind="onset"]')).toContainText('异常开始')
  const judgmentCallout = timeline.locator('.sev-callout[data-kind="judgment"]')
  await expect(judgmentCallout).toContainText('第 1 轮研判')
  // 研判浮窗只给结果短词（事件类型），标题与时间同一行，不再铺结构化结论
  await expect(judgmentCallout).toContainText('数据异常')
  await expect(judgmentCallout.locator('strong .sev-callout-time')).toContainText('12-04 11:00')
  await expect(judgmentCallout).not.toContainText('事件类型：')
  await expect(judgmentCallout).not.toContainText('判定为仪器采样故障')
  // 异常开始与线索各自成标记：09:00 的触发线索与 10:00 的线索各一个，不再被异常开始盖住
  await expect(timeline.locator('.sev-event[data-kind="onset"]')).toHaveCount(1)
  await expect(timeline.locator('.sev-event[data-kind="clue"]')).toHaveCount(2)
  await expect(timeline.locator('.sev-event[data-kind="judgment"]')).toHaveCount(1)
  const plot = timeline.locator('[aria-label="本站小时趋势"]')
  await expect(plot.locator('.fault-track-heading strong').first()).toHaveText('PM2.5')
  await expect(plot.locator('.fault-track').first()).toContainText('靖江中专')
  await expect(plot.locator('.fault-track').first()).toContainText('同区对比')
  await expect(plot.locator('.fault-track').first()).toContainText('峰值 2 μg/m³')
  await expect(timeline.getByRole('button', { name: '同区对比', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await expect(timeline.getByRole('button', { name: '风速与风向', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await expect(timeline.getByRole('button', { name: '温湿压', exact: true })).toHaveAttribute('aria-pressed', 'true')

  // 09:00 的异常开始节点：固定后只有它自己，显示「异常开始」解读（审核记录「事件脉络」区块）
  await timeline.locator('.sev-event[data-kind="onset"]').click()
  const evidence = timeline.getByRole('dialog', { name: '时序证据' })
  await expect(evidence).toBeVisible()
  await expect(evidence.locator('.sev-popup-event')).toHaveCount(1)
  await expect(evidence).toContainText('异常开始')
  await expect(evidence).toContainText('AI 解读')
  await expect(evidence).toContainText('09:00 起 PM2.5 小时值降到 1μg/m³，采样流量同步偏低。')
  await page.keyboard.press('Escape')
  await expect(evidence).toBeHidden()

  await page.screenshot({ path: testInfo.outputPath('smart-event-detail-1440.png'), fullPage: true })
  expect(errors).toEqual([])
})

test('同类告警折叠：浮窗内同类型告警默认收起，展开后逐条看原文', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const event = {
    ...baseEvent,
    clue_tags: [
      { clue_id: '1', tag_name: '仪器状态超上下限报警', tag_source: '子站报警',
        tag_object: '靖江监测站，2026年12月04日 09时 PM2.5小时值1μg/m3，采样流量 0.2L/min',
        tag_start_time: '2026-12-04T09:00:00', tag_end_time: '2026-12-04T09:00:00' },
      { clue_id: '2', tag_name: '仪器状态超上下限报警', tag_source: '子站报警',
        tag_object: '靖江监测站，2026年12月04日 09时 PM2.5小时值2μg/m3，采样流量 0.1L/min',
        tag_start_time: '2026-12-04T09:00:00', tag_end_time: '2026-12-04T09:00:00' },
    ],
  }
  await mountDetail(page, { event })
  const timeline = page.getByRole('region', { name: '事件脉络', exact: true })
  // 两条同类型的告警线索留在簇标记里，点开浮窗仍折叠成组
  await timeline.locator('.sev-event-track > .sev-event[data-kind="clue"]').click()

  const evidence = timeline.getByRole('dialog', { name: '时序证据' })
  await expect(evidence).toBeVisible()
  const group = evidence.locator('details.sev-clue-group')
  await expect(group).toHaveCount(1)
  await expect(group).not.toHaveAttribute('open')
  await expect(group.locator('summary')).toContainText('仪器状态超上下限报警')
  await expect(group.locator('summary')).toContainText('×2')
  await expect(group.locator('.sev-clue-member')).toHaveCount(2)
  await expect(group.locator('.sev-clue-member').first()).toBeHidden()
  // 异常开始独立成标记后，同类告警组不再承载它：组头不标 AI 解读，解读在单独的异常开始节点上
  await expect(group.locator('summary')).not.toContainText('AI 解读')
  await expect(group.locator('.sev-popup-ai')).toHaveCount(0)

  await group.locator('summary').click()
  await expect(group).toHaveAttribute('open', '')
  await expect(group.locator('.sev-clue-member').first()).toBeVisible()
  await expect(group).toContainText('PM2.5小时值1μg/m3')
  await expect(group).toContainText('PM2.5小时值2μg/m3')
  await page.keyboard.press('Escape')
  await expect(evidence).toBeHidden()

  // 异常开始自己的标记：弹窗只有它一条，解读挂在它身上，不在同类告警组里
  await timeline.locator('.sev-event-track > .sev-event[data-kind="onset"]').click()
  await expect(evidence).toBeVisible()
  await expect(evidence.locator('.sev-popup-event')).toHaveCount(1)
  await expect(evidence.locator('.sev-popup-event').filter({ hasText: '异常开始' }).locator('.sev-popup-ai'))
    .toContainText('采样流量同步偏低')
  await expect(evidence.locator('details.sev-clue-group')).toHaveCount(0)
})

// 质控不合格节点固定后可点开质控详情：与工单审核工作台同一面板（执行步骤、结果项、曲线、日志），
// 点开才按任务标识现查；本地详情按日同步，还没同步到的任务只给任务概要并说明原因，读不到时给错误说明
test('质控详情：固定质控节点后点开现查，弹窗复用质控详情面板；未同步只给概要并说明', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  const qcRow = {
    rId: 'qc-0001', rStart: '2026-12-04T07:00:00', createTime: '2026-12-04 07:00:00', qcType: '跨度检查', poll: 'PM2.5',
    stationName: '靖江监测站', qcResult: '不合格，相对误差超控制限', tStatusStr: '执行完成', rValue: '335.9', inac: '-0.16',
  }
  const event = {
    ...baseEvent,
    evidence_package: { ...baseEvent.evidence_package, sources: { ...baseEvent.evidence_package.sources,
      qc_history: { status: 'success', data: [qcRow] } } },
  }
  const qcDetail = {
    task: { r_id: 'qc-0001', station_name: '靖江监测站', station_code: '3093A', poll: 'PM2.5', qc_type: '跨度检查', task_type_name: '跨度检查',
      qc_result: '不合格，相对误差超控制限', task_status_label: '结束', relevant_value: 335.9, inaccuracy: -0.16,
      start_time: '2026-12-04 07:00:00', end_time: '2026-12-04 07:31:58' },
    steps: [{ name: '采样', status: 2, actions: [{ name: '流量检查', value: '2.1', status: 2 }] }],
    result_values: [{ name: '斜率', value: '1.02' }], data_values: [],
    run_logs: [{ record_time: '2026-12-04 07:05:00', target: '流量', message: '开始检查' }],
    curve: [{ time_point: '2026-12-04 07:01:00', value: 1.2, unit: 'ppb', is_qcing: true }],
  }
  const { qcTasks } = await mountDetail(page, { event, qcTask: { status: 'success', message: null, detail: qcDetail } })
  const timeline = page.getByRole('region', { name: '事件脉络', exact: true })
  // 07:00 的质控不合格离 08:31 的数采告警够远，自己成一个标记；悬停与固定都不请求详情
  const qcMarker = timeline.locator('.sev-event-track > .sev-event[data-kind="qc-fail"]')
  await expect(qcMarker).toHaveCount(1)
  await qcMarker.click()
  const evidence = timeline.getByRole('dialog', { name: '时序证据' })
  await expect(evidence).toContainText('不合格，相对误差超控制限')
  expect(qcTasks).toEqual([])

  await evidence.getByRole('button', { name: '查看质控详情' }).click()
  const dialog = page.getByRole('dialog', { name: '质控详情' })
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('靖江监测站')
  await expect(dialog.locator('.step-card')).toHaveCount(1)
  await expect(dialog).toContainText('流量检查')
  await expect(dialog).toContainText('斜率')
  await expect(dialog).toContainText('开始检查')
  await expect(dialog.locator('.sev-detail-note')).toHaveCount(0)
  expect(qcTasks).toEqual([expect.stringMatching(/\/smart-events\/EVT-2\/qc-tasks\/qc-0001$/)])
  await page.screenshot({ path: testInfo.outputPath('qc-detail-dialog.png') })
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  // Esc 关掉弹窗后回到时序证据，再按一次才关它
  await expect(evidence).toBeVisible()

  // 本地详情还没同步到：只有任务概要（没有步骤与曲线），顶部说明缺的是哪一部分
  const { qcTasks: pendingRequests } = await mountDetail(page, { event, qcTask: {
    status: 'pending_sync', message: '质控执行详情（步骤、日志、曲线）本地每天同步一次，这条任务还没同步到，稍后再查。',
    detail: { ...qcDetail, steps: [], result_values: [], run_logs: [], curve: [] },
  } })
  await timeline.locator('.sev-event-track > .sev-event[data-kind="qc-fail"]').click()
  await evidence.getByRole('button', { name: '查看质控详情' }).click()
  await expect(dialog).toBeVisible()
  await expect(dialog.locator('.sev-detail-note')).toHaveText('质控执行详情（步骤、日志、曲线）本地每天同步一次，这条任务还没同步到，稍后再查。')
  await expect(dialog).toContainText('不合格，相对误差超控制限')
  await expect(dialog.locator('.step-card')).toHaveCount(0)
  expect(pendingRequests).toEqual([expect.stringMatching(/\/qc-tasks\/qc-0001$/)])
  await page.screenshot({ path: testInfo.outputPath('qc-detail-pending.png') })

  // 读不到（如 503）：弹窗给错误说明，不渲染面板
  const { qcTasks: failedRequests } = await mountDetail(page, { event, qcStatus: 503, qcTask: {
    detail: { code: 'qc_detail_unavailable', message: '质控详情暂时无法读取，请稍后重试。' },
  } })
  await timeline.locator('.sev-event-track > .sev-event[data-kind="qc-fail"]').click()
  await evidence.getByRole('button', { name: '查看质控详情' }).click()
  await expect(dialog).toBeVisible()
  await expect(dialog.locator('.sev-detail-empty')).toHaveText('质控详情暂时无法读取，请稍后重试。')
  await expect(dialog.locator('.qc-task-detail')).toHaveCount(0)
  expect(failedRequests).toEqual([expect.stringMatching(/\/qc-tasks\/qc-0001$/)])
  expect(errors).toEqual([])
})

// 事件带上挨近的节点并成一簇：关键节点摊开成各自的标记、上下错行（线索更早也不抢领头），内容再各挂一个
// 浮窗连到自己的标记——不点开就能看到异常开始的 AI 解读、抓拍条数与首图、门禁人员、派单摘要、研判结论；
// 成串的抓拍在浮窗上并成一条，点开后弹窗里直接展开
test('合并节点：关键节点各有标记与内容浮窗，上下分行、连线相连；线索更早也不抢，点开才逐条看', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  const videoRequests = []
  page.on('request', request => { if (/\/video-image\?/.test(request.url())) videoRequests.push(new URL(request.url()).search) })
  const crowded = {
    ...baseEvent,
    operation_records: [
      { operation_id: 'op:dispatch', action: 'dispatch_order', summary: '派单处置：靖江监测站智能事件处置工单',
        actor: { username: '审核员' }, created_at: '2026-12-04T09:01:00+08:00', details: {} },
      { operation_id: 'op:platform', action: 'platform_dispatch', summary: '平台告警工单已创建：IF2612040001',
        actor: { username: 'system' }, created_at: '2026-12-04T09:06:00+08:00', details: {} },
    ],
    evidence_package: {
      ...baseEvent.evidence_package,
      sources: {
        ...baseEvent.evidence_package.sources,
        acquisition_alarm: { status: 'success', data: [
          { id: 1, lauchTime: '2026-12-04T08:31:06', descriptionDE: '总管静压突变', typeStr: '警报', source: '动环监控', processStatusStr: '未处理' },
          // 数采的浓度突变比告警线索还早 30 秒，是这一簇里最早的节点
          { id: 2, lauchTime: '2026-12-04T08:59:30', descriptionDE: 'PM2.5污染物浓度值突变', typeStr: '警报', source: '动环监控', processStatusStr: '未处理' },
        ] },
        video: { status: 'success', data: [
          { alarm_id: 101, event_type: 'FaceStrange', event_type_label: '人脸抓拍告警', captured_at: '2026-12-04 09:00:40',
            camera_name: '站房内摄像机', image_available: true },
          { alarm_id: 102, event_type: 'FaceStrange', event_type_label: '人脸抓拍告警', captured_at: '2026-12-04 09:00:50',
            camera_name: '站房内摄像机', image_available: true },
        ] },
        door: { status: 'success', data: { list: [
          { eventTime: '2026-12-04 09:00:20', personName: '王五', direction: '入', doorName: '站房门', eventType: '正常' },
        ] } },
      },
    },
  }
  await mountDetail(page, { event: crowded })
  const timeline = page.getByRole('region', { name: '事件脉络', exact: true })
  // 事件带上的节点按钮与内容浮窗（按钮里的 svg 图标也带 data-kind，只认按钮本身）
  const band = timeline.locator('.sev-event-track > .sev-event')
  const markers = kind => band.locator(`:scope[data-kind="${kind}"]`)
  const cards = timeline.locator('.sev-event-track > .sev-callout')
  const callout = kind => cards.locator(`:scope[data-kind="${kind}"]`)
  const rowOf = locator => locator.evaluate(el => parseFloat(el.style.getPropertyValue('--row')))

  // 09:00 前后不再挤成一个图标：异常开始、安防告警（两条并成一个带条数的标记）、门禁、派单、平台工单
  // 各自一个标记，线索类留成簇标记
  for (const kind of ['onset', 'door', 'dispatch', 'platform']) {
    await expect(markers(kind)).toHaveCount(1)
    await expect(markers(kind).locator('.sev-event-count')).toHaveCount(0)
  }
  await expect(markers('video')).toHaveCount(1)
  await expect(markers('video').locator('.sev-event-count')).toHaveText('2')
  await expect(markers('acquisition')).toHaveCount(1)
  await expect(markers('acquisition').locator('.sev-event-count')).toHaveText('2')
  await expect(band).toHaveCount(8)
  // 上下分侧（行位置相对落在轴线那一行的异常开始）：安防/门禁/派单依次向下排；下方放满后
  // 平台工单与线索簇翻到轴线上方（行的具体分配由布局算，不逐行钉死）
  const onsetRow = await rowOf(markers('onset'))
  expect(await rowOf(markers('video'))).toBeGreaterThan(onsetRow)
  expect(await rowOf(markers('door'))).toBeGreaterThan(await rowOf(markers('video')))
  expect(await rowOf(markers('dispatch'))).toBeGreaterThan(await rowOf(markers('door')))
  expect(await rowOf(markers('platform'))).toBeLessThanOrEqual(onsetRow)
  expect(await rowOf(markers('acquisition'))).toBeLessThanOrEqual(onsetRow)

  // 内容浮窗：六个关键节点各一条（线索簇不出浮窗），每个浮窗一条连线
  await expect(cards).toHaveCount(6)
  await expect(timeline.locator('.sev-callout-lines line')).toHaveCount(6)
  await expect(callout('onset')).toContainText('09:00 起 PM2.5 小时值降到 1μg/m³，采样流量同步偏低。')
  // 研判浮窗给结果短词与同一行的标题/时间，不是研判正文或结构化结论全文
  await expect(callout('judgment')).toContainText('第 1 轮研判')
  await expect(callout('judgment')).toContainText('数据异常')
  await expect(callout('judgment').locator('strong .sev-callout-time')).toContainText('12-04 11:00')
  await expect(callout('judgment')).not.toContainText('事件类型：')
  await expect(callout('judgment')).not.toContainText('判定为仪器采样故障')
  // 成串的抓拍并成一条：标题带条数、正文点开看抓拍，卡片本身不带图；门禁给人员与方向；派单只给标题
  await expect(callout('video')).toContainText('人脸抓拍告警')
  await expect(callout('video')).toContainText('×2')
  await expect(callout('video')).toContainText('点开看全部抓拍')
  await expect(callout('video').locator('img')).toHaveCount(0)
  await expect(callout('door')).toContainText('王五 入')
  await expect(callout('door')).toContainText('站房门')
  // 事件类型留在弹窗里逐条看，浮窗不重复
  await expect(callout('door')).not.toContainText('正常')
  await expect(callout('dispatch')).toContainText('派单处置')
  await expect(callout('dispatch')).not.toContainText('审核员')
  await expect(callout('dispatch')).not.toContainText('智能事件处置工单')
  // 平台工单同样只给标题；每张卡片直接带节点时间
  await expect(callout('platform')).toContainText('平台工单创建')
  await expect(callout('platform')).not.toContainText('IF2612040001')
  await expect(callout('onset').locator('time')).toContainText('12-04 09:00')
  // 首选侧同层被占、另一侧同层空着时，浮窗会翻到另一侧（派单在这里就是翻到上方第 2 层）：
  // 异常开始/研判在上方、抓拍/门禁在下方；每条浮窗落在自己那一侧，两两不相交，都在绘图区内
  const geometry = await cards.evaluateAll(list => {
    const track = list[0].parentElement.getBoundingClientRect()
    return {
      track: { left: track.left, right: track.right, axis: track.top + parseFloat(list[0].parentElement.style.getPropertyValue('--axis')) },
      items: list.map(el => ({ kind: el.dataset.kind, above: el.classList.contains('is-above'), ...el.getBoundingClientRect().toJSON() })),
    }
  })
  const byKind = Object.fromEntries(geometry.items.map(item => [item.kind, item]))
  for (const kind of ['video', 'door']) expect(byKind[kind].above).toBe(false)
  for (const item of geometry.items) {
    if (item.above) expect(item.bottom).toBeLessThanOrEqual(geometry.track.axis)
    else expect(item.top).toBeGreaterThanOrEqual(geometry.track.axis)
  }
  for (const [first, second] of geometry.items.flatMap((item, index) => geometry.items.slice(index + 1).map(other => [item, other]))) {
    const overlap = Math.min(first.right, second.right) - Math.max(first.left, second.left) > 0.5
      && Math.min(first.bottom, second.bottom) - Math.max(first.top, second.top) > 0.5
    expect(overlap).toBe(false)
  }
  for (const item of geometry.items) {
    expect(item.left).toBeGreaterThanOrEqual(geometry.track.left - 0.5)
    expect(item.right).toBeLessThanOrEqual(geometry.track.right + 0.5)
  }
  await page.screenshot({ path: testInfo.outputPath('merged-cluster-onset.png') })

  // 点抓拍浮窗：固定它那一条，成串的抓拍直接展开、图片逐条加载（卡片上不带图，点开前不应有图片请求）
  expect(videoRequests).toEqual([])
  await callout('video').click()
  const evidence = timeline.getByRole('dialog', { name: '时序证据' })
  await expect(evidence).toBeVisible()
  const group = evidence.locator('details.sev-video-group')
  await expect(group).toHaveAttribute('open', '')
  await expect(group.locator('summary')).toContainText('安防告警')
  await expect(group.locator('summary')).toContainText('×2')
  await expect(group.locator('.sev-clue-member')).toHaveCount(2)
  await expect(group.locator('.sev-clue-member img')).toHaveCount(2)
  // 展开弹窗后才按条取图
  expect(videoRequests).toEqual(['?alarm_id=101', '?alarm_id=102'])
  await group.locator('summary').click()
  await expect(group).not.toHaveAttribute('open')
  await group.locator('summary').click()
  await expect(group).toHaveAttribute('open', '')
  await page.keyboard.press('Escape')
  await expect(evidence).toBeHidden()

  // 点标记固定：这一簇的这一条逐条列出，线索类节点并没有丢
  await markers('onset').click()
  await expect(evidence).toBeVisible()
  await expect(evidence.locator('.sev-popup-event')).toHaveCount(1)
  await expect(evidence).toContainText('异常开始')
  await expect(evidence).toContainText('09:00 起 PM2.5 小时值降到 1μg/m³，采样流量同步偏低。')
  await page.keyboard.press('Escape')
  await expect(evidence).toBeHidden()

  // 线索簇点开仍是数采突变与告警线索两条
  await markers('acquisition').click()
  await expect(evidence).toBeVisible()
  await expect(evidence.locator('.sev-popup-event')).toHaveCount(2)
  await expect(evidence).toContainText('PM2.5污染物浓度值突变')
  await page.keyboard.press('Escape')
  await expect(evidence).toBeHidden()

  // 「内容浮窗」开关：关掉只剩标记、事件带变矮；再点恢复
  const toggle = timeline.getByRole('button', { name: '内容浮窗', exact: true })
  await expect(toggle).toHaveAttribute('aria-pressed', 'true')
  const track = timeline.locator('.sev-event-track')
  const tall = await track.evaluate(el => el.clientHeight)
  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-pressed', 'false')
  await expect(cards).toHaveCount(0)
  await expect(band).toHaveCount(8)
  expect(await track.evaluate(el => el.clientHeight)).toBeLessThan(tall)
  await toggle.click()
  await expect(cards).toHaveCount(6)

  // 存量研判没有「异常开始」：这一簇换成安防告警落在轴线，门禁/派单在下方，线索簇在上方；
  // 存量研判浮窗仍给事件类型短词，不展示研判正文
  const legacy = { ...reviewOf, sections: [] }
  await mountDetail(page, { event: crowded, review: legacy })
  const security = markers('video')
  await expect(security).toHaveCount(1)
  await expect(security.locator('.sev-event-count')).toHaveText('2')
  const videoRow = await rowOf(security)
  expect(await rowOf(markers('door'))).toBeGreaterThan(videoRow)
  expect(await rowOf(markers('dispatch'))).toBeGreaterThan(await rowOf(markers('door')))
  expect(await rowOf(markers('platform'))).toBeGreaterThan(await rowOf(markers('dispatch')))
  await expect(markers('onset')).toHaveCount(0)
  await expect(callout('onset')).toHaveCount(0)
  await expect(cards).toHaveCount(5)
  await expect(callout('judgment')).toContainText('数据异常')
  await expect(callout('judgment')).not.toContainText('判定为仪器采样故障')
  await expect(markers('acquisition').locator('.sev-event-count')).toHaveText('2')
  await expect(band).toHaveCount(7)
  await page.screenshot({ path: testInfo.outputPath('merged-cluster-video.png') })
  expect(errors).toEqual([])
})

test('推送告警与各轮研判：标题与时间同一行，研判只展示结果短词', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const roundsEvent = {
    ...baseEvent,
    ai_event_type: '合规运维核查',
    alarm_pushes: [
      { message_id: 'wx-1', queued_at: '2026-12-04T09:30:00', group: '江苏苏力', delivery: 'sent', count: 1, judgment: 'success',
        content: '【智能事件告警】靖江监测站\n12-04 09:30 · 本次合并 1 条\nPM2.5 小时值连续偏低，请现场核查采样环节。' },
    ],
    judgment_history: [
      { round: 1, completed_at: '2026-12-04T10:20:00', event_type: '数据异常待研判', final_response: '第一轮完整研判正文不应上轴。' },
      { round: 2, completed_at: '2026-12-04T10:40:00', event_type: '疑似仪器故障', final_response: '第二轮完整研判正文不应上轴。' },
    ],
    ai_judgment: { final_response: '最新一轮完整研判正文不应上轴。', completed_at: '2026-12-04T11:00:00' },
  }
  await mountDetail(page, { event: roundsEvent })
  const timeline = page.getByRole('region', { name: '事件脉络', exact: true })
  const card = kind => timeline.locator(`.sev-event-track > .sev-callout[data-kind="${kind}"]`)

  // 推送告警：标题与时间都在标题行，摘要（送达状态）仍在下面
  const push = card('push')
  await expect(push).toHaveCount(1)
  await expect(push.locator('strong .sev-callout-title')).toHaveText('推送告警')
  await expect(push.locator('strong .sev-callout-time')).toContainText('12-04 09:30')
  await expect(push.locator('p')).toContainText('已发送')

  // 各轮研判：逐轮一条，标题与时间在同一行；不展示完整研判正文，只给结果短词
  const judgments = card('judgment')
  await expect(judgments).toHaveCount(3)
  const rows = await judgments.evaluateAll(list => list.map(el => ({
    title: el.querySelector('strong .sev-callout-title')?.textContent,
    time: el.querySelector('strong .sev-callout-time')?.textContent,
    result: el.querySelector('p')?.textContent,
  })))
  expect(rows).toEqual([
    { title: '第 1 轮研判', time: '12-04 10:20', result: '数据异常待研判' },
    { title: '第 2 轮研判', time: '12-04 10:40', result: '疑似仪器故障' },
    { title: '第 3 轮研判', time: '12-04 11:00', result: '合规运维核查' },
  ])
  await expect(timeline).not.toContainText('完整研判正文不应上轴')
  await expect(timeline).not.toContainText('事件类型：')

  // 标题与时间实际在同一行：顶边对齐且时间在标题右侧
  for (const locator of [push, judgments.first()]) {
    const boxes = await locator.evaluate(el => {
      const title = el.querySelector('strong .sev-callout-title').getBoundingClientRect()
      const time = el.querySelector('strong .sev-callout-time').getBoundingClientRect()
      return { titleTop: title.top, timeTop: time.top, titleRight: title.right, timeLeft: time.left }
    })
    expect(Math.abs(boxes.titleTop - boxes.timeTop)).toBeLessThan(6)
    expect(boxes.timeLeft).toBeGreaterThanOrEqual(boxes.titleRight - 0.5)
  }

  // 节点图例默认全部选中；取消选中某类型后，该类型节点与浮窗从时间轴隐藏，图例项保留可再选
  const typeLegend = timeline.locator('.sev-type-legend-item')
  const judgmentLegend = typeLegend.filter({ hasText: 'AI 研判' })
  const pushLegend = typeLegend.filter({ hasText: '推送告警' })
  await expect(judgmentLegend).toHaveAttribute('aria-pressed', 'true')
  await expect(pushLegend).toHaveAttribute('aria-pressed', 'true')
  await judgmentLegend.click()
  await expect(judgmentLegend).toHaveAttribute('aria-pressed', 'false')
  await expect(judgments).toHaveCount(0)
  await expect(timeline.locator('.sev-event[data-kind="judgment"]')).toHaveCount(0)
  await expect(push).toHaveCount(1)
  await judgmentLegend.click()
  await expect(judgmentLegend).toHaveAttribute('aria-pressed', 'true')
  await expect(judgments).toHaveCount(3)
  await pushLegend.click()
  await expect(pushLegend).toHaveAttribute('aria-pressed', 'false')
  await expect(push).toHaveCount(0)
  await pushLegend.click()
  await expect(pushLegend).toHaveAttribute('aria-pressed', 'true')
  await expect(push).toHaveCount(1)

  // 点开推送节点：固定弹窗给摘要行与推送正文（群消息原文）
  await timeline.locator('.sev-event[data-kind="push"]').click()
  const pushEvidence = timeline.getByRole('dialog', { name: '时序证据' })
  await expect(pushEvidence).toBeVisible()
  await expect(pushEvidence).toContainText('江苏苏力 · 已发送')
  await expect(pushEvidence).toContainText('PM2.5 小时值连续偏低，请现场核查采样环节。')
  await page.keyboard.press('Escape')
  await expect(pushEvidence).toBeHidden()
})

test('已派单事件：左栏显示平台工单信息与流转记录，不再显示待派发工单', async ({ page }) => {
  const dispatched = {
    ...baseEvent,
    event_status: '待反馈', platform_order_code: 'GD202612050001',
    platform_order_type: 'InstrumentFault', platform_order_type_label: '仪器故障报警',
    operation_records: [
      { operation_id: 'op:dispatch', action: 'dispatch_order', summary: '派单处置：靖江监测站智能事件处置工单',
        actor: { username: '审核员' }, created_at: '2026-12-04T11:10:00+08:00',
        details: { order_type: 'InstrumentFault', urgency_type: 'Urgent', title: '靖江监测站智能事件处置工单',
          description: '请核查采样泵与流量计。' } },
      { operation_id: 'op:platform', action: 'platform_dispatch', summary: '平台告警工单已创建：GD202612050001',
        actor: { username: 'system' }, created_at: '2026-12-04T11:11:00+08:00', details: {} },
      { operation_id: 'op:sync', action: 'platform_order_sync', summary: '平台工单流转：现场核查',
        actor: { username: 'system' }, created_at: '2026-12-04T12:00:00+08:00', details: { node: '现场核查' } },
    ],
  }
  await mountDetail(page, {
    event: dispatched,
    item: itemOf({ row: { status: '待反馈', review_version: 2, updated_at: '2026-12-04T12:00:00', actions: { dispatch: false, archive: true } } }),
  })
  const pane = page.getByRole('complementary', { name: '事件档案' })
  await expect(pane).not.toContainText('待派发工单')
  await expect(pane).toContainText('GD202612050001')
  await expect(pane).toContainText('紧急')
  await expect(pane).toContainText('请核查采样泵与流量计。')
  await expect(pane).toContainText('流转记录')
  await expect(pane).toContainText('平台工单流转：现场核查')
  // 平台回执按时间顺序只展示一次
  await expect(pane.locator('.sep-operations li')).toHaveCount(2)
  await expect(pane.locator('.sep-operations li').first()).toContainText('平台告警工单已创建')
  await expect(pane.getByText('平台工单流转：现场核查', { exact: true })).toHaveCount(1)
  await expect(page.locator('.sep-tab-meta')).toContainText('待反馈')
})

test('关联故障工单：左栏按故障审核页版式完整展示该工单，不再显示待派发工单', async ({ page }) => {
  const code = 'FA2612260001'
  const linked = {
    ...baseEvent,
    round_changes: ["数据影响 待确认 → 无数据影响"],
    app_fault_orders: {
      [code]: {
        workingOrderCode: code, match: 'station_day_device', approval: '待省中心审核', orderStatus: 'Doing', orderStatusStr: '处理中', orderTitle: '靖江站 PM2.5 采样流量低',
        forms: [{ step: 's2', remark: '更换采样泵膜片，流量恢复 0.5L/min。', processed_at: '2026-12-04 10:40:00', process_type_label: '现场维修' }],
        // 回查落盘的完整视图：与工单审核页 work_order 来源同构
        view: { built_at: '2026-12-27T09:00:00+08:00', data: {
          order: { workingOrderCode: code, currentPointFormCode: 'FaultReview' },
          wo: {
            workingOrderCode: code, orderTypeStr: '故障工单', province: '江苏省', city: '泰州市', stationName: '靖江监测站',
            createTime: '2026-12-04T09:40:00', createUserName: '运维甲', orderTitle: '靖江站 PM2.5 采样流量低',
            orderContent: 'PM2.5 采样流量低于 0.3L/min。', orderStatusStr: '处理中',
          },
          workFlowInfo: { stepList: [
            { guid: 's1', taskName: '创建工单', formCode: 'CreateOrder' },
            { guid: 's2', taskName: '故障处理', formCode: 'FaultProcess' },
            { guid: 's3', taskName: '工单审核', formCode: 'FaultReview' },
            { guid: 's4', taskName: '工单审批', formCode: 'FaultApprove' },
          ] },
          faultDevice: { deviceTypeName: '自动监测设备', deviceBrand: '聚光科技', deviceCode: 'XH-AQM-07' },
          details: [
            { processStep: 'FaultProcess', processStepName: '现场维修', processUserName: '运维乙', faultProcessType: 1,
              processSdtTime: '2026-12-04T10:10:00+08:00', processEdtTime: '2026-12-04T10:40:00+08:00',
              processTimeStr: '2026-12-04T10:40:00+08:00', submitRemark: '更换采样泵膜片，流量恢复 0.5L/min。',
              isSubmit: true, processStatus: true },
          ],
          attachments: [
            { fileName: '现场.jpg', typeCode: 'FaultProcess', download_status: 'success', content_type: 'image/jpeg', size_bytes: 2048 },
            { fileName: '回执.pdf', typeCode: 'FaultProcess', download_status: 'failed' },
          ],
        } },
      },
    },
  }
  const { attachments } = await mountDetail(page, { event: linked })
  const pane = page.getByRole('complementary', { name: '事件档案' })
  await expect(pane.getByRole('heading', { name: '关联故障工单' })).toBeVisible()
  await expect(pane).toContainText('同站同日同设备匹配')
  await expect(pane).toContainText('待省中心审核')
  await expect(page.getByLabel('本轮变化')).toContainText('数据影响 待确认 → 无数据影响')
  const order = pane.locator(`.sep-app-order[data-order-code="${code}"]`)
  await expect(order.locator('.sep-app-order-head')).toContainText(`${code} · 处理中`)
  // 与故障审核页左栏同一版式：步骤条 → 工单类型 → 工单信息 → 故障设备 → 步骤处理 → 日志表
  await expect(order.getByRole('list', { name: '工单步骤' }).locator('.wor-wo-step-title'))
    .toHaveText(['创建工单', '故障处理', '工单审核', '工单审批'])
  await expect(order.locator('.wor-wo-maintitle')).toHaveText('故障工单')
  await expect(order.locator('.wor-order-fact').filter({ hasText: '工单号' })).toContainText(code)
  await expect(order.locator('.wor-order-fact').filter({ hasText: '站点' })).toContainText('江苏省 - 泰州市 - 靖江监测站')
  await expect(order.locator('.wor-order-fact').filter({ hasText: '工单内容' })).toContainText('PM2.5 采样流量低于 0.3L/min。')
  await expect(order.locator('.wor-order-fact').filter({ hasText: '建单人' })).toContainText('运维甲')
  await expect(order).toContainText('XH-AQM-07')
  await expect(order.locator('.wor-wo-heading')).toContainText(['工单信息', '故障设备', '故障处理', '日志表'])
  await expect(order.locator('.wor-order-fact').filter({ hasText: '处理方式' })).toContainText('现场维修')
  await expect(order.locator('.wor-order-fact').filter({ hasText: '处理说明' })).toContainText('更换采样泵膜片，流量恢复 0.5L/min。')
  await expect(order.locator('.wor-wo-table')).toContainText('现场维修')
  // 附件：已下载的经附件接口取成缩略图，下载失败的标出来；只请求下载成功的那个
  await expect(order.locator('.attachment-thumb img')).toHaveCount(1)
  await expect(order).toContainText('回执.pdf（下载失败）')
  // authFetch 统一加 /api/suyuan 前缀：只请求下载成功的那个附件
  expect(attachments.map(path => path.slice(path.indexOf('/jiangsu/smart-events/'))))
    .toEqual([`/jiangsu/smart-events/EVT-2/app-fault-orders/${code}/attachments/0`])
  // 运维已在处置：不再显示待派发工单，也不与旧摘要重复
  await expect(pane).not.toContainText('待派发工单')
  await expect(pane).not.toContainText('靖江监测站智能事件处置工单')
  await expect(pane).not.toContainText('同站同日故障单')
  // 单号可折叠完整内容
  await order.locator('.sep-app-order-head').click()
  await expect(order.locator('.wor-wo')).toHaveCount(0)
  await expect(order.locator('.sep-app-order-head')).toContainText('展开')
  await expect(pane).not.toContainText('待派发工单')
})

test('曲线开关联动：其余指标与同区对比按需展开、收起', async ({ page }) => {
  await mountDetail(page)
  const timeline = page.getByRole('region', { name: '事件脉络', exact: true })
  const plot = timeline.locator('[aria-label="本站小时趋势"]')
  await expect(plot.locator('.fault-track')).toHaveCount(3)
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['PM2.5', '风速与风向', '温湿压'])

  // 其余指标：PM10/SO2/NO2/O3/CO 有观测，展开后各自成行（CO 单位不同时另配右轴）
  await timeline.getByRole('button', { name: '其余指标', exact: true }).click()
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(
    ['PM2.5', 'PM10', 'SO2', 'NO2', 'O3', 'CO', '风速与风向', '温湿压'])
  await timeline.getByRole('button', { name: '其余指标', exact: true }).click()
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['PM2.5', '风速与风向', '温湿压'])

  // 同区对比：收起后目标行只剩本站曲线
  const peers = timeline.getByRole('button', { name: '同区对比', exact: true })
  await peers.click()
  await expect(peers).toHaveAttribute('aria-pressed', 'false')
  await expect(plot.locator('.fault-track').first()).not.toContainText('靖江中专')
  await peers.click()
  await expect(plot.locator('.fault-track').first()).toContainText('靖江中专')
})

// 温湿压：三条曲线颜色各异、各占一根纵轴——温度与湿度量程不同，不再共轴把温度压成贴底的平线
test('温湿压：温度/湿度/大气压颜色各异、各成一根纵轴，刻度与曲线同色', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await mountDetail(page)
  const timeline = page.getByRole('region', { name: '事件脉络', exact: true })
  const climate = timeline.locator('.fault-track').nth(2)
  // 图例把三条曲线都点名列出：温度不靠标题后的单位去猜
  await expect(climate.locator('.fault-track-heading')).toContainText('温度（°C）')

  const chart = await page.evaluate(async () => {
    const echarts = await import('/node_modules/.vite/deps/echarts.js')
    const option = echarts.getInstanceByDom(document.querySelector('.sev-timeline .fault-canvas')).getOption()
    const one = value => (Array.isArray(value) ? value[0] : value)
    return {
      // series.id 是行/曲线的键（温湿压的主曲线沿用组合 id climate），按曲线名称找
      series: option.series.map(item => ({ name: item.name, axis: item.yAxisIndex, color: one(item.lineStyle)?.color, type: one(item.lineStyle)?.type })),
      // 本行主轴没显式写 position（ECharts 默认在左）
      axes: option.yAxis.map(axis => ({ grid: axis.gridIndex, position: axis.position || 'left', offset: axis.offset || 0, color: one(axis.axisLabel)?.color })),
    }
  })
  const lines = ['温度', '湿度', '大气压'].map(name => chart.series.find(item => item.name === name))
  expect(lines.every(Boolean)).toBe(true)
  expect(new Set(lines.map(item => item.color)).size).toBe(3)
  // 三条线各挂一根轴，且都在温湿压这一行：温度占本行左轴，湿度另成一根左轴排在外侧，
  // 气压走右轴并画成虚线；轴的刻度文字与它的曲线同色
  const axes = lines.map(item => chart.axes[item.axis])
  const grid = axes[0].grid
  expect(axes.map(axis => axis.grid)).toEqual([grid, grid, grid])
  expect(chart.axes.filter(axis => axis.grid === grid)).toHaveLength(3)
  expect(axes.map(axis => [axis.position, axis.offset])).toEqual([['left', 0], ['left', 28], ['right', 0]])
  expect(axes.map((axis, index) => axis.color === lines[index].color)).toEqual([true, true, true])
  expect(lines.map(item => item.type)).toEqual(['solid', 'solid', 'dashed'])
})

test('完整意见在时间线卡片顶部直接展示，不再有弹窗入口', async ({ page }) => {
  await mountDetail(page)
  await expect(page.getByRole('button', { name: '完整意见' })).toHaveCount(0)
  const opinion = page.getByRole('region', { name: '事件脉络', exact: true }).locator('.sev-opinion')
  await expect(opinion).toBeVisible()
  // 一段话研判结论（审核意见缺失时回退研判正文），不再堆叠分区块标题
  await expect(opinion).toContainText('判定为仪器采样故障，无数据影响。')
  await expect(opinion).not.toContainText('事件结论')
  await expect(opinion).not.toContainText('数据分析')
})

test('平台工单反馈与人工事件反馈分开显示', async ({ page }, testInfo) => {
  await mountDetail(page, { event: { ...baseEvent, platform_order_code: 'JS001', operation_records: [
    { operation_id: 'a', action: 'event_feedback', created_at: '2026-12-04T12:00:00', details: { source: 'platform_sync', feedback: '采样泵已更换' } },
    { operation_id: 'b', action: 'event_feedback', created_at: '2026-12-04T13:00:00', details: { feedback: '流量恢复', attachments: ['现场.jpg'] } },
  ] } })
  const rows = page.locator('.sep-operations li')
  await expect(rows.first()).toContainText('平台工单反馈')
  await expect(rows.first()).toContainText('采样泵已更换')
  await expect(rows.last()).toContainText('事件反馈')
  await expect(rows.last()).toContainText('现场.jpg')
  await page.screenshot({ path: testInfo.outputPath('feedback.png') })
})
