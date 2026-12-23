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

async function mountDetail(page, { event = baseEvent, review = reviewOf, item = itemOf() } = {}) {
  const details = []
  await page.route('**/api/**', route => {
    const pathname = new URL(route.request().url()).pathname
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
  return { details }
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

  // 页签行只留事件脉络；右端是 AI 建议、状态与完整意见入口；没有决策栏
  await expect(page.getByRole('tab', { name: '事件脉络', exact: true })).toBeVisible()
  await expect(page.locator('.sep-tab-meta')).toContainText('AI · 建议通过')
  await expect(page.locator('.sep-tab-meta')).toContainText('待复核')
  await expect(page.getByRole('button', { name: '完整意见' })).toBeVisible()
  await expect(page.locator('.wb-decision')).toHaveCount(0)

  // 时序图：节点图例、事件带与目标污染物曲线（同区对比站并进同一行，默认显示）
  const timeline = page.getByRole('region', { name: '事件脉络', exact: true })
  await expect(timeline.locator('.sev-node-legend')).toContainText('11:00')
  await expect(timeline.locator('.sev-node-legend-item').filter({ hasText: '告警触发' })).toContainText('09:00告警触发 · 仪器状态超上下限报警')
  await expect(timeline.locator('.sev-node-legend-item').filter({ hasText: '异常开始' })).toContainText('09:00异常开始')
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

// 事件带上挨近的节点并成一簇、只画一个图标：数采突变、告警线索再早也不抢异常开始、安防告警、门禁、派单的图标
test('合并节点：异常开始、安防告警、门禁、派单作领头图标，线索更早也不抢，点开才逐条看', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  const crowded = {
    ...baseEvent,
    operation_records: [
      { operation_id: 'op:dispatch', action: 'dispatch_order', summary: '派单处置：靖江监测站智能事件处置工单',
        actor: { username: '审核员' }, created_at: '2026-12-04T09:01:00+08:00', details: {} },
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
            camera_name: '站房内摄像机', image_available: false },
        ] },
        door: { status: 'success', data: { list: [
          { eventTime: '2026-12-04 09:00:20', personName: '王五', direction: '入', doorName: '站房门', eventType: '正常' },
        ] } },
      },
    },
  }
  await mountDetail(page, { event: crowded })
  const timeline = page.getByRole('region', { name: '事件脉络', exact: true })
  // 事件带上的节点按钮（按钮里的 svg 图标也带 data-kind，只认按钮本身）
  const band = timeline.locator('.sev-event-track > .sev-event')
  const markers = kind => band.locator(`:scope[data-kind="${kind}"]`)

  // 09:00 前后六条不再挤成一个图标：异常开始、安防告警、门禁、派单各自一个标记，线索类留成簇标记
  const cluster = markers('onset')
  await expect(cluster).toHaveCount(1)
  for (const kind of ['onset', 'video', 'door', 'dispatch']) {
    await expect(markers(kind)).toHaveCount(1)
    await expect(markers(kind).locator('.sev-event-count')).toHaveCount(0)
  }
  await expect(markers('acquisition')).toHaveCount(1)
  await expect(markers('acquisition').locator('.sev-event-count')).toHaveText('2')
  await expect(band).toHaveCount(7)
  // 上下分侧：异常开始落在轴线，安防/门禁/派单依次在下方，线索簇在上方
  const rowOf = async kind => markers(kind).evaluate(el => el.style.getPropertyValue('--row'))
  expect(await rowOf('onset')).toBe('0px')
  expect(await rowOf('video')).toBe('22px')
  expect(await rowOf('door')).toBe('44px')
  expect(await rowOf('dispatch')).toBe('66px')
  expect(await rowOf('acquisition')).toBe('-22px')
  await page.screenshot({ path: testInfo.outputPath('merged-cluster-onset.png') })

  // 点开固定：这一簇的六条逐条列出，线索类节点并没有丢
  await cluster.click()
  const evidence = timeline.getByRole('dialog', { name: '时序证据' })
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

  // 存量研判没有「异常开始」：这一簇换成安防告警落在轴线，门禁/派单在下方，线索簇在上方
  const legacy = { ...reviewOf, sections: reviewOf.sections.filter(section => section.title !== '事件脉络') }
  await mountDetail(page, { event: crowded, review: legacy })
  const security = markers('video')
  await expect(security).toHaveCount(1)
  await expect(security.locator('.sev-event-count')).toHaveCount(0)
  expect(await rowOf('video')).toBe('0px')
  expect(await rowOf('door')).toBe('22px')
  expect(await rowOf('dispatch')).toBe('44px')
  await expect(markers('onset')).toHaveCount(0)
  await expect(markers('acquisition').locator('.sev-event-count')).toHaveText('2')
  await expect(band).toHaveCount(6)
  await page.screenshot({ path: testInfo.outputPath('merged-cluster-video.png') })
  expect(errors).toEqual([])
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

test('完整意见弹窗：研判结论、分项依据与未挂到节点的解读', async ({ page }) => {
  await mountDetail(page)
  await page.getByRole('button', { name: '完整意见' }).click()
  const dialog = page.getByRole('dialog', { name: '完整意见' })
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('靖江站疑似仪器故障')
  await expect(dialog).toContainText('审核版本 v2')
  // 研判结论全文 + 分项依据（结构化研判）
  await expect(dialog).toContainText('判定为仪器采样故障')
  await expect(dialog).toContainText('事件类型')
  await expect(dialog).toContainText('无数据影响')
  // 未挂到节点上的区块：事件结论与数据分析
  await expect(dialog).toContainText('事件结论')
  await expect(dialog).toContainText('数据分析')
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  // 关闭后焦点回到触发按钮
  await expect(page.getByRole('button', { name: '完整意见' })).toBeFocused()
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
