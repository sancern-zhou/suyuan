import { expect, test } from 'playwright/test'

// 江苏两个场景工作台的验收：选一条 → 看证据 → 决策 → 自动进入下一条，全程不离开工作台；
// 以及两个详情面板在工作台之外保持原有呈现。接口按后端契约模拟：列表接口只返回基础字段
// （没有 sections），人工处置的校验规则与 services/task_review.py 的 decide_review 一致。

const LIST_KEYS = ['review_id', 'task_id', 'task_name', 'execution_id', 'category', 'title', 'summary',
  'status', 'updated_at', 'version', 'subject_id', 'decision', 'review_basis', 'data_impact']
const DECISION_LABELS = { approve: '建议通过', reject: '建议退回', needs_evidence: '需要补证', needs_action: '需要处置' }
const at = hour => `2026-12-05T${String(hour).padStart(2, '0')}:00:00+08:00`
const faultHour = hour => `2026-12-04T${String(hour).padStart(2, '0')}:00:00+08:00`
const listShape = record => Object.fromEntries(LIST_KEYS.filter(key => key in record).map(key => [key, record[key]]))
const EXPECTED_4XX = ['/decision', '/video-image']

function makeReview({ category, subjectId, title, site, hour, decision, comment, dataImpact = [], level, sections, window }) {
  return {
    review_id: `review_${subjectId}`, task_id: `task_${category}`, task_name: category,
    execution_id: `run_${subjectId}`, category, subject_id: subjectId, title, site_name: site,
    summary: comment, status: 'pending_review', version: 1, decision, comment,
    review_basis: ['SOP-01'], checks: [], data_impact: dataImpact, evidence: [], actions: [],
    sections: sections || [{ title: category === '工单审核' ? '故障事实' : '事件类型与等级', fields: [
      { label: '申报情况', value: '运维已填报处理反馈' },
      { key: 'suggested_level', label: '建议等级', value: level || 'P2' }
    ] }],
    window, updated_at: at(hour), human_decision: null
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
      dataImpact: [
        { pollutant: 'NO', station_code: 'XH', granularity: 'hour', decision: 'partial_exclude',
          start: faultHour(8), end: faultHour(10), basis: '故障时段首检跨度异常', boundary_sources: ['小时值'] },
        // 同一指标既有待核的剔除、也有"保留"：真实工单里很常见，行首两条都要写出来
        { pollutant: 'NO', station_code: 'XH', granularity: 'hour', decision: 'keep',
          start: faultHour(11), end: faultHour(12), basis: '恢复复测后数据连续，予以保留。' },
        { pollutant: 'NO2', station_code: 'XH', granularity: 'hour', decision: 'needs_evidence',
          start: faultHour(9), end: faultHour(11), basis: '需补充 NO2 恢复核验', boundary_sources: ['恢复复测'] }
      ],
      // AI 梳理按输出契约带「事件脉络」结构节（key=event_<节点>@<该节点时刻>）：工单记录里有的
      // 节点按时刻合并挂载，故障开始/处置开始/数据恢复是数据或记录开始时刻，前端按时刻合成节点，
      // 与下方曲线同一时间轴；没有对应节点的段落收进「AI 解读」弹窗
      // FA-3 取证窗口放宽到 06:00~20:00：时间滑条的默认聚焦（故障开始→数据恢复）
      // 才能看出与全程的区别；其余工单保持 08:00~12:00
      window: { start: faultHour(6), end: faultHour(20) },
      sections: [
        { title: '工单信息', fields: [
          { key: 'work_order_no', label: '工单号', value: 'FA-3' },
          { key: 'sop_id', label: '审核SOP', value: 'SOP-01' }
        ] },
        { title: '事件脉络', fields: [
          { key: 'event_fault@2026-12-04T08:20:00+08:00', label: '故障开始', value: '08:20 起 NO 小时值失真，曲线阶跃。' },
          { key: 'event_created@2026-12-04T08:10:00+08:00', label: '工单创建', value: '兴化站自动质控跨度不合格，省中心建单，申报剔除 08—10 时。' },
          { key: 'event_fix_start@2026-12-04T09:40:00+08:00', label: '处置开始', value: '09:40 进场检查采样管路。' },
          { key: 'event_fix_end@2026-12-04T10:06:00+08:00', label: '处置结束', value: '检查采样管路并处理，10:06 完成现场维修。' },
          { key: 'event_recovered@2026-12-04T11:30:00+08:00', label: '数据恢复', value: '11:30 起小时值回归常态。' },
          { key: 'event_retest@2026-12-06T09:00:00+08:00', label: '运维单位复核', value: '复核通过：数据回稳，同意按申报剔除。' }
        ] },
        { title: '故障事实', fields: [{ label: '异常表现', value: '首检跨度不合格。' }] },
        { title: '数据影响核定', fields: [
          { label: '小时数据', value: '故障时段小时值剔除，与曲线一致，未涉及其余污染物。' }
        ] }
      ]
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

const faultPoints = values => values.map((value, index) => ({ time: faultHour(8 + index), value }))
const faultReviewSources = {
  'FA-3': {
    station_hour: {
      unit: 'μg/m³', pollutant: 'NO', comparison_pollutant: 'NO2', pollutants: ['NO', 'NO2'],
      // 现场维修发生在 10:00，同一小时 NO 缺测，NO2 实测为 0。
      points: faultPoints([42, 24, null, 18, 21]), comparison_points: faultPoints([35, 18, 0, 16, 19])
    },
    work_order: {
      // 左栏按运维平台详情版式展示：工单信息、步骤条（stepList+details 推导进度）与故障设备都要有数据
      order: { orderTitle: '兴化站自动质控跨度不合格', createTime: faultHour(8), currentPointFormCode: 'FaultReview' },
      wo: {
        workingOrderCode: 'GD202612040001', orderTitle: '兴化站自动质控跨度不合格',
        province: '江苏省', city: '泰州市', stationName: '兴化站',
        createTime: faultHour(8), createUserName: '王建单',
        orderContent: 'NO 首检跨度异常，申请核验故障时段。',
        orderTypeStr: '故障工单', orderStatusStr: '处理中',
      },
      workFlowInfo: { stepList: [
        { guid: 'step-create', taskName: '创建工单', formCode: 'CreateOrder', rank: 1 },
        { guid: 'step-process', taskName: '故障处理', formCode: 'FaultProcess', rank: 2, orderDetailDto: {
          isShow: true, isSubmit: true, isCancel: false, faultProcessType: 1,
          submitRemark: '检查采样管路并处理。', processUserName: '李处置', processTimeStr: faultHour(10),
          faultDto: { isRemote: 0 },
        } },
        { guid: 'step-review', taskName: '工单审核', formCode: 'FaultReview', rank: 3, orderDetailDto: {
          isShow: true, isSubmit: true, processStatus: true,
          submitRemark: '复核通过，同意按申报剔除。', processUserName: '赵审核', processTimeStr: '2026-12-06T09:00:00+08:00',
        } },
        { guid: 'step-approve', taskName: '工单审批', formCode: 'FaultApprove', rank: 4 },
      ] },
      faultDevice: { deviceTypeName: '自动监测设备', deviceBrand: '聚光科技', deviceCode: 'XH-AQM-01', deviceModel: 'AQMS-3000' },
      details: [
        { processStep: 'FaultProcess', processStepName: '现场维修', processUserName: '李处置',
          processSdtTime: '2026-12-04T09:30:00+08:00', processEdtTime: faultHour(10),
          processTimeStr: faultHour(10), submitRemark: '检查采样管路并处理。', isSubmit: true, processStatus: true },
        { processStepName: '恢复复测', processUserName: '李处置', processSdtTime: faultHour(10),
          processEdtTime: faultHour(11), processTimeStr: faultHour(11), submitRemark: '恢复后完成复测。', isSubmit: true, processStatus: true },
        // 真实工单的运维单位复核多发生在取证窗口（这里是 12-04 08~12 时）之后，时间轴上画不到
        { processStepName: '运维单位复核', processUserName: '赵审核', processSdtTime: '2026-12-06T08:00:00+08:00',
          processEdtTime: '2026-12-06T09:00:00+08:00', processTimeStr: '2026-12-06T09:00:00+08:00',
          submitRemark: '复核通过。', isSubmit: true, processStatus: true, overRemark: '超时 2 小时' }
      ],
      attachments: []
    },
    band: {
      pollutant: 'NO', scope: 'same_city',
      band: [10, 11].map(hour => ({ time: faultHour(hour), min: 10, median: 15, max: 20 }))
    },
    weather: { rows: [10, 11].map(hour => ({ timePoint: faultHour(hour), temperature: 18 })) }
  },
  'FA-2': {
    // 单污染物工单：同站互证曲线与同域对照并进 SO2 这一张图
    station_hour: {
      unit: 'μg/m³', pollutant: 'SO2', comparison_pollutant: 'NO2', points: faultPoints([8, 0, null, 4, 7]),
      comparison_points: faultPoints([12, 9, 7, 8, 6])
    },
    work_order: {
      order: { orderTitle: '靖江站故障期间数据缺失' },
      wo: { orderContent: 'SO2 故障期间数据缺失，申请部分剔除。' },
      details: [{ processStepName: '故障处理', processTimeStr: faultHour(9), submitRemark: '处置后等待数据恢复。' }],
      attachments: []
    },
    band: {
      pollutant: 'SO2', scope: 'same_district',
      band: [9, 10, 11].map(hour => ({ time: faultHour(hour), min: 1, median: 3, max: 6 }))
    }
  }
}

const sourcesOf = code => faultReviewSources[code] || {
  work_order: { order: { orderTitle: code }, attachments: [] }
}

const packOf = record => {
  const entry = {
    working_order_code: record.subject_id, title: record.title, site_name: record.site_name,
    pollutant: record.data_impact[0]?.pollutant || 'NO',
    site_id: record.data_impact[0]?.station_code,
    window_start: record.window?.start || faultHour(8), window_end: record.window?.end || faultHour(12),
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
      sources: Object.fromEntries(Object.entries(sourcesOf(record.subject_id)).map(([name, data]) => [name, {
        status: 'success', record_count: (data.points || data.band || data.rows)?.length ?? 1
      }]))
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
      const [, code, name] = source
      return json({ source: name, data: sourcesOf(code)[name] || null })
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

// 故障工单审核工作台的队列是浮层：点击触发器固定展开（悬停也会展开），选中工单后自动收起
async function openQueue(page) {
  await page.getByRole('button', { name: '工作项队列', exact: true }).click()
  await expect(page.locator('.wb-queue-pop')).toBeVisible()
}

test('故障工单审核：队列浮层按需展开收起，左栏原始工单，决策区与核验项不在工作台显示', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const code = page.locator('.wb-work [data-order-code]')

  // 紧凑外壳 + 队列不固定占栏：初始只有触发器，浮层收起；决策区（数据影响/审核意见/归档退回）不渲染
  await expect(page.locator('.wb-header')).toHaveCount(0)
  await expect(page.locator('.wb-item-head')).toHaveCount(0)
  await expect(page.locator('.wb-queue-pop')).toHaveCount(0)
  await expect(page.locator('.wb-decision')).toHaveCount(0)
  await expect(page.locator('.wb-review-decision')).toHaveCount(0)
  // 页签只有事件脉络与其他证据：核验项、AI 梳理都不在工作台
  await expect(page.locator('.wb-work .tl-tabs')).toContainText('事件脉络')
  await expect(page.locator('.wb-work .tl-tabs')).not.toContainText('核验项')
  await expect(page.locator('.wb-work .tl-tabs')).not.toContainText('AI 梳理')

  // 默认选中队首。工单标题在左栏顶部（只出现一次）；AI 建议与状态在页签行右端；
  // AI 研判结论摘要条不再显示（结论统一在时间线的节点解读里）
  await expect(code).toHaveAttribute('data-order-code', 'FA-3')
  const pane = page.getByRole('complementary', { name: '原始工单' })
  await expect(pane.locator('.wor-order-title')).toBeVisible()
  await expect(pane.locator('.wor-order-title')).toContainText('兴化站自动质控跨度不合格')
  await expect(page.locator('.wb-work .wor-top-title')).toHaveCount(0)
  await expect(page.locator('.wb-work .wor-tab-meta')).toContainText('AI · 建议退回')
  await expect(page.locator('.wb-work .wor-tab-meta')).toContainText('待归档')
  await expect(page.locator('.wb-work #wor-section-judgment')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '完整意见' })).toHaveCount(0)
  // 左栏按运维平台故障工单详情版式：步骤条 → 工单类型 → 工单信息（工单号/站点/建单人/工单内容/工单状态）
  // → 故障设备 → 处理过程；调度中心的条目编号（FA-3）不在左栏出现，标题字段不重复
  await expect(pane).toBeVisible()
  await expect(pane.getByRole('list', { name: '工单步骤' }).locator('.wor-wo-step-title'))
    .toHaveText(['创建工单', '故障处理', '工单审核', '工单审批'])
  await expect(pane).toContainText('GD202612040001')
  await expect(pane).toContainText('江苏省 - 泰州市 - 兴化站')
  await expect(pane).toContainText('NO 首检跨度异常，申请核验故障时段。')
  await expect(pane).toContainText('故障设备')
  await expect(pane).toContainText('XH-AQM-01')
  // 步骤处理章节（平台 FaultStepList）：故障处理方式、审核结论与处理人
  await expect(pane).toContainText('处理方式')
  await expect(pane).toContainText('现场维修')
  await expect(pane).toContainText('是否通过')
  await expect(pane).toContainText('复核通过，同意按申报剔除。')
  // 日志表（平台 OrderLogs）：8 列表头、处理状态与超时信息
  await expect(pane).toContainText('日志表')
  await expect(pane.locator('.wor-wo-table th')).toHaveText(
    ['序号', '步骤', '处理人', '开始时间', '结束时间', '说明', '处理状态', '超时信息'])
  await expect(pane.locator('.wor-wo-table')).toContainText('超时 2 小时')
  await expect(pane.locator('.wor-wo-table')).toContainText('通过')
  // 窄栏放不下 8 列表格：横向滑条可拖动
  expect(await pane.locator('.wor-wo-table-wrap').evaluate(el => el.scrollWidth > el.clientWidth)).toBe(true)
  await expect(pane).toContainText('检查采样管路并处理。')
  await expect(pane).not.toContainText('FA-3')
  await expect(pane.locator('.wor-order-facts dt').filter({ hasText: /^标题$/ })).toHaveCount(0)

  // 悬停展开浮层、点击固定；选中第二条后浮层自动收起、工作面切换，全程不离开工作台
  await page.evaluate(() => { window.__frame = document.querySelector('.workbench') })
  const trigger = page.getByRole('button', { name: '工作项队列', exact: true })
  await trigger.hover()
  await expect(page.locator('.wb-queue-pop')).toBeVisible()
  await trigger.click()
  const rows = page.locator('.wbq-option')
  await expect(rows).toHaveCount(3)
  await expect(rows.first()).toContainText('兴化站')
  await expect(rows.first()).toContainText('建议退回')
  await rows.nth(1).click()
  await expect(page.locator('.wb-queue-pop')).toHaveCount(0)
  await expect(code).toHaveAttribute('data-order-code', 'FA-2')

  // 再展开选回队首；阶段筛选在浮层里进行
  await openQueue(page)
  await page.locator('.wbq-filter', { hasText: '阶段' }).locator('select').selectOption('done')
  await expect(rows).toHaveCount(0)
  await page.locator('.wbq-filter', { hasText: '阶段' }).locator('select').selectOption('')
  await rows.first().click()
  await expect(code).toHaveAttribute('data-order-code', 'FA-3')

  // 没有人工决策入口，不会发出任何决策请求；每换一条只取一次证据包
  expect(state.decisions).toEqual([])
  expect(state.packRequests).toEqual({ 'FA-3': 2, 'FA-2': 1 })
  expect(await page.evaluate(() => document.querySelector('.workbench') === window.__frame)).toBe(true)
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('故障工单首页：待核污染物共用时间轴，默认不展开节点证据', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const work = page.locator('.wb-work')
  const timeline = work.getByRole('region', { name: '事件脉络', exact: true })
  const plot = timeline.locator('[aria-label="本站小时趋势"]')

  await expect(work.locator('[data-order-code]')).toHaveAttribute('data-order-code', 'FA-3')
  // 工单编码是平台内部编号，工作台里不展示（标题行与队列行都不出现；队列是浮层，先展开再读）
  await expect(work.locator('[data-order-code]')).not.toContainText('FA-3')
  await openQueue(page)
  await expect(page.locator('.wbq-option').first()).not.toContainText('FA-3')
  await page.getByRole('button', { name: '工作项队列', exact: true }).click()
  // 标题在左栏工单顶部；AI 建议与状态在页签行右端、不单独占行；研判摘要条不再显示
  await expect(work.locator('.wor-order-title')).toContainText('兴化站自动质控跨度不合格')
  await expect(work.locator('#wor-section-judgment')).toHaveCount(0)
  const centerOf = locator => locator.evaluate(element => {
    const box = element.getBoundingClientRect()
    return Math.round(box.top + box.height / 2)
  })
  expect(Math.abs(await centerOf(work.locator('.fault-review-suggestion')) - await centerOf(work.locator('.wor-tab-meta .status-badge')))).toBeLessThan(4)
  await expect(timeline).toBeVisible()
  await expect(plot).toBeVisible()
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['NO', 'NO2'])
  // 行首结论列出该指标的全部处置，待核的（剔除、补证）排在前，不只写"保留"
  await expect(plot.locator('.fault-track').first().locator('.fault-track-outcome'))
    .toHaveText([/^\d\d:\d\d~\d\d:\d\d 部分剔除$/, /^\d\d:\d\d~\d\d:\d\d 保留$/])
  await expect(plot.locator('.fault-track-outcome.is-flagged')).toHaveCount(2)
  await expect(plot.locator('.fault-track-source')).toHaveText(['AI 建议', 'AI 建议'])
  await expect(plot.locator('.fault-shared-axis')).toHaveCount(1)
  await expect(plot.getByRole('button', { name: /AI 建议 NO 部分剔除/ })).toBeVisible()
  await expect(plot.getByRole('button', { name: /AI 建议 NO2 需要补证/ })).toBeVisible()
  await expect(work.locator('[aria-label="节点证据"]')).toHaveCount(0)
  await expect(timeline.getByRole('dialog')).toHaveCount(0)
  await expect(timeline.getByRole('tooltip')).toHaveCount(0)
  await expect(timeline.getByRole('button', { name: '运维填报', exact: true })).toBeVisible()
  await expect(timeline.getByRole('button', { name: '同域对照', exact: true })).toHaveAttribute('aria-pressed', 'false')
  await expect(timeline.getByRole('combobox', { name: '气象', exact: true })).toHaveValue('')
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('AI 梳理挂到事件节点：浮窗 AI 解读、工作台无 AI 梳理页签与研判摘要条', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const work = page.locator('.wb-work')
  const timeline = work.getByRole('region', { name: '事件脉络', exact: true })

  // 工作台没有「AI 梳理」与「核验项」页签（独立详情保留原页签）
  await expect(work.locator('.tl-tabs')).not.toContainText('AI 梳理')
  await expect(work.locator('.tl-tabs')).not.toContainText('核验项')

  // 悬停现场维修节点：浮窗带该节点的 AI 解读摘要（「事件脉络」结构节按 key 直接挂载）
  const event = timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /现场维修/ }))
  await event.hover()
  const tooltip = timeline.getByRole('tooltip')
  await expect(tooltip).toContainText('AI 解读')
  await expect(tooltip).toContainText('检查采样管路并处理')

  // 建单节点同理：key 里的时间不必与节点时刻分毫不差，容差内即挂到工单创建
  const created = timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /工单创建/ }))
  await created.hover()
  await expect(tooltip).toContainText('省中心建单')
  await expect(tooltip).not.toContainText('检查采样管路并处理')

  // 故障开始/处置开始/数据恢复是工单记录里没有的节点：按 LLM 给定的时刻合成，
  // 与下方曲线同一时间轴（固定弹窗标题即 key 时刻）；窗口内的合成节点直接显示在事件带上
  for (const [name, text] of [
    ['12-04 08:20 故障开始', '曲线阶跃'],
    ['12-04 09:40 故障处理开始', '进场检查采样管路'],
    ['12-04 11:30 数据恢复', '小时值回归常态'],
  ]) {
    const chainNode = timeline.getByRole('button', { name, exact: true })
    await chainNode.hover()
    await expect(tooltip).toContainText('AI 解读')
    await expect(tooltip).toContainText(text)
    await page.mouse.move(4, 4)
    await page.waitForTimeout(320)
  }
  const faultNode = timeline.getByRole('button', { name: /故障开始/ })
  await faultNode.click()
  const faultDialog = timeline.getByRole('dialog', { name: '时序证据', exact: true })
  await expect(faultDialog).toContainText('12-04 08:20')
  await expect(faultDialog).toContainText('08:20 起 NO 小时值失真')
  await page.keyboard.press('Escape')
  await expect(faultDialog).toBeHidden()

  // 取证窗口之外的运维单位复核画不到时间轴上：作为小标签列在事件带标题行里（显示名统一为
  // 「运维复核」，与事件带的 displayTitle 一致），悬停同样带 AI 解读，固定后图上不画光标（窗口外没有对应的小时读数）
  const tail = timeline.getByRole('button', { name: '12-06 09:00 运维复核', exact: true })
  await expect(tail).toBeVisible()
  await tail.hover()
  await expect(tooltip).toContainText('AI 解读')
  await expect(tooltip).toContainText('复核通过：数据回稳')
  await expect(timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /运维单位复核/ }))).toHaveCount(0)
  await tail.click()
  const tailDialog = timeline.getByRole('dialog', { name: '时序证据', exact: true })
  await expect(tailDialog).toContainText('12-06 09:00')
  await expect(tailDialog).toContainText('复核通过：数据回稳，同意按申报剔除。')
  await expect(timeline.locator('.fault-cursor')).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(tailDialog).toBeHidden()

  // 点按固定看全文，Esc 关闭
  await event.click()
  const evidence = timeline.getByRole('dialog', { name: '时序证据', exact: true })
  await expect(evidence).toContainText('AI 解读')
  await expect(evidence).toContainText('10:06 完成现场维修')
  await page.keyboard.press('Escape')
  await expect(evidence).toBeHidden()

  // AI 研判结论摘要条与「完整意见」入口都不在工作台：结论统一在时间线的节点解读里，
  // 完整审核意见在任务调度中心的独立详情查看
  await expect(work.locator('#wor-section-judgment')).toHaveCount(0)
  await expect(work.getByRole('button', { name: '完整意见' })).toHaveCount(0)
  await expect(work.getByRole('dialog', { name: 'AI 解读', exact: true })).toHaveCount(0)
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('时间滑条：默认聚焦故障开始→数据恢复，事件带随缩放变化', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const timeline = page.locator('.wb-work').getByRole('region', { name: '事件脉络', exact: true })
  const plot = timeline.locator('.fault-plot')

  // 取证窗口 06:00~20:00；故障开始 08:20、数据恢复 11:30，边距 1h → 默认视野 07:20~12:30
  await expect(plot).toHaveAttribute('data-view-start', String(Date.parse('2026-12-04T07:20:00+08:00')))
  await expect(plot).toHaveAttribute('data-view-end', String(Date.parse('2026-12-04T12:30:00+08:00')))
  // 默认视野内：故障开始与数据恢复都在事件带上，各自带分类图标（不点开也能认出节点类型）
  const faultStart = timeline.getByRole('button', { name: '12-04 08:20 故障开始', exact: true })
  await expect(faultStart).toBeVisible()
  await expect(faultStart.locator('.fault-event-icon')).toHaveText('⚡')
  await expect(timeline.getByRole('button', { name: '12-04 11:30 数据恢复', exact: true }).locator('.fault-event-icon')).toHaveText('📈')
  // 事件带标题行有图例
  await expect(timeline.locator('.fault-node-legend')).toContainText('故障开始')
  await expect(timeline.locator('.fault-node-legend')).toContainText('恢复')

  // 图上滚轮放大：视野收窄，右侧的数据恢复被挤出事件带，故障开始仍在
  const box = await plot.boundingBox()
  await page.mouse.move(box.x + 60, box.y + box.height * 0.4)
  for (let index = 0; index < 8; index += 1) {
    await page.mouse.wheel(0, -300)
    await page.waitForTimeout(150)
  }
  await expect.poll(async () => Number(await plot.getAttribute('data-view-end')))
    .toBeLessThan(Date.parse('2026-12-04T12:30:00+08:00'))
  await expect(timeline.getByRole('button', { name: /数据恢复/ })).toHaveCount(0)
  await expect(timeline.getByRole('button', { name: '12-04 08:20 故障开始', exact: true })).toBeVisible()

  // 反向滚轮缩小：视野放宽后数据恢复节点回来
  for (let index = 0; index < 8; index += 1) {
    await page.mouse.wheel(0, 300)
    await page.waitForTimeout(150)
  }
  await expect(timeline.getByRole('button', { name: '12-04 11:30 数据恢复', exact: true })).toBeVisible()
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('时间滑条：拖右端手柄只收窄右边界，不触发窗口平移', async ({ page }) => {
  // 视口要给足高度：图底部的时间滑条必须在视口内，否则鼠标事件落不到滑条上
  await page.setViewportSize({ width: 1440, height: 900 })
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const plot = page.locator('.wb-work .fault-plot')
  const start = Date.parse('2026-12-04T07:20:00+08:00')
  const end = Date.parse('2026-12-04T12:30:00+08:00')
  await expect(plot).toHaveAttribute('data-view-start', String(start))
  await expect(plot).toHaveAttribute('data-view-end', String(end))

  // 滑条轨道与图同左右边距；右端手柄中心 ≈ 轨道起点 + 视野终点在全程中的比例。
  // canvas 绘制的手柄热区有像素级偏差，在估算位置附近扫描按下点；每次尝试后右界没变就换点
  const box = await plot.boundingBox()
  const trackLeft = box.x + 53
  const trackWidth = box.width - 53 - 18
  const ratio = (end - Date.parse('2026-12-04T06:00:00+08:00')) / (14 * 3600000)
  const handleX = trackLeft + trackWidth * ratio
  const handleY = box.y + box.height - 2 - 12
  let dragged = false
  for (const offset of [0, -8, 8, -16, 16, -24, 24]) {
    await page.mouse.move(handleX + offset, handleY)
    await page.mouse.down()
    await page.mouse.move(handleX + offset - 40, handleY, { steps: 6 })
    await page.mouse.up()
    await page.waitForTimeout(250)
    if (Number(await plot.getAttribute('data-view-end')) < end) { dragged = true; break }
  }
  expect(dragged).toBe(true)
  // 只改了右边界：左界不动，右界提前（若误触成窗口平移，左界会跟着变）
  await expect(plot).toHaveAttribute('data-view-start', String(start))
  await expect.poll(async () => Number(await plot.getAttribute('data-view-end'))).toBeLessThan(end)
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('故障工单首页：悬停或聚焦预览事件，点击固定并用 Esc 关闭', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const timeline = page.locator('.wb-work').getByRole('region', { name: '事件脉络', exact: true })
  const event = timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /现场维修/ }))
  const tooltip = timeline.getByRole('tooltip')
  const evidence = timeline.getByRole('dialog', { name: '时序证据', exact: true })

  await event.hover()
  await expect(tooltip).toContainText('现场维修')
  await expect(tooltip.getByText('缺测', { exact: true })).toBeVisible()
  await expect(tooltip.getByText('0 μg/m³', { exact: true })).toBeVisible()
  await expect(evidence).toBeHidden()
  await page.mouse.move(0, 0)
  await expect(tooltip).toBeHidden()

  await event.focus()
  await expect(tooltip).toBeVisible()
  await event.click()
  await page.mouse.move(0, 0)
  await expect(evidence).toBeVisible()
  await expect(evidence).toContainText('现场维修')
  await expect(evidence).toContainText('检查采样管路并处理。')
  await expect(tooltip).toBeHidden()
  await page.keyboard.press('Escape')
  await expect(evidence).toBeHidden()
  await expect(event).toBeFocused()
  await expect(tooltip).toBeHidden()
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('故障工单首页：运维填报保留图表，关闭和切换工单后复位', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const work = page.locator('.wb-work')
  const code = work.locator('[data-order-code]')
  const timeline = work.getByRole('region', { name: '事件脉络', exact: true })
  const plot = timeline.locator('[aria-label="本站小时趋势"]')
  const filing = timeline.getByRole('button', { name: '运维填报', exact: true })
  const dialog = timeline.getByRole('dialog', { name: '运维填报', exact: true })
  const band = timeline.getByRole('button', { name: '同域对照', exact: true })
  const weather = timeline.getByRole('combobox', { name: '气象', exact: true })
  const rows = page.locator('.wbq-option')

  await expect(code).toHaveAttribute('data-order-code', 'FA-3')
  await filing.click()
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('NO 首检跨度异常，申请核验故障时段。')
  await expect(dialog).toContainText('检查采样管路并处理。')
  await expect(plot.locator('canvas').first()).toBeVisible()
  await dialog.getByRole('button', { name: '关闭运维填报', exact: true }).click()
  await expect(dialog).toBeHidden()
  await expect(filing).toBeFocused()

  await filing.click()
  await expect(dialog).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await expect(filing).toBeFocused()

  await band.click()
  await expect(band).toHaveAttribute('aria-pressed', 'true')
  await weather.selectOption({ label: '气温' })
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['NO', 'NO2', '气温'])
  await filing.click()
  await expect(dialog).toBeVisible()
  await openQueue(page)
  await rows.filter({ hasText: '靖江站' }).click()
  await expect(code).toHaveAttribute('data-order-code', 'FA-2')
  await expect(dialog).toBeHidden()
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['SO2'])
  await filing.click()
  await expect(dialog).toContainText('SO2 故障期间数据缺失，申请部分剔除。')
  await expect(dialog).not.toContainText('检查采样管路并处理。')

  await openQueue(page)
  await rows.filter({ hasText: '兴化站' }).click()
  await expect(code).toHaveAttribute('data-order-code', 'FA-3')
  await expect(dialog).toBeHidden()
  await expect(band).toHaveAttribute('aria-pressed', 'false')
  await expect(weather).toHaveValue('')
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['NO', 'NO2'])
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('单污染物异常：同站互证曲线与同域对照默认并在同一张图里，多污染物才分行', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const work = page.locator('.wb-work')
  const timeline = work.getByRole('region', { name: '事件脉络', exact: true })
  const plot = timeline.locator('[aria-label="本站小时趋势"]')
  const peers = timeline.getByRole('button', { name: '同站互证', exact: true })
  const band = timeline.getByRole('button', { name: '同域对照', exact: true })
  const tooltip = timeline.getByRole('tooltip')
  const evidence = timeline.getByRole('dialog', { name: '时序证据', exact: true })

  // FA-3 有 NO、NO2 两个指标待核：各占一行，对照默认收起
  await expect(plot.locator('.fault-track')).toHaveCount(2)
  await expect(band).toHaveAttribute('aria-pressed', 'false')
  await expect(plot.locator('.fault-track-companion')).toHaveCount(0)

  await openQueue(page)
  await page.locator('.wbq-option').filter({ hasText: '靖江站' }).click()
  await expect(work.locator('[data-order-code]')).toHaveAttribute('data-order-code', 'FA-2')
  // FA-2 只有 SO2 一个指标：互证曲线与同域中位都并进这一行，默认全显示
  await expect(plot.locator('.fault-track')).toHaveCount(1)
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['SO2'])
  await expect(peers).toHaveAttribute('aria-pressed', 'true')
  await expect(band).toHaveAttribute('aria-pressed', 'true')
  await expect(plot.locator('.fault-track-companion')).toHaveText(['NO2同站互证'])
  await expect(plot.locator('.fault-band-key')).toContainText('同区县中位及范围')

  // 读数按图例顺序：主指标、互证曲线，固定后再列出同域中位
  const box = await plot.locator('.fault-canvas').boundingBox()
  const hourX = ratio => box.x + 53 + (box.width - 53 - 18) * ratio
  await page.mouse.move(hourX(0.25), box.y + box.height * 0.6)
  await expect(tooltip).toContainText('09:00')
  await expect(tooltip.getByText('0 μg/m³', { exact: true })).toBeVisible()
  await expect(tooltip.getByText('9 μg/m³', { exact: true })).toBeVisible()
  await expect(tooltip).toContainText('另有 1 项小时值')
  await page.mouse.down()
  await page.mouse.up()
  await expect(evidence).toBeVisible()
  await expect(evidence).toContainText('同区县中位')
  await expect(evidence.getByText('3 μg/m³', { exact: true })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(evidence).toBeHidden()

  // 两个开关仍然可用：收起后只剩主指标自己的曲线
  await peers.click()
  await expect(peers).toHaveAttribute('aria-pressed', 'false')
  await expect(plot.locator('.fault-track-companion')).toHaveCount(0)
  await band.click()
  await expect(band).toHaveAttribute('aria-pressed', 'false')
  await expect(plot.locator('.fault-band-key')).toHaveCount(0)
  await expect(plot.locator('.fault-track')).toHaveCount(1)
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

  // 工作台内：没有面板自带的标题栏；派单、反馈在「处置」页签里；审核与归档改由决策栏承担
  await expect(work.locator('.panel-header')).toHaveCount(0)
  await work.getByRole('tab', { name: '处置' }).click()
  await expect(work.getByRole('button', { name: '派单处理' })).toBeVisible()
  await expect(work.getByRole('button', { name: '事件反馈' })).toBeVisible()
  await expect(work.getByRole('button', { name: '审核与归档' })).toHaveCount(0)

  // 关联任务卡片只读展示轮次状态：任务执行详情页签已下线，轮次与报告统一去任务调度中心
  await expect(work.locator('.task-card.is-static').first()).toContainText('AI研判')
  await expect(work.getByText('研判执行详情与报告在任务调度中心查看。')).toBeVisible()
  await expect(page.locator('.wb-side')).toHaveCount(0)

  // 确认归档后进入下一条待处理的事件
  await bar.getByRole('button', { name: '确认归档' }).click()
  await expect(rows).toHaveCount(1)
  await expect(eventName).toHaveText('泰兴站疑似站房环境影响')

  // 换条后面板重建，「处置」页签里的任务卡片依旧只读，不出现侧栏页签
  await work.getByRole('tab', { name: '处置' }).click()
  await expect(work.locator('.task-card.is-static').first()).toBeVisible()
  await expect(work.locator('.task-card.is-static')).toHaveCount(2)
  await expect(page.locator('.wb-side')).toHaveCount(0)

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

test('视觉验收：原始工单栏与事件脉络同屏，队列浮层展开不推挤工作区', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  await expect(page.locator('.wb-work [data-order-code]')).toHaveAttribute('data-order-code', 'FA-3')
  // 研判摘要条已移除，标题在左栏工单顶部；左栏原始工单、队列把手与时间线同屏
  await expect(page.getByRole('region', { name: 'AI 研判摘要' })).toHaveCount(0)
  await expect(page.locator('.wb-work .wor-order-title')).toBeVisible()
  // 左栏原始工单、队列触发器与时间线同屏；决策区已不在工作台
  const pane = page.getByRole('complementary', { name: '原始工单' })
  await expect(pane).toBeVisible()
  await expect(page.getByRole('button', { name: '工作项队列', exact: true })).toBeVisible()
  await expect(page.locator('.fault-timeline')).toBeVisible()
  await expect(page.locator('.wb-decision')).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('fault-workbench-1440.png'), fullPage: true })

  // 浮层覆盖在工作区上（左栏位置不变），选单后自动收起
  const before = await pane.boundingBox()
  await openQueue(page)
  expect((await pane.boundingBox()).x).toBe(before.x)
  await page.screenshot({ path: testInfo.outputPath('fault-queue-overlay-1440.png'), fullPage: true })
  await page.locator('.wbq-option').nth(1).click()
  await expect(page.locator('.wb-queue-pop')).toHaveCount(0)
  await expect(page.locator('.wb-work [data-order-code]')).toHaveAttribute('data-order-code', 'FA-2')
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
  // 任务执行详情页签已下线：处置页签里的任务卡片只读，不出现右区侧栏
  await page.locator('.wb-work').getByRole('tab', { name: '处置' }).click()
  await expect(page.locator('.wb-work .task-card.is-static').first()).toBeVisible()
  await expect(page.locator('.wb-side')).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('event-disposal-1440.png'), fullPage: true })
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
  // 原版研判中心布局：处置与关联任务直接在证据分区里，不在页签里；
  // 时间线版工作台面板是另一份组件（JiangsuSmartEventWorkbenchPanel），两版并存
  await expect(page.getByRole('button', { name: '审核与归档' })).toBeVisible()
  await expect(page.locator('.workbench-index-item', { hasText: '关联任务' })).toHaveCount(1)
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})
