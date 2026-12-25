import { createServer, request as proxyRequest } from 'node:http'
import { expect, test } from 'playwright/test'
import { WORK_ORDER_REVIEW_STATUS } from '../src/services/jiangsuWorkOrderReviewWorkspace.js'
import { actionsColumnWidth, PLATFORM_CELL_CHROME, platformCellStyle, platformRowMinWidth } from '../src/components/workbench/workbenchCore.js'
import { createSmartEventReviewQueue, createWorkOrderReviewQueue } from '../src/components/management/jiangsuReviewWorkbenchQueue.js'

// 江苏工作台验收：智能事件沿用通用审核，故障工单使用当前研判版本提交反馈并留在原工单。

// 主动询问判例（C3）：与浮窗 AgentInteractionDialog 的选项契约同形。
const ASK_QUESTIONS = [{ question: '现场是否正在洒水？', header: '现场事实',
  options: [{ label: '是', description: '洒水作业中' }, { label: '否', description: '无洒水' }],
  multiSelect: false }]

const LIST_KEYS = ['review_id', 'task_id', 'task_name', 'execution_id', 'category', 'title', 'summary',
  'status', 'updated_at', 'version', 'subject_id', 'decision', 'review_basis', 'data_impact']
const DECISION_LABELS = { approve: '建议通过', reject: '建议退回', needs_evidence: '需要补证', needs_action: '需要处置' }
const at = hour => `2026-12-05T${String(hour).padStart(2, '0')}:00:00+08:00`
const faultHour = hour => `2026-12-04T${String(hour).padStart(2, '0')}:00:00+08:00`
const listShape = record => Object.fromEntries(LIST_KEYS.filter(key => key in record).map(key => [key, record[key]]))
const EXPECTED_4XX = ['/decision', '/feedback', '/video-image']

function makeReview({ category, subjectId, title, site, hour, decision, comment, dataImpact = [], level, sections, window }) {
  return {
    review_id: `review_${subjectId}`, task_id: `task_${category}`, task_name: category,
    execution_id: `run_${subjectId}`, category, subject_id: subjectId, title, site_name: site,
    summary: comment, status: 'pending_review', version: 1, decision, comment, level,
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
      // 节点按时刻合并挂载，故障开始/运维填报开始/数据恢复是数据或记录开始时刻，前端按时刻合成节点，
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
          { key: 'event_fix_start@2026-12-04T09:40:00+08:00', label: '运维填报开始', value: '09:40 进场检查采样管路。' },
          { key: 'event_fix_end@2026-12-04T10:06:00+08:00', label: '运维填报结束', value: '检查采样管路并处理，10:06 完成现场维修。' },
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
      decision: 'approve', comment: 'SO2 与 NO 同步归零且站房温度异常，判定为仪器故障，无数据影响。', level: 'P3',
      sections: [
        { title: '事件结论', fields: [
          { key: 'event_type', label: '事件类型', value: '疑似仪器故障' },
          { key: 'data_impact', label: '数据影响', value: '无数据影响' },
          { key: 'suggested_level', label: '建议等级', value: 'P3' }
        ] },
        // 结构化事件脉络：带时刻的 onset 始终独立成节点（不与线索告警合并），其余解读挂到研判节点
        { title: '事件脉络', fields: [
          { key: 'event_onset@2026-12-04T09:00:00', label: '异常开始', value: '09:00 起 PM2.5 小时值降到 1μg/m³，采样流量同步偏低。' },
          { key: 'event_cause', label: '成因判断', value: '仪器采样流量不足，与站房温度异常同时出现，判定为仪器故障。' },
          { key: 'event_alarm', label: '告警与数据', value: '两条子站报警都落在 09~10 时，与数据偏低对得上。' },
          { key: 'event_impact', label: '数据影响', value: '仅 PM2.5 受影响，同区对比站无同步变化。' }
        ] },
        { title: '数据分析', fields: [
          { key: 'station_series_analysis', label: '本站时序', value: 'PM2.5 从 12 降到 1，10 时后回升。' }
        ] }
      ]
    }),
    makeReview({
      category: '智能事件', subjectId: 'EVT-1', title: '泰兴站疑似站房环境影响', site: '泰兴站', hour: 10,
      decision: 'needs_action', comment: 'PM10 突升与站房门禁记录同时出现，建议派单现场核查。', level: 'P2'
    })
  ]
  const evt2 = records.find(record => record.subject_id === 'EVT-2')
  const evt1 = records.find(record => record.subject_id === 'EVT-1')
  Object.assign(evt2, { event_type: '数据异常', event_status: '待复核' })
  // EVT-1 已派单（待反馈）：左栏显示平台工单信息与流转，队列行不再提供派单
  Object.assign(evt1, {
    event_type: '站房环境', event_status: '待反馈', platform_order_code: 'GD202612040009',
    operation_records: [
      { operation_id: 'op:dispatch', action: 'dispatch_order', summary: '派单处置：泰兴站智能事件处置工单',
        actor: { username: '审核员' }, created_at: at(11),
        details: { order_type: 'InstrumentFault', urgency_type: 'Urgent', issued_types: ['App'], assignee: '运维处置人员',
          title: '泰兴站智能事件处置工单', description: 'PM10 突升与门禁记录同时出现，请现场核查。' } },
      { operation_id: 'op:platform', action: 'platform_dispatch', summary: '平台告警工单已创建：GD202612040009',
        actor: { username: 'system' }, created_at: at(11), details: {} },
      { operation_id: 'op:sync', action: 'platform_order_sync', summary: '平台工单流转：现场核查',
        actor: { username: 'system' }, created_at: at(12), details: { node: '现场核查' } }
    ]
  })
  return { records, decisions: [], feedback: [], dispatch: [], orderQueries: [], smartQueries: [], packRequests: {}, eventRequests: {}, resultQueries: [], sessionRequests: [], resourceRequests: [], analyzeCalls: [], viewReceipts: [], interactionPosts: [], steerCalls: [], steerStatuses: [], emitSteerApplied: false, analyzeGate: null, deferSteering: false, versionGate: null, sessionSeq: 0 }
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
    station_5minute: {
      available_pollutants: ['NO'], units: { NO: 'μg/m³' },
      coverage: { data_type_label: '原始实况（工况）' },
      points_by_pollutant: { NO: [
        { time: '2026-12-04T08:05:00+08:00', value: 39 },
        { time: '2026-12-04T08:20:00+08:00', value: 2, flag: 'PS' },
        { time: '2026-12-04T08:35:00+08:00', value: 5 },
        { time: '2026-12-04T09:00:00+08:00', value: 18 },
      ] },
    },
    qc: { qc_tasks: [{
      rId: 'QC-FA-3', sStart: '2026-12-04T08:45:00+08:00', sEnd: '2026-12-04T09:00:00+08:00',
      target_pollutant: 'NO', qcType: '跨度检查', qc_result: '不合格',
      detail: {
        task: {
          station_name: '兴化站', station_code: 'XH', unique_code: 'XH-NO-01', poll: 'NO', qc_type: '跨度检查',
          qc_result: '不合格', task_status_label: '已完成', relevant_value: 400, inaccuracy: 0.125,
          start_time: '2026-12-04T08:45:00+08:00', end_time: '2026-12-04T09:00:00+08:00',
        },
        steps: [{ name: '标气检查', status: 2, actions: [{ name: '响应浓度', value: '401 μg/m³', status: 2 }] }],
        result_values: [{ name: '任务结果', value: '不合格' }],
        data_values: [{ name: '相对误差', value: '12.50%' }],
        run_logs: [{ record_time: '2026-12-04T09:00:00+08:00', target: '跨度检查', message: '跨度检查完成，结果不合格' }],
        curve: [
          { time_point: '2026-12-04T08:45:00+08:00', value: 398, unit: 'μg/m³' },
          { time_point: '2026-12-04T08:50:00+08:00', value: 401, unit: 'μg/m³' },
          { time_point: '2026-12-04T09:00:00+08:00', value: 450, unit: 'μg/m³' },
        ],
      },
    }] },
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
    // 气象按组合进时间线：风速+风向（箭头）、温湿度+大气压
    weather: { rows: [10, 11].map(hour => ({ timePoint: faultHour(hour), windSpeed: 3.2, windDirection: 225, temperature: 18, humidity: 64, pressure: 1013 })) },
    // 门禁与安防告警：运维人员是否进入站房的关键证据节点
    door: { list: [{
      eventId: 'door-1', eventTime: '2026-12-04 10:20:00', personName: '王五', direction: '入',
      doorName: '站房门', eventName: '合法卡比对通过',
    }] },
    video: [{
      alarm_id: 101, event_type: 'FaceStrange', event_type_label: '人脸抓拍告警',
      captured_at: '2026-12-04 09:15:00', camera_name: '站房门人脸抓拍摄像机', camera_index_code: 'cam1',
      image_available: true, image_path: '', process_result: '', process_user_name: '',
    }],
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

const orderOf = record => {
  const review_state = record.review_state || (record.subject_id === 'FA-1' ? 'awaiting_judgment' : 'awaiting_review')
  const hasJudgment = review_state !== 'awaiting_judgment'
  return {
    working_order_code: record.subject_id, title: record.title, site_name: record.site_name,
    pollutant: record.data_impact[0]?.pollutant || 'NO',
    site_id: record.data_impact[0]?.station_code,
    window_start: record.window?.start || faultHour(8), window_end: record.window?.end || faultHour(12),
    status: WORK_ORDER_REVIEW_STATUS[review_state], review_state, updated_at: record.updated_at,
    review_id: hasJudgment ? record.review_id : null, review_version: hasJudgment ? record.version : null,
    decision: hasJudgment ? record.decision : null,
    data_impact_decisions: [...new Set(record.data_impact.map(item => item.decision))],
    feedback_verdict: record.feedback_verdict ?? null, feedback_reason: record.feedback_reason ?? null,
    rerun_error: record.rerun_error ?? null
  }
}

const packOf = record => {
  const entry = orderOf(record)
  const human = record.human_decision
  return {
    entry,
    human_decision: human?.action === 'confirm' ? human : null,
    index: {
      ...entry,
      judgment: entry.review_id ? {
        review_id: record.review_id, version: record.version, decision: record.decision,
        decision_label: DECISION_LABELS[record.decision], key_reason: record.key_reason, comment: record.comment,
        data_impact: record.data_impact, sections: record.sections, review_basis: record.review_basis,
        title: record.title, summary: record.summary, judged_at: record.updated_at
      } : null,
      // 与后端 apply_human_decision 回写的操作记录一致
      operations: human ? [{ action: human.action, label: human.action === 'confirm' ? '归档' : '退回',
        comment: human.comment, actor: human.actor, at: human.occurred_at, source: 'task_review_decision' }] : [],
      sources: Object.fromEntries(Object.entries(sourcesOf(record.subject_id)).map(([name, data]) => [name, {
        status: 'success', record_count: (data.points || data.band || data.rows)?.length ?? 1
      }]))
    }
  }
}

// 智能事件证据包（详情接口随事件返回）：EVT-2 有目标污染物曲线、同区对比站、气象与数采告警
const smartEventDetails = {
  'EVT-2': {
    // 站点编码用于把本站从同区对比站里排除
    site_id: '3093A',
    clue_tags: [
      { clue_id: '1', tag_name: '仪器状态超上下限报警', tag_source: '子站报警',
        tag_object: '靖江监测站，2026年12月04日 09时 PM2.5小时值1μg/m3，采样流量 0.2L/min',
        tag_start_time: '2026-12-04T09:00:00', tag_end_time: '2026-12-04T09:00:00' },
      { clue_id: '2', tag_name: '监测数据实时报警', tag_source: '子站报警',
        tag_object: '靖江监测站，2026年12月04日 10时 PM2.5小时值2μg/m3',
        tag_start_time: '2026-12-04T10:00:00', tag_end_time: '2026-12-04T10:00:00' },
    ],
    evidence_package: {
      time_windows: {
        day: { start: '2026-12-04 00:00:00', end: '2026-12-04 23:59:59' },
        event: { start: '2026-12-04 09:00:00', end: '2026-12-04 10:00:00' },
      },
      collection_policy: { instrument_target_pollutants: ['PM2.5'] },
      sources: {
        monitoring: { status: 'success', data: { station_hour: { data: [8, 9, 10, 11].map((hour, index) => ({
          timePoint: `2026-12-04 ${String(hour).padStart(2, '0')}:00:00`,
          pM2_5: [12, 1, 2, 11][index], pM10: [30, 28, 29, 31][index], sO2: 5, nO2: 20, o3: 40, co: 0.6,
        })) } } },
        comparison: { status: 'success', data: [8, 9, 10, 11].flatMap((hour, index) => [
          { timePoint: `2026-12-04 ${String(hour).padStart(2, '0')}:00:00`, code: '3093A', name: '靖江监测站', pM2_5: [12, 1, 2, 11][index] },
          { timePoint: `2026-12-04 ${String(hour).padStart(2, '0')}:00:00`, code: '3092A', name: '靖江中专', pM2_5: [10, 11, 9, 12][index] },
        ]) },
        weather: { status: 'success', data: [8, 9, 10, 11].map(hour => ({
          timePoint: `2026-12-04T${String(hour).padStart(2, '0')}:00:00`,
          windSpeed: 2.5, windDirection: 210, temperature: 5, humidity: 80, pressure: 1020,
        })) },
        acquisition_alarm: { status: 'success', data: [
          { id: 66697, lauchTime: '2026-12-04T08:31:06', descriptionDE: '总管静压突变', typeStr: '警报',
            source: '动环监控', processStatusStr: '未处理' },
        ] },
        instrument_status: { status: 'success', data: { series: [
          { p: 'PM2.5', param: 'sampleFlow', first_t: '2026-12-04T08:00:00', last_t: '2026-12-04T10:00:00', unit: 'L/min' },
        ] } },
        qc_history: { status: 'empty', data: [] },
        door: { status: 'empty', data: { list: [] } },
        compliance: { status: 'empty', data: [] },
      },
    },
  },
  'EVT-1': {
    clue_tags: [
      { clue_id: '3', tag_name: '站房环境报警', tag_source: '站房设备',
        tag_object: '泰兴监测站，2026年12月04日 09时 站房温度超上限',
        tag_start_time: '2026-12-04T09:00:00', tag_end_time: '2026-12-04T09:00:00' },
    ],
    evidence_package: {
      time_windows: {
        day: { start: '2026-12-04 00:00:00', end: '2026-12-04 23:59:59' },
        event: { start: '2026-12-04 09:00:00', end: '2026-12-04 10:00:00' },
      },
      sources: {
        monitoring: { status: 'success', data: { station_hour: { data: [] } } },
        door: { status: 'success', data: { list: [
          { eventTime: '2026-12-04 09:05:00', personName: '王五', direction: '入', doorName: '站房门', eventType: '正常' },
        ] } },
      },
    },
  },
}

const eventOf = record => {
  const extra = smartEventDetails[record.subject_id] || {}
  return {
    event_id: record.subject_id, event_name: record.title, site_name: record.site_name,
    site_id: extra.site_id || record.subject_id,
    event_type: record.event_type || '疑似仪器故障', ai_event_type: record.event_type || '疑似仪器故障',
    event_status: record.event_status || '待复核',
    review_id: record.review_id, archived: record.status === 'archived',
    latest_occurrence_time: '2026-12-04 09:00:00', event_start_time: '2026-12-04 08:00:00', event_end_time: '2026-12-04 10:00:00',
    ai_suggested_level: record.level || 'P2', ai_data_impact: record.ai_data_impact || '无数据影响',
    ai_task_priority: record.ai_task_priority,
    ai_structured_judgment: record.ai_structured_judgment,
    ai_judgment: { final_response: record.comment, completed_at: '2026-12-04T11:00:00' },
    judgment_history: [], operation_records: record.operation_records || [],
    platform_order_code: record.platform_order_code || null,
    platform_order_type: record.platform_order_code ? 'InstrumentFault' : null,
    platform_order_type_label: record.platform_order_code ? '仪器故障报警' : null,
    dispatch_draft: {
      order_type: 'InstrumentFault', order_type_label: '仪器故障报警', urgency_type: 'Middle',
      issued_types: ['App'], assignee: '运维处置人员',
      title: `${record.site_name}智能事件处置工单`, description: record.comment,
    },
    clue_tags: extra.clue_tags || [], clue_count: extra.clue_tags?.length || 0,
    source_alarm_rule_type: extra.clue_tags?.[0]?.tag_name || '待识别',
    evidence_package: extra.evidence_package || { sources: {}, gaps: [] },
  }
}

// 工作台队列行：与后端 query_workbench_events_async 同口径的最小实现
const eventRowOf = record => {
  const archived = record.status === 'archived'
  const cardStatus = record.card_status || null
  const reviewState = archived ? 'archived'
    : ['待执行', '待调度', '执行中'].includes(cardStatus) ? 'rerunning'
      : cardStatus === 'failed' ? 'rerun_failed'
        : record.status === 'rejected' ? 'rejected' : 'awaiting_review'
  const eventStatus = archived ? '已归档' : record.status === 'rejected' ? '待复核' : record.event_status || '待复核'
  const status = archived ? '已归档'
    : reviewState === 'rerunning' ? '待增量研判'
      : reviewState === 'rerun_failed' ? '增量研判失败'
        : reviewState === 'rejected' ? '已退回' : eventStatus
  const detail = eventOf(record)
  return {
    event_id: record.subject_id, event_name: record.title, site_name: record.site_name, site_id: record.subject_id,
    event_type: record.event_type || '疑似仪器故障', ai_suggested_level: record.level || 'P2',
    review_state: reviewState, stage: { awaiting_review: 'review', rerunning: 'working', rejected: 'working', rerun_failed: 'working', archived: 'done' }[reviewState],
    status, event_status: eventStatus, review_id: record.review_id, review_version: record.version,
    review_status: record.status, decision: record.decision, ai_summary: record.summary,
    ai_data_impact: detail.ai_data_impact, ai_advice: record.comment, updated_at: record.updated_at,
    dispatch_draft: detail.dispatch_draft, platform_order_code: record.platform_order_code || null,
    // 人工处置只有派单与归档：事件反馈由平台工单完结回流写入，行上没有反馈入口
    actions: {
      dispatch: !archived && ['待复核', '已反馈'].includes(eventStatus),
      archive: reviewState === 'awaiting_review' && ['pending_review', 'in_disposal'].includes(record.status),
    },
  }
}

// 装上接口模拟并打开夹具页。没有模拟到的请求记入 unexpected：场景包不该调用列表与详情之外的接口。
// keepDefaultDates：时间筛选默认最近一周。夹具数据是固定的历史日期（2026-12-04/05），默认会被筛掉，
// 所以多数用例进来先清空日期；默认值本身的断言用 keepDefaultDates 单独做。
async function open(page, { workbench, panel, code, subject, keepDefaultDates = false, questionStream }) {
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
    if (questionStream && pathname.endsWith('/agent/analyze')) {
      state.analyzeCalls.push(route.request().postDataJSON())
      return route.continue()
    }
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

    if (pathname.endsWith('/work-order-reviews')) {
      state.orderQueries.push(url.searchParams)
      const orders = state.records.filter(record => record.category === '工单审核').map(orderOf)
      const limit = Number(url.searchParams.get('limit') || 50)
      const offset = Number(url.searchParams.get('offset') || 0)
      return json({ orders: orders.slice(offset, offset + limit), statuses: Object.values(WORK_ORDER_REVIEW_STATUS), total: orders.length })
    }
    const feedbackCode = /\/work-order-reviews\/([^/]+)\/feedback$/.exec(pathname)?.[1]
    if (feedbackCode) {
      const record = state.records.find(item => item.subject_id === feedbackCode)
      const body = route.request().postDataJSON()
      state.feedback.push({ code: feedbackCode, ...body })
      if (state.beforeFeedback) await state.beforeFeedback(record, body)
      if (record.review_id !== body.review_id || record.version !== body.version || orderOf(record).review_state !== 'awaiting_review') {
        return route.fulfill({ status: 409, json: { detail: '工单研判结果已更新，请刷新后反馈' } })
      }
      if (body.verdict === 'fail' && !body.reason?.trim()) {
        return route.fulfill({ status: 422, json: { detail: '不通过时必须填写原因' } })
      }
      record.version += 1
      record.review_state = body.verdict === 'pass' ? 'passed' : 'rerun_queued'
      record.feedback_verdict = body.verdict
      record.feedback_reason = body.reason ?? null
      return json({ entry: orderOf(record) })
    }
    const source = /\/work-order-reviews\/([^/]+)\/sources\/([^/]+)$/.exec(pathname)
    if (source) {
      const [, code, name] = source
      return json({ source: name, data: sourcesOf(code)[name] || null })
    }
    const orderVideoImage = /\/work-order-reviews\/([^/]+)\/video-image$/.exec(pathname)
    if (orderVideoImage) {
      if (url.searchParams.get('alarm_id') !== '101') {
        return route.fulfill({ status: 404, json: { detail: 'video_image_not_found' } })
      }
      return route.fulfill({
        status: 200, contentType: 'image/png',
        body: Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAFgwJ/lD2w0QAAAABJRU5ErkJggg==', 'base64'),
      })
    }
    const pack = /\/work-order-reviews\/([^/]+)$/.exec(pathname)
    if (pack) {
      state.packRequests[pack[1]] = (state.packRequests[pack[1]] || 0) + 1
      return json(packOf(state.records.find(item => item.subject_id === pack[1])))
    }

    // 智能事件工作台队列：服务端分页、阶段计数与筛选项（与后端 query_workbench_events_async 同口径的最小实现）
    if (pathname.endsWith('/smart-events/workbench')) {
      state.smartQueries.push(url.searchParams)
      const stage = url.searchParams.get('stage') || ''
      const universe = state.records.filter(record => record.category === '智能事件').map(eventRowOf)
      let matched = universe
      const keyword = (url.searchParams.get('keyword') || '').trim().toLowerCase()
      if (keyword) matched = matched.filter(row => [row.event_id, row.event_name, row.site_name]
        .some(value => String(value || '').toLowerCase().includes(keyword)))
      const site = url.searchParams.get('site') || ''
      if (site) matched = matched.filter(row => row.site_name === site)
      const status = url.searchParams.get('status') || ''
      if (status) matched = matched.filter(row => row.event_status === status)
      const decision = url.searchParams.get('decision') || ''
      if (decision) matched = matched.filter(row => row.decision === decision)
      const eventType = url.searchParams.get('event_type') || ''
      if (eventType) matched = matched.filter(row => row.event_type === eventType)
      const dataImpact = url.searchParams.get('data_impact') || ''
      if (dataImpact) matched = matched.filter(row => row.ai_data_impact === dataImpact)
      const counts = { review: 0, blocked: 0, working: 0, queued: 0, done: 0 }
      for (const row of matched) counts[row.stage] += 1
      const stageOrder = ['review', 'blocked', 'working', 'queued', 'done']
      const selected = (stage === 'all' ? matched : stage ? matched.filter(row => row.stage === stage)
        : matched.filter(row => row.stage !== 'done'))
        .sort((left, right) => stageOrder.indexOf(left.stage) - stageOrder.indexOf(right.stage)
          || String(right.updated_at).localeCompare(String(left.updated_at)))
      const limit = Number(url.searchParams.get('limit') || 50)
      const offset = Number(url.searchParams.get('offset') || 0)
      return json({
        events: selected.slice(offset, offset + limit), total: selected.length, counts,
        filters: {
          sites: [...new Set(universe.map(row => row.site_name))].sort(),
          types: [...new Set(universe.map(row => row.event_type))].sort(),
          statuses: [...new Set(universe.map(row => row.event_status))].sort(),
        },
        platform_order_types: [
          { value: 'InstrumentFault', label: '仪器故障报警' },
          { value: 'FogCannon', label: '雾炮喷淋报警' },
          { value: 'PersonIntrusion', label: '人员入侵报警' }
        ]
      })
    }
    const smartDetail = /\/smart-events\/(EVT-[^/]+)\/workbench$/.exec(pathname)
    if (smartDetail) {
      state.eventRequests[smartDetail[1]] = (state.eventRequests[smartDetail[1]] || 0) + 1
      const record = state.records.find(item => item.subject_id === smartDetail[1])
      return json({
        event: eventOf(record), review: record.missing_review ? null : record,
        platform_order_types: [
          { value: 'InstrumentFault', label: '仪器故障报警' },
          { value: 'FogCannon', label: '雾炮喷淋报警' },
          { value: 'PersonIntrusion', label: '人员入侵报警' }
        ]
      })
    }
    const smartDispatch = /\/smart-events\/(EVT-[^/]+)\/dispatch-order$/.exec(pathname)
    if (smartDispatch) {
      const record = state.records.find(item => item.subject_id === smartDispatch[1])
      const body = route.request().postDataJSON()
      state.dispatch.push({ code: smartDispatch[1], ...body })
      record.platform_order_code = 'GD202612050001'
      record.event_status = '待反馈'
      record.operation_records = [...(record.operation_records || []), {
        operation_id: 'op:dispatch', action: 'dispatch_order', summary: `派单处置：${body.title}`,
        actor: { username: '审核员' }, created_at: at(12), details: { ...body }
      }]
      return json({ event: eventOf(record) })
    }
    // 事件反馈接口已下线：没有模拟，场景包若再调用会记入 unexpected 让用例失败。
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

    // 运行中补充：接受并记录，供收尾退回队列时回填 input_id。
    // steerStatuses 可按次指定非 200 响应（首轮会话目录/注册表尚未落位时的 404 场景）。
    const steer = /\/agent\/([^/]+)\/steer$/.exec(pathname)
    if (steer && route.request().method() === 'POST') {
      const body = route.request().postDataJSON()
      state.steerCalls.push({ session_id: decodeURIComponent(steer[1]), ...body })
      if (state.steerStatuses.length) {
        const status = state.steerStatuses.shift()
        if (status !== 200) return route.fulfill({ status, json: { detail: 'session_not_found' } })
      }
      state.lastSteerInputId = body.input_id
      state.lastSteerMessage = body.message
      return json({ success: true, accepted: true, session_id: decodeURIComponent(steer[1]) })
    }

    // 结构化提问回答：浮窗把 decision/answers 提交到受鉴权交互端点
    const interaction = /\/agent\/([^/]+)\/interactions\/([^/]+)$/.exec(pathname)
    if (interaction && route.request().method() === 'POST') {
      const body = route.request().postDataJSON()
      state.interactionPosts.push({
        session_id: decodeURIComponent(interaction[1]),
        interaction_id: decodeURIComponent(interaction[2]), ...body
      })
      const pending = questionStream?.pending
      if (!pending || body.run_id !== pending.runId || body.work_item?.subject_id !== pending.workItem.subject_id) {
        return route.fulfill({ status: 409, json: { detail: 'question_binding_mismatch' } })
      }
      questionStream.finish(body.decision === 'answer' ? 'resolved' : 'cancelled', body.decision)
      return json({ status: 'resolved', continuation: 'same_run', run_id: pending.runId,
        interaction_id: interaction[2], decision: body.decision })
    }

    // 同轮视图回执：页面把实际结果提交给受鉴权的回执接口
    const viewReceipt = /\/agent\/([^/]+)\/workbench\/view-receipts$/.exec(pathname)
    if (viewReceipt && route.request().method() === 'POST') {
      const body = route.request().postDataJSON()
      state.viewReceipts.push({ session_id: decodeURIComponent(viewReceipt[1]), ...body })
      return json({ success: true, request_id: body.request_id,
        session_id: decodeURIComponent(viewReceipt[1]), status: body.status,
        business_object: 'EVT-2', run_id: 'run-e2e' })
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
    // 工作台对话浮窗复用主对话区的输入框：常用问题、技能与会话详情（选中态恢复用）按空处理
    if (pathname.endsWith('/project/coordinator/quick-prompts')) return json({ items: [] })
    if (pathname.endsWith('/skills')) return json({ skills: [] })
    if (/\/sessions\/[^/]+$/.test(pathname)) return json({ metadata: {} })

    // 工作台对话浮窗：回流式应答，session_id 回传请求里的那个，事件才落回同一条对话
    if (pathname.endsWith('/agent/analyze')) {
      const body = route.request().postDataJSON()
      state.analyzeCalls.push(body)
      if (state.analyzeGate) {
        const gate = state.analyzeGate
        state.analyzeGate = null
        await gate.promise
      }
      if (String(body.query || '').startsWith('查版本')) {
        if (state.versionGate) {
          const gate = state.versionGate
          state.versionGate = null
          await gate
        }
        const subject = body.work_item?.subject_id
        const isEvent = body.work_item?.kind === 'smart_event'
        const versionData = isEvent
          ? { judgment: { event_id: subject } }
          : { working_order_code: subject }
        const versionSession = body.session_id || `workbench-version-${state.sessionSeq + 1}`
        return route.fulfill({ contentType: 'text/event-stream', body:
          `data: ${JSON.stringify({ type: 'start', data: { session_id: versionSession, mode: body.mode } })}\n\n` +
          `data: ${JSON.stringify({ type: 'tool_result', data: {
            tool_name: isEvent ? 'jiangsu_fetch_event_judgment' : 'jiangsu_fetch_work_order_review_context',
            result: { success: true, data: { ...versionData,
              refresh_required: true, page_version: 1, current_version: 2 } } } })}\n\n` +
          `data: ${JSON.stringify({ type: 'complete', data: { session_id: versionSession, answer: '页面版本已落后。' } })}\n\n` })
      }
      const command = state.makeCommand?.(body.work_item)
      const toolEvent = command ? 'data: ' + JSON.stringify({ type: 'tool_result', data: {
        tool_name: 'workbench_view', tool_use_id: 'test-view',
        result: { success: true, ui_command: command }
      } }) + '\n\n' : ''
      // 新对话在真实后端会分配新会话；夹具每次无 session_id 时也给出唯一值，
      // 才能验证两个工作台、同台新建对话之间的会话隔离。
      state.sessionSeq += 1
      const sessionId = body.session_id || `workbench-conversation-${state.sessionSeq}`
      // 被接受的运行中补充在收尾前由后端回报 steering_applied，前端据此把挂起的引导标为已应用。
      const appliedEvent = state.emitSteerApplied && state.steerCalls.length
        ? `data: ${JSON.stringify({ type: 'steering_applied', data: {
            session_id: sessionId, messages: [state.lastSteerMessage],
            input_ids: [state.lastSteerInputId], count: 1 } })}\n\n`
        : ''
      return route.fulfill({ contentType: 'text/event-stream', body:
        `data: ${JSON.stringify({ type: 'start', data: { session_id: sessionId, mode: body.mode } })}\n\n` +
        toolEvent + appliedEvent + (state.deferSteering
          ? (state.deferSteering = false, `data: ${JSON.stringify({ type: 'steering_deferred', data: {
              inputs: [{ input_id: state.lastSteerInputId, message: state.lastSteerMessage, work_item: state.steerCalls.at(-1)?.work_item || null }] } })}\n\n`)
          : '') +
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
  const attributes = workbench
    ? `data-workbench="${workbench}"${subject ? ` data-subject="${subject}"` : ''}`
    : `data-panel="${panel}" data-code="${code}"`
  await page.route('**/__workbench_e2e__', route => route.fulfill({
    contentType: 'text/html',
    body: `<div id="app" ${attributes} style="height:900px"></div><script type="module" src="/e2e/jiangsuWorkbenchHarness.js"></script>`
  }))
  await page.goto(questionStream ? `${questionStream.origin}/__workbench_e2e__` : '/__workbench_e2e__')
  // 清空默认时间筛选：先等队列挂载完（筛选区与列表同一组件），开始日期一清空，早于今天的夹具数据就重新进入队列
  if (!keepDefaultDates && !subject && workbench) {
    await page.locator('[data-workbench-queue]').waitFor({ state: 'attached' })
    await clearDefaultDates(page)
    await expect(page.locator('.wbq-option').first()).toBeVisible()
  }
  return { state, errors, unexpected }
}

// 时间筛选默认最近一周，夹具数据是固定历史日期会被默认筛掉。
// open 进来时已清过一次；page.reload 之后默认条件会回来，进详情前再清一次（已是空值时不触发取数）。
async function clearDefaultDates(page) {
  const start = page.locator('.wbq-range input').first()
  if (!(await start.count())) return
  const end = page.locator('.wbq-range input').nth(1)
  if (!(await start.inputValue()) && !(await end.inputValue())) return
  await start.fill('')
  await end.fill('')
  await end.press('Tab')
}

// 详情页顶部是图标式队列开关：点开后在下拉浮层里换工单；队列页本身没有这个按钮
async function openQueue(page) {
  await page.getByRole('button', { name: '工作项队列', exact: true }).click()
  await expect(page.locator('.wb-queue-pop')).toBeVisible()
}

// 队列优先：进入工作台先落在队列页，点对应行的「详情」才进详情
async function enterDetail(page, code = 'FA-3') {
  // page.reload 之后默认时间筛选会回来，进详情前先清掉（见 clearDefaultDates）
  await clearDefaultDates(page)
  const row = page.locator('.wbq-option').filter({ hasText: code })
  await expect(row).toHaveCount(1)
  await row.getByRole('button', { name: '详情', exact: true }).click()
  await expect(page.locator('.wb-work [data-order-code]')).toHaveAttribute('data-order-code', code)
  // 队列页离开有收缩动画（约 280ms）：等它摘掉再量尺寸/截图/操作，避免抓到过渡帧
  await expect(page.locator('.wb-queue-page')).toHaveCount(0)
}

// 平台表格（队列页）的实测：表头与首行各列的宽度、列线、单元格高度
const platformTable = page => page.evaluate(() => {
  const round = value => Math.round(value * 10) / 10
  const head = [...document.querySelectorAll('.wbq-head span')]
  const row = document.querySelector('.wbq-option')
  const cells = [...row.querySelectorAll('.wbq-cell')]
  const line = element => getComputedStyle(element).borderRightStyle
  return {
    headWidths: head.map(cell => round(cell.getBoundingClientRect().width)),
    widths: cells.map(cell => round(cell.getBoundingClientRect().width)),
    headLines: head.map(line),
    lines: cells.map(line),
    heights: cells.map(cell => round(cell.getBoundingClientRect().height)),
    headHeight: round(document.querySelector('.wbq-head').getBoundingClientRect().height),
    rowHeight: round(row.getBoundingClientRect().height)
  }
})
// 队列渲染时的列 = 场景声明的列 + 骨架追加的操作列（宽度按按钮估）
const renderedColumns = queue => [...queue.columns, { key: '__actions', width: actionsColumnWidth(queue.rowActions) }]

test('故障工单审核：队列浮层、左栏原始工单与详情信息', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const code = page.locator('.wb-work [data-order-code]')

  // 队列优先：进入先落在全宽队列页，不渲染详情；决策区（数据影响/审核意见/归档退回）不出现
  await expect(page.locator('[data-queue-page]')).toBeVisible()
  await expect(page.locator('.wb-header')).toHaveCount(0)
  await expect(page.locator('.wb-item-head')).toHaveCount(0)
  await expect(page.locator('.wb-work')).toHaveCount(0)
  await expect(page.locator('.wb-queue-pop')).toHaveCount(0)
  await expect(page.locator('.wb-decision')).toHaveCount(0)
  await expect(page.locator('.wb-review-decision')).toHaveCount(0)

  // 队列表格按运维平台故障工单列表取列：站点/工单号/工单标题/AI 建议/审核状态/更新时间 + 操作
  await expect(page.locator('.wbq-head span')).toHaveText(
    ['站点', '工单号', '工单标题', 'AI 建议', '审核状态', '更新时间', '操作'])
  const rows = page.locator('.wbq-option')
  await expect(rows).toHaveCount(3)
  await expect(rows.first()).toContainText('兴化站')
  await expect(rows.first()).toContainText('FA-3')
  await expect(rows.first()).toContainText('建议退回')

  // 平台列表口径的筛选：阶段是用户口径的三个选项（内部研判状态不出现），站点、审核状态在队列页直出
  const stageSelect = page.locator('.wbq-filter', { hasText: '阶段' }).locator('select')
  await expect(stageSelect.locator('option')).toHaveText(['未结束', '待我处理', '待研判', '已完成', '全部阶段'])
  await stageSelect.selectOption('working')
  await expect(rows).toHaveCount(1)
  await stageSelect.selectOption('review')
  await expect(rows).toHaveCount(2)
  await stageSelect.selectOption('done')
  await expect(rows).toHaveCount(0)
  await stageSelect.selectOption('')
  await expect(rows).toHaveCount(3)
  const siteFilter = page.locator('.wbq-filter', { hasText: '站点' }).locator('select')
  await siteFilter.selectOption('兴化站')
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toContainText('兴化站')
  await siteFilter.selectOption('')
  const statusFilter = page.locator('.wbq-filter', { hasText: '审核状态' }).locator('select')
  await statusFilter.selectOption('待人工反馈')
  await expect(rows).toHaveCount(2)
  await statusFilter.selectOption('待研判')
  await expect(rows).toHaveCount(1)
  await statusFilter.selectOption('')
  await expect(rows).toHaveCount(3)

  // 点「详情」进入详情页；队列收缩为顶部图标栏
  await page.evaluate(() => { window.__frame = document.querySelector('.workbench') })
  await enterDetail(page, 'FA-3')
  await expect(page.locator('[data-queue-page]')).toHaveCount(0)

  // 工作台只剩「事件脉络」页签：核验项、AI 梳理、其他证据都不在工作台（证据都在时间线上）
  await expect(page.locator('.wb-work .tl-tabs')).toContainText('事件脉络')
  await expect(page.locator('.wb-work .tl-tabs')).not.toContainText('核验项')
  await expect(page.locator('.wb-work .tl-tabs')).not.toContainText('AI 梳理')
  await expect(page.locator('.wb-work .tl-tabs')).not.toContainText('其他证据')

  // 工单标题在左栏「工单信息」里（与平台详情页一致，只出现一次）；
  // AI 建议与状态在页签行右端；通过/不通过只在队列操作列，详情页只保留关键理由入口
  const pane = page.getByRole('complementary', { name: '原始工单' })
  await expect(pane.locator('.wor-order-fact').filter({ hasText: '工单标题' })).toContainText('兴化站自动质控跨度不合格')
  await expect(page.locator('.wb-work .wor-top-title')).toHaveCount(0)
  // 详情页顶部图标栏不再重复工单标题与站点：标题只在左栏「工单信息」里出现一次
  await expect(page.locator('.wb-queue-topbar')).not.toContainText('兴化站自动质控跨度不合格')
  await expect(page.locator('.wb-queue-topbar')).not.toContainText('兴化站')
  await expect(page.locator('.wb-work .wor-tab-meta')).toContainText('AI · 建议退回')
  await expect(page.locator('.wb-work .wor-tab-meta')).toContainText('待人工反馈')
  await expect(page.locator('.wor-tab-meta').getByRole('button', { name: '通过', exact: true })).toHaveCount(0)
  await expect(page.locator('.wor-tab-meta').getByRole('button', { name: '不通过', exact: true })).toHaveCount(0)
  await expect(page.locator('.wor-tab-meta').getByRole('button', { name: '关键理由' })).toBeVisible()
  await expect(page.locator('.wb-work #wor-section-judgment')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '完整意见' })).toHaveCount(0)
  // 左栏按运维平台故障工单详情版式：步骤条 → 工单类型 →
  // 工单信息（工单号/站点/建单人/工单标题/工单内容/工单状态）→ 故障设备 → 处理过程；
  // 调度中心的条目编号（FA-3）不在左栏出现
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
  await expect(pane.locator('.wor-order-facts dt').filter({ hasText: /^工单标题$/ })).toHaveCount(1)
  // 与平台详情页一致：不再有平台未展示字段的「其他信息」栏
  await expect(pane).not.toContainText('其他信息')

  // 顶部图标下拉换条：选中第二条后浮层自动收起、工作面切换，全程不离开工作台
  await openQueue(page)
  await expect(rows).toHaveCount(3)
  await rows.nth(1).click()
  await expect(page.locator('.wb-queue-pop')).toHaveCount(0)
  await expect(code).toHaveAttribute('data-order-code', 'FA-2')
  await openQueue(page)
  await rows.filter({ hasText: 'FA-3' }).click()
  await expect(code).toHaveAttribute('data-order-code', 'FA-3')

  expect(state.decisions).toEqual([])
  expect(state.feedback).toEqual([])
  expect(state.orderQueries[0].get('limit')).toBe('200')
  expect(state.orderQueries[0].get('offset')).toBe('0')
  expect(await page.evaluate(() => document.querySelector('.workbench') === window.__frame)).toBe(true)
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('故障工单队列操作：通过二次确认、不通过必填原因、详情展开', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const code = page.locator('.wb-work [data-order-code]')
  await expect(page.locator('[data-queue-page]')).toBeVisible()
  const rows = page.locator('.wbq-option')

  // 待研判行没有通过/不通过，只保留详情
  const pendingRow = rows.filter({ hasText: 'FA-1' })
  await expect(pendingRow.getByRole('button', { name: '通过', exact: true })).toHaveCount(0)
  await expect(pendingRow.getByRole('button', { name: '不通过', exact: true })).toHaveCount(0)
  await expect(pendingRow.getByRole('button', { name: '详情', exact: true })).toBeVisible()

  // 通过：二次确认后提交；成功后留在队列并刷新，已通过工单移出默认视图
  await rows.filter({ hasText: 'FA-3' }).getByRole('button', { name: '通过', exact: true }).click()
  await expect(page.locator('[data-queue-page]')).toBeVisible()
  const passPanel = page.locator('.wbq-action-panel')
  await expect(passPanel).toContainText('确认通过该工单的 AI 研判')
  await expect(state.feedback).toEqual([])
  await passPanel.getByRole('button', { name: '确认通过' }).click()
  await expect.poll(() => state.feedback.length).toBe(1)
  expect(state.feedback[0]).toMatchObject({
    code: 'FA-3', review_id: 'review_FA-3', version: 1, verdict: 'pass'
  })
  await expect(page.locator('.wbq-action-message')).toContainText('已提交通过')
  await expect(rows).toHaveCount(2)
  await expect(rows.filter({ hasText: 'FA-3' })).toHaveCount(0)

  // 不通过：原因必填，填写后提交并增量研判；工单转为待增量研判仍留在默认视图
  await rows.filter({ hasText: 'FA-2' }).getByRole('button', { name: '不通过', exact: true }).click()
  const failPanel = page.locator('.wbq-action-panel')
  await expect(failPanel).toBeVisible()
  const submit = failPanel.getByRole('button', { name: '提交并增量研判' })
  await expect(submit).toBeDisabled()
  await failPanel.locator('textarea').fill('恢复复测记录缺失，请补充后再研判')
  await expect(submit).toBeEnabled()
  await submit.click()
  await expect.poll(() => state.feedback.length).toBe(2)
  expect(state.feedback[1]).toMatchObject({
    code: 'FA-2', review_id: 'review_FA-2', version: 1, verdict: 'fail',
    reason: '恢复复测记录缺失，请补充后再研判'
  })
  await expect(page.locator('.wbq-action-message')).toContainText('等待增量研判')
  await expect(rows.filter({ hasText: 'FA-2' })).toContainText('待增量研判')

  // 详情：从队列页进入该工单详情，队列收缩为顶部图标栏
  await rows.filter({ hasText: 'FA-2' }).getByRole('button', { name: '详情', exact: true }).click()
  await expect(page.locator('[data-queue-page]')).toHaveCount(0)
  await expect(page.locator('.wb-queue-page')).toHaveCount(0)
  await expect(page.locator('.wb-queue-pop')).toHaveCount(0)
  await expect(page.locator('.wb-queue-topbar')).toBeVisible()
  await expect(code).toHaveAttribute('data-order-code', 'FA-2')

  expect(state.decisions).toEqual([])
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('历史入口带工单号直达该工单详情，顶部下拉可换条', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review', subject: 'FA-2' })
  const code = page.locator('.wb-work [data-order-code]')
  // 普通侧栏入口停在队列页；带工单号的历史入口直接进该工单详情
  await expect(code).toHaveAttribute('data-order-code', 'FA-2')
  await expect(page.locator('[data-queue-page]')).toHaveCount(0)
  // 初始筛选定位到该工单，下拉里只有一条
  await openQueue(page)
  const rows = page.locator('.wbq-option')
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toContainText('FA-2')
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('左栏宽度：默认 500，分割线拖拽调宽并记住，越界夹取，双击恢复默认', async ({ page }) => {
  // 视口给足宽度，向右拖 150px 才不会被右边界挤住
  await page.setViewportSize({ width: 1440, height: 900 })
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  await enterDetail(page, 'FA-3')
  const pane = page.getByRole('complementary', { name: '原始工单' })
  const handle = page.locator('.wb-work .resize-handle')

  // 默认 500。队列已收进顶部栏、附属材料页签已下线：页面上唯一的调整柄就是左右栏分割线
  await expect(pane).toBeVisible()
  expect((await pane.boundingBox()).width).toBe(500)
  await expect(handle).toBeVisible()

  // 向右拖 150px：左栏变 650，宽度随即写进本地存储
  const box = await handle.boundingBox()
  const centerY = box.y + box.height / 2
  await page.mouse.move(box.x + box.width / 2, centerY)
  await page.mouse.down()
  await page.mouse.move(box.x + box.width / 2 + 150, centerY, { steps: 4 })
  await page.mouse.up()
  await expect.poll(async () => (await pane.boundingBox()).width).toBe(650)
  expect(await page.evaluate(() => localStorage.getItem('workbench.orderPaneWidth.v1'))).toBe('650')

  // 刷新后先回队列页，再进详情；宽度偏好跨会话生效
  await page.reload()
  await enterDetail(page, 'FA-3')
  expect((await pane.boundingBox()).width).toBe(650)

  // 向左拖穿下限：夹在 320，不会把右栏挤没
  const box2 = await handle.boundingBox()
  await page.mouse.move(box2.x + box2.width / 2, box2.y + box2.height / 2)
  await page.mouse.down()
  await page.mouse.move(box2.x + box2.width / 2 - 400, box2.y + box2.height / 2, { steps: 4 })
  await page.mouse.up()
  await expect.poll(async () => (await pane.boundingBox()).width).toBe(320)

  // 双击分割线恢复默认 500
  await handle.dblclick()
  await expect.poll(async () => (await pane.boundingBox()).width).toBe(500)
  expect(await page.evaluate(() => localStorage.getItem('workbench.orderPaneWidth.v1'))).toBe('500')
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('详情页只展示关键理由与反馈记录，不再提供通过/不通过', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  await enterDetail(page, 'FA-3')
  const meta = page.locator('.wor-tab-meta')
  await expect(page.locator('.wb-work [data-order-code]')).toHaveAttribute('data-order-code', 'FA-3')
  await expect(meta.getByRole('button', { name: '通过', exact: true })).toHaveCount(0)
  await expect(meta.getByRole('button', { name: '不通过', exact: true })).toHaveCount(0)
  await meta.getByRole('button', { name: '关键理由' }).click()
  await expect(meta.getByRole('region', { name: 'AI 研判关键理由' })).toContainText('首检跨度不合格')
  // 当前版本尚未产生人工反馈，反馈记录入口不出现
  await expect(meta.getByRole('button', { name: '反馈记录' })).toHaveCount(0)
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('队列反馈遇到旧版本返回 409 时提示并刷新', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  // 提交前版本被其他审核推进：按旧版本提交会被后端拒绝
  state.beforeFeedback = record => { record.version += 1; record.key_reason = '其他审核已产生新版' }
  await expect(page.locator('[data-queue-page]')).toBeVisible()
  const rows = page.locator('.wbq-option')
  await rows.filter({ hasText: 'FA-3' }).getByRole('button', { name: '通过', exact: true }).click()
  await page.locator('.wbq-action-panel').getByRole('button', { name: '确认通过' }).click()
  await expect(page.locator('.wbq-action-message')).toContainText('工单研判结果已更新')
  await expect.poll(() => state.feedback.length).toBe(1)
  expect(state.feedback[0]).toMatchObject({
    code: 'FA-3', review_id: 'review_FA-3', version: 1, verdict: 'pass'
  })
  // 队列刷新后该工单仍以新版本待反馈
  await expect(rows.filter({ hasText: 'FA-3' })).toHaveCount(1)
  await expect(rows.filter({ hasText: 'FA-3' })).toContainText('待人工反馈')
  await expect(page.locator('[data-queue-page]')).toBeVisible()
  expect(state.decisions).toEqual([])
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('故障工单首页：待核污染物共用时间轴，默认不展开节点证据', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  await enterDetail(page, 'FA-3')
  const work = page.locator('.wb-work')
  const timeline = work.getByRole('region', { name: '事件脉络', exact: true })
  const plot = timeline.locator('[aria-label="本站小时趋势"]')

  await expect(work.locator('[data-order-code]')).toHaveAttribute('data-order-code', 'FA-3')
  // 左侧详单不展示调度中心的条目编号；队列按平台列表口径显示工单号（顶部下拉，先展开再读）
  await expect(work.locator('[data-order-code]')).not.toContainText('FA-3')
  await openQueue(page)
  await expect(page.locator('.wbq-option').first()).toContainText('FA-3')
  await page.getByRole('button', { name: '工作项队列', exact: true }).click()
  // 标题在左栏「工单信息」里；AI 建议与状态在页签行右端、不单独占行；研判摘要条不再显示
  await expect(work.locator('.wor-order-fact').filter({ hasText: '工单标题' })).toContainText('兴化站自动质控跨度不合格')
  await expect(work.locator('#wor-section-judgment')).toHaveCount(0)
  const centerOf = locator => locator.evaluate(element => {
    const box = element.getBoundingClientRect()
    return Math.round(box.top + box.height / 2)
  })
  expect(Math.abs(await centerOf(work.locator('.fault-review-suggestion')) - await centerOf(work.locator('.wor-tab-meta .status-badge')))).toBeLessThan(4)
  await expect(timeline).toBeVisible()
  await expect(plot).toBeVisible()
  // NO/NO2 同属 NOx 测量链：合并成一行（NO2 作为伴随曲线），加气象两行默认显示
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['NO', '风速与风向', '温湿压'])
  // 行首结论列出该指标的全部处置（NO2 的带指标前缀），待核的（剔除、补证）排在前，不只写"保留"
  await expect(plot.locator('.fault-track').first().locator('.fault-track-outcome'))
    .toHaveText([/^\d\d:\d\d~\d\d:\d\d 部分剔除$/, /^NO2 .*需要补证$/, /^\d\d:\d\d~\d\d:\d\d 保留$/])
  await expect(plot.locator('.fault-track-outcome.is-flagged')).toHaveCount(2)
  await expect(plot.locator('.fault-track-source')).toHaveText(['AI 建议'])
  await expect(plot.locator('.fault-shared-axis')).toHaveCount(1)
  await expect(plot.getByRole('button', { name: /AI 建议 NO 部分剔除/ })).toBeVisible()
  await expect(plot.getByRole('button', { name: /AI 建议 NO2 需要补证/ })).toBeVisible()
  await expect(work.locator('[aria-label="节点证据"]')).toHaveCount(0)
  await expect(timeline.getByRole('dialog')).toHaveCount(0)
  await expect(timeline.getByRole('tooltip')).toHaveCount(0)
  // 图表标题（本站小时趋势/取证时间）与运维填报入口已下线，只剩对照开关与气象
  await expect(timeline.locator('.fault-title')).toHaveCount(0)
  await expect(timeline.getByRole('button', { name: '运维填报', exact: true })).toHaveCount(0)
  // 单行（NO 族合并后）时同域对照默认显示
  await expect(timeline.getByRole('button', { name: '同域对照', exact: true })).toHaveAttribute('aria-pressed', 'true')
  // 气象是组合开关按钮，没有下拉框
  await expect(timeline.getByRole('combobox', { name: '气象', exact: true })).toHaveCount(0)
  await expect(timeline.getByRole('button', { name: '风速与风向', exact: true })).toHaveAttribute('aria-pressed', 'true')
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('AI 梳理挂到事件节点：浮窗 AI 解读、工作台无 AI 梳理页签与研判摘要条', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  await enterDetail(page, 'FA-3')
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

  // 建单节点同理：key 里的时间不必与节点时刻分毫不差，容差内即挂到创建工单
  const created = timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /创建工单/ }))
  await created.hover()
  await expect(tooltip).toContainText('省中心建单')
  await expect(tooltip).not.toContainText('检查采样管路并处理')

  // 故障开始/运维填报开始/数据恢复是工单记录里没有的节点：按 LLM 给定的时刻合成，
  // 与下方曲线同一时间轴（固定弹窗标题即 key 时刻）；窗口内的合成节点直接显示在事件带上
  for (const [name, text] of [
    ['12-04 08:20 故障开始', '曲线阶跃'],
    ['12-04 09:40 运维填报开始', '进场检查采样管路'],
    ['12-04 11:30 数据恢复', '小时值回归常态'],
  ]) {
    const chainNode = timeline.getByRole('button', { name, exact: true })
    await chainNode.hover()
    await expect(tooltip).toContainText('AI 解读')
    await expect(tooltip).toContainText(text)
    await page.mouse.move(4, 4)
    await page.waitForTimeout(320)
  }
  const faultNode = timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /故障开始/ }))
  await faultNode.click()
  const faultDialog = timeline.getByRole('dialog', { name: '时序证据', exact: true })
  await expect(faultDialog).toContainText('12-04 08:20')
  await expect(faultDialog).toContainText('08:20 起 NO 小时值失真')
  await page.keyboard.press('Escape')
  await expect(faultDialog).toBeHidden()

  // 取证窗口之外的运维单位复核画不到时间轴上：作为小标签列在事件带标题行里（显示名统一为
  // 「运维审核」，与事件带的 displayTitle 一致），悬停同样带 AI 解读，固定后图上不画光标（窗口外没有对应的小时读数）
  const tail = timeline.getByRole('button', { name: '12-06 09:00 运维审核', exact: true })
  await expect(tail).toBeVisible()
  await tail.hover()
  await expect(tooltip).toContainText('AI 解读')
  await expect(tooltip).toContainText('复核通过：数据回稳')
  // 窗口外那条复核只在 tail 标签里，不在事件带上（窗口内的 恢复复测 是复核类节点，正常显示）
  await expect(timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /12-06 09:00/ }))).toHaveCount(0)
  await tail.click()
  const tailDialog = timeline.getByRole('dialog', { name: '时序证据', exact: true })
  await expect(tailDialog).toContainText('12-06 09:00')
  await expect(tailDialog).toContainText('复核通过：数据回稳，同意按申报剔除。')
  await expect(timeline.locator('.fault-cursor')).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(tailDialog).toBeHidden()

  // 门禁人员姓名与安防告警抓拍照片作为关键证据节点显示在事件带上：门禁节点给出进站人员
  // 姓名/门禁点/事件类型，安防告警节点固定后直接显示抓拍照片并支持放大预览
  const doorNode = timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /12-04 10:20 王五 入/ }))
  await doorNode.click()
  const doorDialog = timeline.getByRole('dialog', { name: '时序证据', exact: true })
  await expect(doorDialog).toContainText('王五 入')
  await expect(doorDialog).toContainText('站房门')
  await expect(doorDialog).toContainText('合法卡比对通过')
  await page.keyboard.press('Escape')
  await expect(doorDialog).toBeHidden()
  const videoNode = timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /12-04 09:15 人脸抓拍告警 · 站房门人脸抓拍摄像机/ }))
  await videoNode.click()
  const videoDialog = timeline.getByRole('dialog', { name: '时序证据', exact: true })
  const videoImage = videoDialog.locator('.fault-video-evidence img')
  await expect(videoImage).toBeVisible()
  await videoImage.click()
  const imagePreview = timeline.locator('.fault-image-preview')
  await expect(imagePreview.locator('img')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(imagePreview).toBeHidden()
  await page.keyboard.press('Escape')
  await expect(videoDialog).toBeHidden()

  // 点按固定看全文，Esc 关闭
  await event.click()
  const evidence = timeline.getByRole('dialog', { name: '时序证据', exact: true })
  await expect(evidence).toContainText('AI 解读')
  await expect(evidence).toContainText('10:06 完成现场维修')
  await page.keyboard.press('Escape')
  await expect(evidence).toBeHidden()

  // AI 研判结论摘要条与「完整意见」入口都不在工作台：结论统一在时间线的节点解读里，
  // 关键理由随 AI 建议展开查看。
  await expect(work.locator('#wor-section-judgment')).toHaveCount(0)
  await expect(work.getByRole('button', { name: '完整意见' })).toHaveCount(0)
  await expect(work.getByRole('dialog', { name: 'AI 解读', exact: true })).toHaveCount(0)
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('时间滑条：默认聚焦故障开始→数据恢复，事件带随缩放变化', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  await enterDetail(page, 'FA-3')
  const timeline = page.locator('.wb-work').getByRole('region', { name: '事件脉络', exact: true })
  const plot = timeline.locator('.fault-plot')

  // 取证窗口 06:00~20:00；故障开始 08:20、数据恢复 11:30，边距 1h → 默认视野 07:20~12:30
  await expect(plot).toHaveAttribute('data-view-start', String(Date.parse('2026-12-04T07:20:00+08:00')))
  await expect(plot).toHaveAttribute('data-view-end', String(Date.parse('2026-12-04T12:30:00+08:00')))
  // 默认视野内：故障开始与数据恢复都在事件带上，各自带分类 SVG 图标（不点开也能认出节点类型）
  const faultStart = timeline.getByRole('button', { name: '12-04 08:20 故障开始', exact: true })
  await expect(faultStart).toBeVisible()
  await expect(faultStart.locator('svg.fault-event-icon')).toBeVisible()
  await expect(timeline.getByRole('button', { name: '12-04 11:30 数据恢复', exact: true }).locator('svg.fault-event-icon')).toBeVisible()
  // 事件带标题行有图例；复核统一显示为「运维审核」
  await expect(timeline.locator('.fault-node-legend')).toContainText('故障开始')
  await expect(timeline.locator('.fault-node-legend')).toContainText('数据恢复')
  await expect(timeline.locator('.fault-node-legend')).toContainText('运维审核')
  await expect(timeline.locator('.fault-node-legend')).toContainText('运维填报开始')
  await expect(timeline.locator('.fault-node-legend')).toContainText('门禁记录')
  await expect(timeline.locator('.fault-node-legend')).toContainText('安防告警')

  // 节点图例默认全部选中；取消选中「故障开始」后该类型节点（标记与浮窗）从时间轴隐藏，图例项保留可再选
  const faultLegendItem = timeline.locator('.fault-node-legend-item').filter({ hasText: '故障开始' })
  await expect(faultLegendItem).toHaveAttribute('aria-pressed', 'true')
  await expect(timeline.locator('.fault-event[data-kind="fault"]')).toHaveCount(1)
  await faultLegendItem.click()
  await expect(faultLegendItem).toHaveAttribute('aria-pressed', 'false')
  await expect(timeline.locator('.fault-event[data-kind="fault"]')).toHaveCount(0)
  await expect(timeline.locator('.fault-callout[data-kind="fault"]')).toHaveCount(0)
  await faultLegendItem.click()
  await expect(faultLegendItem).toHaveAttribute('aria-pressed', 'true')
  await expect(timeline.locator('.fault-event[data-kind="fault"]')).toHaveCount(1)

  // 图上滚轮放大：视野收窄，右侧的数据恢复被挤出事件带，故障开始仍在。
  // 关键节点浮窗展开后事件带更高，先把图滚进默认 720px 视口，保证滚轮落点可见
  await plot.scrollIntoViewIfNeeded()
  const box = await plot.boundingBox()
  await page.mouse.move(box.x + 60, box.y + box.height * 0.4)
  for (let index = 0; index < 8; index += 1) {
    await page.mouse.wheel(0, -300)
    await page.waitForTimeout(150)
  }
  await expect.poll(async () => Number(await plot.getAttribute('data-view-end')))
    .toBeLessThan(Date.parse('2026-12-04T12:30:00+08:00'))
  await expect(timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /数据恢复/ }))).toHaveCount(0)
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
  await enterDetail(page, 'FA-3')
  const plot = page.locator('.wb-work .fault-plot')
  const start = Date.parse('2026-12-04T07:20:00+08:00')
  const end = Date.parse('2026-12-04T12:30:00+08:00')
  await expect(plot).toHaveAttribute('data-view-start', String(start))
  await expect(plot).toHaveAttribute('data-view-end', String(end))

  // 滑条轨道与图同左右边距（右边距随右轴增减而变，从 plot 的属性取真实值）；
  // 右端手柄中心 ≈ 轨道起点 + 视野终点在全程中的比例。canvas 绘制的手柄热区只有几像素宽、还比选中区
  // 右沿略偏右：从估算位置起只向右逐像素扫描（右侧落空是无操作；往左落进选中区会触发整窗平移，
  // 只有「右界变了、左界没变」才算拖到手柄，误触平移直接暴露）
  // 浮窗全文展开后图更高，底部滑条可能落到视口外：先把图底滚进视口，鼠标事件才落得到滑条上
  await plot.evaluate(el => el.scrollIntoView({ block: 'end' }))
  await page.waitForTimeout(300)
  const ratio = (end - Date.parse('2026-12-04T06:00:00+08:00')) / (14 * 3600000)
  const left = Number(await plot.getAttribute('data-plot-left'))
  const right = Number(await plot.getAttribute('data-plot-right'))
  const box = await plot.boundingBox()
  const trackLeft = box.x + left
  const trackWidth = box.width - left - right
  const handleX = trackLeft + trackWidth * ratio
  const handleY = box.y + box.height - 2 - 12
  let dragged = false
  let panned = false
  for (let offset = 0; offset <= 12 && !dragged && !panned; offset += 1) {
    const before = [Number(await plot.getAttribute('data-view-start')), Number(await plot.getAttribute('data-view-end'))]
    await page.mouse.move(handleX + offset, handleY)
    await page.mouse.down()
    await page.mouse.move(handleX + offset - 40, handleY, { steps: 6 })
    await page.mouse.up()
    await page.waitForTimeout(150)
    const after = [Number(await plot.getAttribute('data-view-start')), Number(await plot.getAttribute('data-view-end'))]
    if (after[0] === before[0] && after[1] < before[1]) dragged = true
    else if (after[0] !== before[0]) panned = true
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
  await enterDetail(page, 'FA-3')
  const timeline = page.locator('.wb-work').getByRole('region', { name: '事件脉络', exact: true })
  const event = timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /现场维修/ }))
  const tooltip = timeline.getByRole('tooltip')
  const evidence = timeline.getByRole('dialog', { name: '时序证据', exact: true })

  await event.hover()
  await expect(tooltip).toContainText('现场维修')
  await expect(tooltip.getByText('缺测', { exact: true })).toBeVisible()
  await expect(tooltip.getByText('0 μg/m³', { exact: true })).toBeVisible()
  // 浮层上缘不得越过事件节点带，避免遮挡相邻节点的悬停与点击。
  const eventBandBottom = await timeline.locator('.fault-events').evaluate(element => element.getBoundingClientRect().bottom)
  expect((await tooltip.boundingBox()).y).toBeGreaterThanOrEqual(eventBandBottom)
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
  // 固定弹窗跟随点开的容器开在旁边（不再强制排到事件带下方）；悬停预览仍保持在带下方
  expect((await evidence.boundingBox()).y).toBeLessThan(eventBandBottom)
  await expect(tooltip).toBeHidden()
  await page.keyboard.press('Escape')
  await expect(evidence).toBeHidden()
  await expect(event).toBeFocused()
  await expect(tooltip).toBeHidden()
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('时间线详情：5 分钟曲线与质控在当前页弹窗展示', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const timeline = page.locator('.wb-work').getByRole('region', { name: '事件脉络', exact: true })
  const point = timeline.getByRole('dialog', { name: '时序证据', exact: true })
  const sourceRequests = []
  page.on('request', request => {
    if (/\/sources\/(station_5minute|qc)$/.test(new URL(request.url()).pathname)) sourceRequests.push(request.url())
  })
  await enterDetail(page, 'FA-3')

  const qcEvent = timeline.locator('button.fault-event').and(timeline.getByRole('button', { name: /跨度检查/ }))
  await expect(qcEvent).toBeVisible()
  await timeline.getByRole('button', { name: '12-04 08:20 故障开始', exact: true }).click()
  const minuteButton = point.getByRole('button', { name: '查看 5 分钟原始曲线', exact: true })
  await expect(minuteButton).toBeVisible()
  const initialSourceRequestCount = sourceRequests.length
  await minuteButton.click()
  const minuteDialog = page.getByRole('dialog', { name: '5 分钟原始曲线', exact: true })
  await expect(minuteDialog).toBeVisible()
  await expect(minuteDialog).toContainText('NO · 12-04 06:20 ~ 10:20')
  await expect(minuteDialog.locator('canvas')).toBeVisible()
  await expect(minuteDialog).toContainText('PS 跨度检查')
  // 打开详情不切页，也不离开事件脉络。
  await expect(timeline).toBeVisible()
  await expect(page.locator('.tl-sources')).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(minuteDialog).toHaveCount(0)
  await expect(point).toBeVisible()
  await expect(minuteButton).toBeFocused()

  await page.keyboard.press('Escape')
  await expect(point).toHaveCount(0)
  await qcEvent.click()
  const qcButton = point.getByRole('button', { name: '查看质控详情', exact: true })
  await qcButton.click()
  const qcDialog = page.getByRole('dialog', { name: '质控详情', exact: true })
  await expect(qcDialog).toBeVisible()
  await expect(qcDialog).toContainText('兴化站 · NO 跨度检查')
  await expect(qcDialog).toContainText('标气检查')
  await expect(qcDialog).toContainText('质控监测曲线')
  await expect(qcDialog.locator('canvas')).toBeVisible()
  await expect(qcDialog).toContainText('跨度检查完成，结果不合格')
  await expect(timeline).toBeVisible()
  await expect(page.locator('.tl-sources')).toHaveCount(0)
  await qcDialog.getByRole('button', { name: '关闭详情', exact: true }).click()
  await expect(qcDialog).toHaveCount(0)
  await expect(qcButton).toBeFocused()

  // 两类弹窗都复用已加载的证据，点击详情后不重新请求来源数据。
  expect(sourceRequests).toHaveLength(initialSourceRequestCount)
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('故障工单首页：对照开关与气象组合随工单复位', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  await enterDetail(page, 'FA-3')
  const work = page.locator('.wb-work')
  const code = work.locator('[data-order-code]')
  const timeline = work.getByRole('region', { name: '事件脉络', exact: true })
  const plot = timeline.locator('[aria-label="本站小时趋势"]')
  const band = timeline.getByRole('button', { name: '同域对照', exact: true })
  const windToggle = timeline.getByRole('button', { name: '风速与风向', exact: true })
  const climateToggle = timeline.getByRole('button', { name: '温湿压', exact: true })
  const rows = page.locator('.wbq-option')

  await expect(code).toHaveAttribute('data-order-code', 'FA-3')
  // 气象按组合开关（与同站互证/同域对照同款按钮），默认都显示；没有下拉框
  await expect(timeline.getByRole('combobox', { name: '气象', exact: true })).toHaveCount(0)
  await expect(windToggle).toHaveAttribute('aria-pressed', 'true')
  await expect(climateToggle).toHaveAttribute('aria-pressed', 'true')
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['NO', '风速与风向', '温湿压'])
  // 温湿压组合行：三条曲线都在图例里点名列出（温度不靠标题后的单位去猜），风速与风向行的风向是箭头伴随序列
  await expect(plot.locator('.fault-track').nth(2).locator('.fault-track-companion')).toHaveText(['温度（°C）', '湿度（%）', '大气压（hPa）'])
  await expect(plot.locator('.fault-track').nth(1).locator('.fault-track-companion')).toHaveText(['风向（°）'])
  await expect(plot.locator('.fault-track').nth(1)).not.toContainText('同站互证')
  // 关掉温湿压：行减少，开关状态同步
  await climateToggle.click()
  await expect(climateToggle).toHaveAttribute('aria-pressed', 'false')
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['NO', '风速与风向'])
  // NO 族合并成单行后同域对照默认显示：点一下收起
  await expect(band).toHaveAttribute('aria-pressed', 'true')
  await band.click()
  await expect(band).toHaveAttribute('aria-pressed', 'false')

  // FA-2 无气象数据：没有气象开关，只剩 SO2 一行
  await openQueue(page)
  await rows.filter({ hasText: '靖江站' }).click()
  await expect(code).toHaveAttribute('data-order-code', 'FA-2')
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['SO2'])
  await expect(timeline.getByRole('button', { name: '风速与风向', exact: true })).toHaveCount(0)

  // 切回 FA-3：开关与气象组合复位（组件按工单重建，气象默认显示、对照回到默认单行显示）
  await openQueue(page)
  await rows.filter({ hasText: '兴化站' }).click()
  await expect(code).toHaveAttribute('data-order-code', 'FA-3')
  await expect(band).toHaveAttribute('aria-pressed', 'true')
  await expect(climateToggle).toHaveAttribute('aria-pressed', 'true')
  await expect(plot.locator('.fault-track-heading strong')).toHaveText(['NO', '风速与风向', '温湿压'])
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('单污染物异常：同站互证曲线与同域对照默认并在同一张图里，多污染物才分行', async ({ page }) => {
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  await enterDetail(page, 'FA-3')
  const work = page.locator('.wb-work')
  const timeline = work.getByRole('region', { name: '事件脉络', exact: true })
  const plot = timeline.locator('[aria-label="本站小时趋势"]')
  const peers = timeline.getByRole('button', { name: '同站互证', exact: true })
  const band = timeline.getByRole('button', { name: '同域对照', exact: true })
  const tooltip = timeline.getByRole('tooltip')
  const evidence = timeline.getByRole('dialog', { name: '时序证据', exact: true })

  // FA-3 有 NO、NO2 两个指标待核：同属 NOx 测量链合并成一行，加气象两行默认显示；
  // 单行时同域对照默认显示
  await expect(plot.locator('.fault-track')).toHaveCount(3)
  await expect(band).toHaveAttribute('aria-pressed', 'true')
  await expect(plot.locator('.fault-track').nth(1)).toContainText('风向')
  await expect(plot.locator('.fault-track').nth(2)).toContainText('大气压')
  // NO2 作为 NO 行的伴随曲线（同族，不标「同站互证」）
  await expect(plot.locator('.fault-track').first().locator('.fault-track-companion')).toHaveText(['NO2'])
  await expect(plot.locator('.fault-track').first()).not.toContainText('同站互证')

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

  // 悬停按图例顺序给前两项速览（主指标、互证曲线）；固定后只看事件内容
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
  // 固定后只看节点的事件内容，不再列浓度/风速/温湿压读数
  await expect(evidence).toContainText('运维填报')
  await expect(evidence).not.toContainText('同区县中位')
  await expect(evidence.locator('.fault-readings')).toHaveCount(0)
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

test('智能事件研判：队列内派单 / 归档，没有人工事件反馈，行状态随处置刷新', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-smart-event-review' })
  const rows = page.locator('.wbq-option')
  const rowOf = title => rows.filter({ hasText: title })
  const actionPanel = page.locator('.wbq-action-panel')

  // 队列优先：进入先落在全宽队列页，没有决策栏与详情
  await expect(page.locator('[data-queue-page]')).toBeVisible()
  await expect(page.locator('.wb-header')).toHaveCount(0)
  await expect(page.locator('.wb-decision')).toHaveCount(0)
  await expect(page.locator('.wb-work')).toHaveCount(0)
  // 队列表格与故障工单同版式：事件列直接是 AI 的一句研判结论，另补事件类型、数据影响与建议等级
  await expect(page.locator('.wbq-head span')).toHaveText(
    ['站点', '事件', '事件类型', '数据影响', '建议等级', '事件状态', '更新时间', '操作'])
  // 阶段是用户口径的三个选项：待我处理 = 需要派单/归档的事件
  await expect(page.locator('.wbq-filter', { hasText: '阶段' }).locator('select').locator('option')).toHaveText(
    ['未结束', '待我处理', '待研判', '已完成', '全部阶段'])
  await expect(rows).toHaveCount(2)

  // 待复核：派单 / 归档 / 详情都在行内，没有事件反馈入口；已派单的泰兴站（待反馈）不再有派单
  const evt2 = rowOf('靖江站')
  await expect(evt2).toContainText('待复核')
  // 事件列是研判结论而不是事件标题；数据影响单列，审核建议由等级决定不再占列
  await expect(evt2).toContainText('SO2 与 NO 同步归零且站房温度异常，判定为仪器故障，无数据影响。')
  await expect(evt2).toContainText('无数据影响')
  for (const name of ['派单', '归档', '详情']) {
    await expect(evt2.getByRole('button', { name, exact: true })).toBeVisible()
  }
  await expect(evt2.getByRole('button', { name: '事件反馈', exact: true })).toHaveCount(0)
  const evt1 = rowOf('泰兴站')
  await expect(evt1).toContainText('待反馈')
  await expect(evt1.getByRole('button', { name: '派单', exact: true })).toHaveCount(0)
  await expect(evt1.getByRole('button', { name: '事件反馈', exact: true })).toHaveCount(0)
  await expect(evt1.getByRole('button', { name: '归档', exact: true })).toBeVisible()

  // 派单：系统按事件预填报警类型、紧急程度、标题与内容，提交后事件进入待反馈
  await evt2.getByRole('button', { name: '派单', exact: true }).click()
  await expect(actionPanel).toContainText('派单')
  const fields = actionPanel.locator('.wbq-action-field')
  await expect(fields.nth(0).locator('select')).toHaveValue('InstrumentFault')
  await expect(fields.nth(1).locator('select')).toHaveValue('Middle')
  await expect(fields.nth(2).locator('input')).toHaveValue('靖江站智能事件处置工单')
  await expect(fields.nth(3).locator('textarea')).toHaveValue('SO2 与 NO 同步归零且站房温度异常，判定为仪器故障，无数据影响。')
  await actionPanel.getByRole('button', { name: '提交派单' }).click()
  await expect(page.locator('.wbq-action-message.is-ok')).toContainText('派单已提交')
  expect(state.dispatch).toEqual([{
    code: 'EVT-2', order_type: 'InstrumentFault', urgency_type: 'Middle', issued_types: ['App'],
    assignee: '运维处置人员', title: '靖江站智能事件处置工单',
    description: 'SO2 与 NO 同步归零且站房温度异常，判定为仪器故障，无数据影响。'
  }])
  await expect(rowOf('靖江站')).toContainText('待反馈')
  await expect(rowOf('靖江站').getByRole('button', { name: '派单', exact: true })).toHaveCount(0)
  await expect(rowOf('靖江站').getByRole('button', { name: '事件反馈', exact: true })).toHaveCount(0)
  await expect(rowOf('靖江站').getByRole('button', { name: '归档', exact: true })).toBeVisible()

  // 归档：二次确认框带上 AI 复核建议供归档前过目，归档原因必选（已派单行是「工单归档原因」），
  // 研判评价与审核意见可空，绑定队列行上展示的审核版本
  await evt1.getByRole('button', { name: '归档', exact: true }).click()
  await expect(actionPanel).toContainText('确认归档并结束本次处置')
  await expect(actionPanel.locator('.wbq-action-confirm')).toContainText('AI 复核建议：')
  await expect(actionPanel.getByRole('button', { name: '确认归档' })).toBeDisabled()
  await actionPanel.locator('.wbq-action-field').first().locator('select').selectOption('工单已处理')
  await actionPanel.locator('textarea').fill('核验通过：现场核查结论与研判一致。')
  await actionPanel.getByRole('button', { name: '确认归档' }).click()
  await expect(page.locator('.wbq-action-message.is-ok')).toContainText('已归档')
  await expect(rowOf('泰兴站')).toHaveCount(0)
  expect(state.decisions).toEqual([{
    action: 'confirm', version: 1,
    comment: '工单归档原因：工单已处理\n研判评价：未评价\n核验通过：现场核查结论与研判一致。',
    data_impact: [], intervals_confirmed: true
  }])

  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('智能事件队列：摘要和回退标题、数据影响筛选及空意见归档', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-smart-event-review' })
  const first = state.records.find(record => record.subject_id === 'EVT-1')
  first.summary = ''
  first.ai_data_impact = '有数据影响'
  await page.locator('.wbq-filter', { hasText: '阶段' }).locator('select').selectOption('review')
  const rows = page.locator('.wbq-option')
  const evt1 = rows.filter({ hasText: '泰兴站' })
  const evt2 = rows.filter({ hasText: '靖江站' })
  await expect(evt1.locator('[data-column="title"]')).toHaveText(first.title)
  const summary = state.records.find(record => record.subject_id === 'EVT-2').summary
  await expect(evt2.locator('[data-column="title"]')).toHaveAttribute('title', summary)
  await page.getByRole('button', { name: /展开筛选/ }).click()
  const impact = page.locator('.wbq-filter', { hasText: '数据影响' }).locator('select')
  await impact.selectOption('有数据影响')
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toContainText('泰兴站')
  expect(state.smartQueries.at(-1).get('data_impact')).toBe('有数据影响')
  await rows.first().getByRole('button', { name: '归档', exact: true }).click()
  const panel = page.locator('.wbq-action-panel')
  await expect(panel.locator('.wbq-action-confirm')).toContainText(first.comment)
  await expect(panel.locator('textarea')).toHaveValue('')
  // 归档原因必选：空意见也要先选原因才能提交（提交的评论由原因与评价组装，审核意见为空不计入）
  await expect(panel.getByRole('button', { name: '确认归档' })).toBeDisabled()
  await panel.locator('.wbq-action-field').first().locator('select').selectOption('工单已处理')
  await panel.getByRole('button', { name: '确认归档' }).click()
  await expect.poll(() => state.decisions.length).toBe(1)
  expect(state.decisions[0]).toMatchObject({ action: 'confirm', version: 1,
    comment: '工单归档原因：工单已处理\n研判评价：未评价' })
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('视觉验收：队列页优先，详情页顶部图标下拉不遮挡下半区', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  // 进入先停在全宽队列页，不渲染详情，也没有顶部队列开关
  await expect(page.locator('[data-queue-page]')).toBeVisible()
  await expect(page.locator('.wb-work')).toHaveCount(0)
  await expect(page.getByRole('button', { name: '工作项队列', exact: true })).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('fault-queue-page-1440.png'), fullPage: true })

  await enterDetail(page, 'FA-3')
  await expect(page.locator('.wb-work [data-order-code]')).toHaveAttribute('data-order-code', 'FA-3')
  // 研判摘要条已移除，标题在左栏「工单信息」里；左栏原始工单与时间线同屏
  await expect(page.getByRole('region', { name: 'AI 研判摘要' })).toHaveCount(0)
  const pane = page.getByRole('complementary', { name: '原始工单' })
  await expect(pane).toContainText('兴化站自动质控跨度不合格')
  await expect(pane).toBeVisible()
  const toggle = page.getByRole('button', { name: '工作项队列', exact: true })
  await expect(toggle).toBeVisible()
  expect((await toggle.textContent()).trim()).toBe('')
  await expect(page.locator('.fault-timeline')).toBeVisible()
  await expect(page.locator('.wb-decision')).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('fault-workbench-1440.png'), fullPage: true })

  // 顶部下拉只盖上半区，下方仍留出详情；打开浮层不推挤左栏
  const before = await pane.boundingBox()
  await openQueue(page)
  expect((await pane.boundingBox()).x).toBe(before.x)
  const main = await page.locator('.wb-main').boundingBox()
  const drop = await page.locator('.wb-queue-pop').boundingBox()
  expect(drop.height).toBeLessThan(main.height * 0.6)
  await page.screenshot({ path: testInfo.outputPath('fault-queue-overlay-1440.png'), fullPage: true })
  await page.locator('.wbq-option').nth(1).click()
  await expect(page.locator('.wb-queue-pop')).toHaveCount(0)
  await expect(page.locator('.wb-work [data-order-code]')).toHaveAttribute('data-order-code', 'FA-2')
})

test('平台表格：列宽按基准成比例分摊，列间有分隔线且通到行边', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 })
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const wide = await platformTable(page)
  const columns = renderedColumns(createWorkOrderReviewQueue(async () => ({})))

  // 宽屏：多出来的宽度由各列一起分，不由标题列独占。浏览器先给每个单元格留出内边距与列线
  // （末列没有列线），余下的宽度才按基准占比分
  const chrome = index => PLATFORM_CELL_CHROME - (index === columns.length - 1 ? 1 : 0)
  const bases = columns.map(column => Number.parseFloat(platformCellStyle(column).flex))
  const total = bases.reduce((sum, base) => sum + base, 0)
  const inner = wide.widths.reduce((sum, width) => sum + width, 0)
  const shared = inner - columns.reduce((sum, _, index) => sum + chrome(index), 0)
  bases.forEach((base, index) => {
    expect(Math.abs(wide.widths[index] - (chrome(index) + shared * base / total)), `第 ${index} 列 ${columns[index].key}`).toBeLessThan(1)
    // 表头与单元格同宽，列线才对得齐
    expect(Math.abs(wide.headWidths[index] - wide.widths[index])).toBeLessThan(0.6)
  })

  // 列线：除最后一列外，表头与单元格的右侧都是实线；单元格与表头同高，列线通到行的上下边缘
  for (const lines of [wide.headLines, wide.lines]) {
    expect(lines.slice(0, -1).every(style => style === 'solid')).toBe(true)
    expect(lines.at(-1)).toBe('none')
  }
  expect(wide.rowHeight).toBe(wide.headHeight)
  expect(wide.heights.every(height => height === wide.headHeight - 1)).toBe(true)
  expect(errors).toEqual([])
  expect(unexpected).toEqual([])

  // 智能事件列更多。行宽低于列下限之和时固定列保持放得下内容的宽度、标题列收到下限，
  // 余下的靠整行横向滚动（操作列从四按钮减到三按钮后下限之和变小，1100 视口的行宽已经
  // 够分摊、固定列会参与 grow，这里用 900 保证真的不够）。
  const narrow = await page.context().newPage()
  await narrow.setViewportSize({ width: 900, height: 700 })
  const smartColumns = renderedColumns(createSmartEventReviewQueue(async () => ({})))
  const smartState = await open(narrow, { workbench: 'jiangsu-smart-event-review' })
  const tight = await platformTable(narrow)
  let fixed = 0
  smartColumns.forEach((column, index) => {
    if (!column.width) return
    expect(Math.abs(tight.widths[index] - Number.parseFloat(platformCellStyle(column).minWidth)),
      `窄行第 ${index} 列 ${column.key}`).toBeLessThan(1)
    fixed += tight.widths[index]
  })
  expect(Math.abs(tight.widths[1] - (tight.widths.reduce((sum, width) => sum + width, 0) - fixed))).toBeLessThan(1)

  // 行宽不够：整行横向滚动，操作列的按钮不被裁掉，滚到右侧后「详情」可点
  const scrolled = await narrow.evaluate(() => {
    const list = document.querySelector('.wbq-list')
    const row = document.querySelector('.wbq-option')
    const actions = row.querySelector('.wbq-cell[data-column="__actions"]')
    return {
      clientWidth: list.clientWidth,
      scrollWidth: list.scrollWidth,
      rowWidth: Math.round(row.getBoundingClientRect().width),
      actionsClipped: actions.scrollWidth > actions.clientWidth + 1
    }
  })
  expect(scrolled.scrollWidth).toBeGreaterThan(scrolled.clientWidth)
  expect(scrolled.rowWidth).toBe(platformRowMinWidth(smartColumns))
  expect(scrolled.actionsClipped).toBe(false)
  await narrow.evaluate(() => { document.querySelector('.wbq-list').scrollLeft = 10000 })
  await expect(narrow.locator('.wbq-option').first().getByRole('button', { name: '详情', exact: true })).toBeInViewport()
  await narrow.close()
  expect(smartState.errors).toEqual([])
  expect(smartState.unexpected).toEqual([])
})

// 行内操作的确认与表单是带遮罩的居中弹窗：不再插在页面顶部，Esc 或点遮罩收起并归还焦点，
// 填了内容时点遮罩不收起（免得误触丢字）；在详情页顶部队列下拉里操作时，弹窗不会被当成点到下拉外面。
test('行内操作弹窗：带遮罩居中，Esc 与遮罩收起并归还焦点，Tab 焦点圈在弹窗内', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  const overlay = page.locator('.wbq-action-overlay')
  const panel = page.locator('.wbq-action-panel')
  const rows = page.locator('.wbq-option')
  const listTop = (await page.locator('.wbq-list').boundingBox()).y
  const pass = rows.filter({ hasText: 'FA-3' }).getByRole('button', { name: '通过', exact: true })

  // 通过：带遮罩的居中弹窗，列表没有被挤动
  await pass.click()
  await expect(overlay).toBeVisible()
  const [overlayBox, panelBox] = await Promise.all([overlay.boundingBox(), panel.boundingBox()])
  const { width: viewportWidth, height: viewportHeight } = page.viewportSize()
  expect(overlayBox).toMatchObject({ x: 0, y: 0, width: viewportWidth, height: viewportHeight })
  expect(Math.abs(panelBox.x + panelBox.width / 2 - viewportWidth / 2)).toBeLessThan(1)
  expect(Math.abs(panelBox.y + panelBox.height / 2 - viewportHeight / 2)).toBeLessThan(1)
  expect((await page.locator('.wbq-list').boundingBox()).y).toBe(listTop)

  // 焦点落在确认按钮上；Tab 在弹窗内循环：确认通过 → 取消 → 确认通过
  const confirm = panel.getByRole('button', { name: '确认通过' })
  const cancel = panel.getByRole('button', { name: '取消', exact: true })
  await expect(confirm).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(cancel).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(confirm).toBeFocused()
  await page.keyboard.press('Shift+Tab')
  await expect(cancel).toBeFocused()
  // Esc 收起弹窗并把焦点还给触发按钮
  await page.keyboard.press('Escape')
  await expect(overlay).toHaveCount(0)
  await expect(pass).toBeFocused()

  // 不通过：填了原因后点遮罩不收起；清空后点遮罩收起。两种情况都没有提交
  await rows.filter({ hasText: 'FA-3' }).getByRole('button', { name: '不通过', exact: true }).click()
  await panel.locator('textarea').fill('恢复复测记录缺失')
  await overlay.click({ position: { x: 16, y: 16 } })
  await expect(overlay).toBeVisible()
  await panel.locator('textarea').fill('')
  await overlay.click({ position: { x: 16, y: 16 } })
  await expect(overlay).toHaveCount(0)
  expect(state.feedback).toEqual([])

  // 详情页顶部队列下拉里操作：点弹窗或遮罩不收下拉，Esc 也只收弹窗
  await enterDetail(page, 'FA-2')
  await openQueue(page)
  await page.locator('.wb-queue-pop .wbq-option').filter({ hasText: 'FA-3' }).getByRole('button', { name: '通过', exact: true }).click()
  await expect(overlay).toBeVisible()
  await panel.locator('.wbq-action-confirm').click()
  await expect(page.locator('.wb-queue-pop')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(overlay).toHaveCount(0)
  await expect(page.locator('.wb-queue-pop')).toBeVisible()
  expect(state.feedback).toEqual([])
  expect(errors).toEqual([])
  expect(unexpected).toEqual([])
})

// 筛选条件：时间默认最近一周（含今天共 7 天），核心条件一行、进阶条件点「展开筛选」才显示第二行
test('筛选条件：时间默认最近一周，核心条件一行、进阶条件点展开筛选才显示', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review', keepDefaultDates: true })
  const dayText = offset => {
    const date = new Date()
    date.setDate(date.getDate() + offset)
    const pad = value => String(value).padStart(2, '0')
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
  }
  // 默认日期范围：今天往前 6 天到今天，含今天共 7 天；夹具数据（2026-12-05）被默认筛掉
  const range = page.locator('.wbq-range input')
  await expect(range.first()).toHaveValue(dayText(-6))
  await expect(range.nth(1)).toHaveValue(dayText(0))
  await expect(page.locator('.wbq-state')).toContainText('队列里没有待处理的项')

  // 核心条件（搜索/站点/审核状态/时间/阶段）都在第一行，进阶条件不显示
  const coreY = await page.locator('.wbq-filter:not(.is-advanced)').evaluateAll(labels => [...new Set(labels.map(label => Math.round(label.getBoundingClientRect().y)))])
  expect(coreY.length).toBe(1)
  await expect(page.locator('.wbq-filter.is-advanced').first()).toBeHidden()
  await expect(page.locator('.wbq-filter', { hasText: '审核建议' })).toBeHidden()
  await expect(page.locator('.wbq-filter', { hasText: '数据处置' })).toBeHidden()

  // 展开筛选：进阶条件出现在第二行，核心行（含阶段与展开按钮）的位置不变
  await page.getByRole('button', { name: '展开筛选', exact: true }).click()
  const advanced = page.locator('.wbq-filter.is-advanced')
  await expect(advanced.first()).toBeVisible()
  const advancedY = await advanced.evaluateAll(labels => [...new Set(labels.map(label => Math.round(label.getBoundingClientRect().y)))])
  expect(advancedY.length).toBe(1)
  expect(advancedY[0]).toBeGreaterThan(coreY[0])
  const coreAfter = await page.locator('.wbq-filter:not(.is-advanced)').evaluateAll(labels => [...new Set(labels.map(label => Math.round(label.getBoundingClientRect().y)))])
  expect(coreAfter).toEqual(coreY)
  // 展开按钮底对齐，y 与标签不同但仍在第一行（在进阶组上方）
  const moreBox = await page.locator('.wbq-more').boundingBox()
  expect(moreBox.y).toBeLessThan(advancedY[0])

  // 进阶里选了条件后收起，组隐藏但按钮带上计数，筛选仍然生效（按钮的可访问名带计数，用类名定位）
  await page.locator('.wbq-filter', { hasText: '审核建议' }).locator('select').selectOption('approve')
  await page.locator('.wbq-more').click()
  await expect(advanced.first()).toBeHidden()
  await expect(page.locator('.wbq-more')).toContainText('1')

  // 清空日期两端，夹具里的工单重新进入队列；进阶条件仍在生效，只剩建议通过的 FA-2
  await range.first().fill('')
  await range.nth(1).fill('')
  await range.nth(1).press('Tab')
  const rows = page.locator('.wbq-option')
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toContainText('FA-2')

  // 无建议：还没出结论的行（待研判的 FA-1）可以单独筛出来
  await page.locator('.wbq-more').click()
  await page.locator('.wbq-filter', { hasText: '审核建议' }).locator('select').selectOption('none')
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toContainText('FA-1')
  expect(errors).toEqual([])
  expect(unexpected).toEqual([])
})

test('视觉验收：智能事件详情两栏——左栏事件档案、右栏事件脉络时序图', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  const { errors, unexpected } = await open(page, { workbench: 'jiangsu-smart-event-review' })
  await page.screenshot({ path: testInfo.outputPath('smart-event-queue-1440.png'), fullPage: true })

  await page.locator('.wbq-option').filter({ hasText: '靖江站' })
    .getByRole('button', { name: '详情', exact: true }).click()
  await expect(page.locator('[data-queue-page]')).toHaveCount(0)
  await expect(page.locator('.wb-queue-page')).toHaveCount(0)

  // 左栏：事件信息与待派发工单，告警原文在右侧
  const pane = page.getByRole('complementary', { name: '事件档案' })
  await expect(pane).toBeVisible()
  await expect(pane).toContainText('事件信息')
  await expect(pane).not.toContainText('告警内容')
  await expect(pane).toContainText('待派发工单')
  await expect(pane).toContainText('靖江站智能事件处置工单')
  await expect(pane.locator('.sep-operations')).toHaveCount(0)

  // 右栏：页签行只留「事件脉络」，右端是 AI 建议、状态与完整意见入口；没有决策栏
  await expect(page.getByRole('tab', { name: '事件脉络', exact: true })).toBeVisible()
  await expect(page.locator('.wb-work .sep-tabs')).not.toContainText('其他证据')
  await expect(page.locator('.sep-tab-meta')).toContainText('AI · 建议通过')
  await expect(page.locator('.sep-tab-meta')).toContainText('待复核')
  await expect(page.getByRole('button', { name: '完整意见' })).toBeVisible()
  await expect(page.locator('.wb-decision')).toHaveCount(0)

  // 左栏默认 440，右栏时序图：节点图例、事件带与目标污染物曲线同屏
  const paneBox = await pane.boundingBox()
  expect(paneBox.width).toBeGreaterThan(420)
  expect(paneBox.width).toBeLessThan(460)
  const timeline = page.getByRole('region', { name: '事件脉络', exact: true })
  await expect(timeline.locator('.sev-callout[data-kind="judgment"]')).toContainText('第 1 轮研判')
  await expect(timeline.locator('.sev-event')).not.toHaveCount(0)
  const plot = timeline.locator('[aria-label="本站小时趋势"]')
  await expect(plot.locator('.fault-track-heading strong').first()).toHaveText('PM2.5')
  await expect(plot.locator('.fault-track').first().locator('.fault-track-companion')).toContainText('靖江中专')
  await expect(timeline.getByRole('button', { name: '同区对比', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await expect(timeline.getByRole('button', { name: '风速与风向', exact: true })).toHaveAttribute('aria-pressed', 'true')
  await page.screenshot({ path: testInfo.outputPath('smart-event-detail-1440.png'), fullPage: true })

  // 09:00 的异常开始节点：固定后只有它自己，显示「异常开始」解读（审核记录的「事件脉络」区块）
  await timeline.locator('.sev-event[data-kind="onset"]').first().click()
  const evidence = timeline.getByRole('dialog', { name: '时序证据' })
  await expect(evidence).toBeVisible()
  await expect(evidence.locator('.sev-popup-event')).toHaveCount(1)
  await expect(evidence).toContainText('异常开始')
  await expect(evidence).toContainText('AI 解读')
  await expect(evidence).toContainText('09:00 起 PM2.5 小时值降到 1μg/m³，采样流量同步偏低。')
  await page.keyboard.press('Escape')
  await expect(evidence).toBeHidden()

  // 完整意见弹窗：研判结论全文与未挂到节点上的解读（事件结论、数据分析）
  await page.getByRole('button', { name: '完整意见' }).click()
  const dialog = page.getByRole('dialog', { name: '完整意见' })
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('SO2 与 NO 同步归零')
  await expect(dialog.getByRole('heading', { name: '事件结论' })).toBeVisible()
  await dialog.getByText(/展开其余说明/).click()
  await expect(dialog).toContainText('数据分析')
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('完整意见展示新旧字段并去除重复建议，左栏显示 AI 数据影响', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-smart-event-review' })
  const record = state.records.find(item => item.subject_id === 'EVT-2')
  Object.assign(record, {
    summary: '新研判摘要', comment: '独立人工复核建议', ai_data_impact: '有数据影响',
    actions: ['现场检查泵', '恢复后复测'],
    checks: [{ name: '流量核验', status: 'uncertain', basis: '采样流量低', missing_evidence: ['流量记录'] }],
    sections: [
      { title: '自由标题', fields: [
        { key: 'event_type', label: '事件类型', value: '仪器故障' },
        { key: 'data_impact', label: '数据影响', value: '有数据影响' },
        { key: 'level_basis', label: '等级依据', value: '等级事实' },
        { key: 'other_fact', label: '等级依据', value: '等级事实' },
        { label: '旧字段', value: '无键历史事实' },
        { key: 'manual_review_suggestion', label: '人工复核建议', value: '独立人工复核建议' },
        { key: 'disposal_suggestions', label: '处置建议', value: '- 现场检查泵\n- 恢复后复测' }
      ] },
      { title: '另一数据块', fields: [
        { key: 'station_series_analysis', label: '本站时序', value: '时序独立证据' },
        { key: 'regional_comparison_analysis', label: '区域背景', value: '区域独立证据' },
        { key: 'data_impact_assessment', label: '影响判断', value: '影响独立证据' },
        { key: 'logic_direction_check', label: '方向校验', value: '方向独立证据' },
        { key: 'history_comparison', label: '历史对照', value: '历史独立证据' },
        { key: 'same_cause', label: '同因', value: 'false' },
        { key: 'continuity_basis', label: '连续性依据', value: '连续性独立证据' }
      ] }
    ]
  })
  await page.locator('.wbq-option').filter({ hasText: '靖江站' }).getByRole('button', { name: '详情', exact: true }).click()
  await expect(page.locator('.wb-queue-page')).toHaveCount(0)
  const pane = page.getByRole('complementary', { name: '事件档案' })
  await expect(pane).toContainText('有数据影响')
  await expect(pane).not.toContainText('系统初判')
  await expect(pane).not.toContainText('初判冲突')
  await page.getByRole('button', { name: '完整意见' }).click()
  const dialog = page.getByRole('dialog', { name: '完整意见' })
  for (const value of ['新研判摘要', '独立人工复核建议', '时序独立证据', '区域独立证据', '影响独立证据',
    '方向独立证据', '历史独立证据', '不同因', '连续性独立证据', '现场检查泵', '恢复后复测',
    '流量核验', '不确定', '采样流量低', '流量记录']) {
    await expect(dialog).toContainText(value)
  }
  await dialog.getByText(/展开其余说明/).click()
  await expect(dialog).toContainText('无键历史事实')
  await expect(dialog.getByText('等级事实', { exact: true })).toHaveCount(2)
  await expect(dialog.getByText('独立人工复核建议', { exact: true })).toHaveCount(1)
  await expect(dialog.getByText('现场检查泵', { exact: true })).toHaveCount(1)
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('无审核记录的完整意见保留结构化研判分析', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-smart-event-review' })
  const record = state.records.find(item => item.subject_id === 'EVT-2')
  record.missing_review = true
  record.ai_structured_judgment = {
    diagnosis_note: '结构化结论', event_type: '仪器故障', data_impact: '有数据影响',
    manual_review_suggestion: '结构化复核建议', disposal_suggestions: ['检查采样泵'],
    data_analysis: { station_series_analysis: '结构化时序分析' }
  }
  await page.locator('.wbq-option').filter({ hasText: '靖江站' }).getByRole('button', { name: '详情', exact: true }).click()
  await expect(page.locator('.wb-queue-page')).toHaveCount(0)
  await page.getByRole('button', { name: '完整意见' }).click()
  const dialog = page.getByRole('dialog', { name: '完整意见' })
  for (const value of ['尚无审核记录', '结构化结论', '结构化复核建议', '检查采样泵', '结构化时序分析']) {
    await expect(dialog).toContainText(value)
  }
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('独立智能事件审核卡片：退回必填意见，确认归档可空', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { panel: 'smart-event', code: 'EVT-1' })
  await page.getByRole('button', { name: '审核与归档' }).click()
  const card = page.locator('.task-review-panel')
  await expect(card.getByRole('button', { name: '转入处置' })).toHaveCount(0)
  await expect(card.getByText('最终结论')).toHaveCount(0)
  await card.getByRole('button', { name: '退回修改' }).click()
  await expect(card.getByRole('alert')).toContainText('请填写审核意见')
  expect(state.decisions).toHaveLength(0)
  await card.getByRole('button', { name: '确认归档' }).click()
  await expect.poll(() => state.decisions.length).toBe(1)
  expect(state.decisions[0]).toMatchObject({ action: 'confirm', version: 1, comment: '' })
  expect(state.decisions[0]).not.toHaveProperty('decision')
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('独立智能事件审核卡片：空白意见拦截，填写意见后退回当前审核版本', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { panel: 'smart-event', code: 'EVT-2' })
  await page.getByRole('button', { name: '审核与归档' }).click()
  const card = page.locator('.task-review-panel')
  const reject = card.getByRole('button', { name: '退回修改' })
  await card.getByLabel('审核意见').fill('   ')
  await reject.click()
  await expect(card.getByRole('alert')).toContainText('请填写审核意见')
  expect(state.decisions).toHaveLength(0)
  await card.getByLabel('审核意见').fill('请补充恢复复测记录')
  await reject.click()
  await expect(card.locator('.human-record')).toContainText('请补充恢复复测记录')
  expect(state.decisions).toEqual([{
    action: 'reject', version: 1, comment: '请补充恢复复测记录', data_impact: [], intervals_confirmed: false
  }])
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

// 工作台自己的对话浮窗：点悬浮输入框发送后展开、发问时带上当前事件、切换事件后对话沿用同一条会话，
// 断点续问靠每条消息里的工作项事实（work_item），不在前端切换会话。
test('智能事件研判对话浮窗：悬浮输入框发送后展开、发问带当前事件、切换事件后对话延续、新建对话清空', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-smart-event-review' })
  const composer = page.locator('.workbench-composer')
  const panel = page.locator('.floating-conversation')
  const textarea = panel.locator('textarea.input-field')

  await expect(composer).toBeVisible()
  await expect(page.locator('.floating-ball')).toHaveCount(0)
  await expect(panel).toHaveCount(0)
  const handle = composer.locator('.composer-handle')
  const box = await handle.boundingBox()
  const before = await composer.boundingBox()
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await page.mouse.down()
  await page.mouse.move(box.x - 70, box.y - 30, { steps: 5 })
  await page.mouse.up()
  await expect.poll(async () => (await composer.boundingBox()).x).toBeLessThan(before.x - 30)

  const compactInput = composer.getByLabel('向智能体提问')
  await compactInput.fill('这个事件为什么判成仪器故障？')
  await compactInput.press('Enter')
  await expect(panel).toBeVisible()
  await expect(composer).toHaveCount(0)
  await expect(panel.locator('.floating-titles strong')).toHaveText('研判智能体')
  await expect(panel.locator('.floating-subtitle')).toHaveText('靖江站疑似仪器故障')
  await expect(panel.locator('.message.user-message')).toContainText('这个事件为什么判成仪器故障？')
  await expect(panel.locator('.message.agent-message.final')).toContainText('关于 EVT-2 的研判结论：证据一致。')
  expect(state.analyzeCalls).toHaveLength(1)
  const first = state.analyzeCalls[0]
  expect(first.mode).toBe('jiangsu_smart_event_chat')
  expect(first.work_item).toEqual({
    workbench_id: 'jiangsu-smart-event-review',
    workbench_title: '智能事件研判',
    kind: 'smart_event',
    subject_id: 'EVT-2',
    review_id: 'review_EVT-2',
    review_version: 1,
    title: '靖江站疑似仪器故障',
    stage: 'review',
    decision: 'approve'
  })

  // 切换事件：浮窗不关、对话不断，只是"当前事件"变了；会话仍是同一条
  await page.locator('.wbq-option').nth(1).click()
  await expect(panel.locator('.floating-subtitle')).toHaveText('泰兴站疑似站房环境影响')
  await textarea.fill('当前事件的研判依据是什么？')
  await textarea.press('Enter')
  await expect(panel.locator('.message.user-message')).toHaveCount(2)
  expect(state.analyzeCalls).toHaveLength(2)
  const second = state.analyzeCalls[1]
  expect(second.work_item.subject_id).toBe('EVT-1')
  // 同一条会话：前端把第一轮的 session_id 带回来
  expect(second.session_id).toBe(first.session_id)
  expect(second.session_id).toBeTruthy()

  // 收起后浮球回来，再点开对话还在
  await panel.getByRole('button', { name: '收起对话' }).click()
  await expect(panel).toHaveCount(0)
  await expect(composer).toBeVisible()
  await composer.getByRole('button', { name: '展开工作台对话' }).click()
  await expect(panel.locator('.message.user-message')).toHaveCount(2)

  // 新建对话：清空消息，下一条从新会话开始
  await panel.getByRole('button', { name: '新建对话' }).click()
  await expect(panel.locator('.message')).toHaveCount(0)
  await textarea.fill('重新开始：这条事件的结论是什么？')
  await textarea.press('Enter')
  await expect(panel.locator('.message.user-message')).toHaveCount(1)
  expect(state.analyzeCalls).toHaveLength(3)
  expect(state.analyzeCalls[2].session_id).not.toBe(first.session_id)
  // 工作台上跑完这一轮不会触发任何意料之外的接口
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('故障工单审核对话浮窗：发问带当前工单、换条沿用会话、新建对话清空', async ({ page }) => {
  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-fault-work-order-review' })
  await enterDetail(page, 'FA-3')
  const composer = page.locator('.workbench-composer')
  const panel = page.locator('.floating-conversation')
  const textarea = panel.locator('textarea.input-field')

  await expect(composer).toBeVisible()
  const compactInput = composer.getByLabel('向智能体提问')
  await compactInput.fill('把维修完成和监测恢复放在一起核对，先别提交。')
  await compactInput.press('Enter')
  await expect(panel).toBeVisible()
  await expect(panel.locator('.floating-titles strong')).toHaveText('工单协作')
  await expect(panel.locator('.floating-subtitle')).toContainText('兴化站')
  await expect(panel.locator('.message.agent-message.final')).toContainText('关于 FA-3 的研判结论：证据一致。')

  expect(state.analyzeCalls).toHaveLength(1)
  const first = state.analyzeCalls[0]
  expect(first.mode).toBe('jiangsu_work_order_review_chat')
  expect(first.work_item).toMatchObject({
    workbench_id: 'jiangsu-fault-work-order-review',
    workbench_title: '故障工单审核',
    kind: 'fault_work_order',
    subject_id: 'FA-3'
  })
  expect(first.session_id).toBeTruthy()

  // 同台换条：会话不换，当前对象改为新工单；智能体按本轮 work_item 重新定位。
  await openQueue(page)
  await page.locator('.wbq-option').filter({ hasText: 'FA-2' }).click()
  await expect(page.locator('.wb-work [data-order-code]')).toHaveAttribute('data-order-code', 'FA-2')
  await expect(panel.locator('.floating-subtitle')).toContainText('靖江站')
  await textarea.fill('这条工单的申报和恢复时间差是多少？')
  await textarea.press('Enter')
  await expect(panel.locator('.message.user-message')).toHaveCount(2)
  expect(state.analyzeCalls).toHaveLength(2)
  const second = state.analyzeCalls[1]
  expect(second.mode).toBe('jiangsu_work_order_review_chat')
  expect(second.work_item.subject_id).toBe('FA-2')
  expect(second.session_id).toBe(first.session_id)

  // 新建对话：只清空本工作台模式的会话，下一条从新会话开始。
  await panel.getByRole('button', { name: '新建对话' }).click()
  await expect(panel.locator('.message')).toHaveCount(0)
  await textarea.fill('重新开始：这条工单的审核意见是什么？')
  await textarea.press('Enter')
  expect(state.analyzeCalls).toHaveLength(3)
  expect(state.analyzeCalls[2].mode).toBe('jiangsu_work_order_review_chat')
  expect(state.analyzeCalls[2].session_id).not.toBe(first.session_id)
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('两个工作台使用不同对话模式，会话互不共享', async ({ context }) => {
  const eventPage = await context.newPage()
  const eventState = await open(eventPage, { workbench: 'jiangsu-smart-event-review' })
  const eventComposer = eventPage.locator('.workbench-composer')
  await eventComposer.getByLabel('向智能体提问').fill('这个事件为什么这样判？')
  await eventComposer.getByLabel('向智能体提问').press('Enter')
  await expect(eventPage.locator('.floating-conversation')).toBeVisible()
  await expect(eventPage.locator('.floating-conversation')).toContainText('关于 EVT-2 的研判结论')
  await expect.poll(() => eventState.state.resourceRequests).toContain(eventState.state.analyzeCalls[0].session_id)

  const orderPage = await context.newPage()
  const orderState = await open(orderPage, {
    workbench: 'jiangsu-fault-work-order-review',
    subject: 'FA-3'
  })
  const orderComposer = orderPage.locator('.workbench-composer')
  await orderComposer.getByLabel('向智能体提问').fill('这张工单的恢复依据是什么？')
  await orderComposer.getByLabel('向智能体提问').press('Enter')
  await expect(orderPage.locator('.floating-conversation')).toBeVisible()
  await expect(orderPage.locator('.floating-conversation')).toContainText('关于 FA-3 的研判结论')
  await expect.poll(() => orderState.state.resourceRequests).toContain(orderState.state.analyzeCalls[0].session_id)

  expect(eventState.state.analyzeCalls).toHaveLength(1)
  expect(orderState.state.analyzeCalls).toHaveLength(1)
  expect(eventState.state.analyzeCalls[0].mode).toBe('jiangsu_smart_event_chat')
  expect(orderState.state.analyzeCalls[0].mode).toBe('jiangsu_work_order_review_chat')
  expect(eventState.state.analyzeCalls[0].work_item.subject_id).toBe('EVT-2')
  expect(orderState.state.analyzeCalls[0].work_item.subject_id).toBe('FA-3')
  expect(orderState.state.analyzeCalls[0].session_id)
    .not.toBe(eventState.state.analyzeCalls[0].session_id)
  expect(eventState.unexpected).toEqual([])
  expect(orderState.unexpected).toEqual([])
  await eventPage.close()
  await orderPage.close()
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
  const composer = page.locator('.workbench-composer')
  const panel = page.locator('.floating-conversation')
  const textarea = panel.locator('textarea.input-field')

  const { state, errors, unexpected } = await open(page, { workbench: 'jiangsu-smart-event-review' })
  await composer.getByRole('button', { name: '展开工作台对话' }).click()
  await textarea.fill('这个事件为什么判成仪器故障？')
  await textarea.press('Enter')
  await expect(panel.locator('.message.agent-message.final')).toContainText('关于 EVT-2 的研判结论：证据一致。')
  const sessionId = state.analyzeCalls[0].session_id

  // 刷新：会话指针随内存清空，浮窗重开时从本地存储接回上一条会话
  await page.reload()
  await expect(composer).toBeVisible()
  await composer.getByRole('button', { name: '展开工作台对话' }).click()
  await expect(panel.locator('.message.user-message')).toHaveCount(1)
  await expect(panel.locator('.message.agent-message.final')).toContainText('关于 EVT-2 的研判结论：证据一致。')

  await textarea.fill('刷新后接着问：结论还成立吗？')
  await textarea.press('Enter')
  await expect(panel.locator('.message.user-message')).toHaveCount(2)
  // 终态事件落回浮窗观察的那份状态：回答出现、进度行消失、发送键回来
  await expect(panel.locator('.message.agent-message.final')).toHaveCount(2)
  await expect(panel.locator('.send-button')).toBeVisible()
  await expect(panel.locator('.pause-button')).toHaveCount(0)
  expect(state.analyzeCalls).toHaveLength(2)
  expect(state.analyzeCalls[1].session_id).toBe(sessionId)
  expect(state.analyzeCalls[1].mode).toBe('jiangsu_smart_event_chat')
  expect(unexpected).toEqual([])
  expect(errors).toEqual([])
})

test('独立工单审核详情只读', async ({ page }) => {
  const { unexpected, errors } = await open(page, { panel: 'work-order', code: 'FA-3' })
  await expect(page.locator('.wor-header h3')).toHaveText('故障工单审核')
  await expect(page.locator('.detail-header .order-code')).toHaveText('FA-3')
  await expect(page.locator('.action-hint')).toContainText('本页仅查看证据与研判结果。')
  await expect(page.getByRole('button', { name: '通过', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: '不通过', exact: true })).toHaveCount(0)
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


for (const [workbench, subject] of [
  ['jiangsu-smart-event-review', 'EVT-2'], ['jiangsu-fault-work-order-review', 'FA-2']
]) test('双向协作定位、回执与接管 ' + subject, async ({ page }) => {
  const { state } = await open(page, { workbench, subject })
  const bar = page.locator('.js-collab')
  await expect(bar).toBeVisible()
  state.makeCommand = item => ({
    ...item.view, request: 'cmd-' + state.analyzeCalls.length,
    type: 'workbench_view', subject: item.subject_id,
    nodes: [item.view.nodes[0].split(' | ')[0]], window: null, note: '请复核恢复时间'
  })
  await page.getByRole('button', { name: '展开工作台对话' }).click()
  const ask = async text => {
    const input = page.locator('.floating-conversation textarea.input-field')
    await input.fill(text)
    await input.press('Enter')
  }
  await ask('定位节点')
  await expect(bar).toContainText('请复核恢复时间')
  await expect(page.locator('button.is-marked').first()).toBeVisible()
  // 浮窗固定在右侧，盖住协作条右端：收起后接管视图，再展开浮窗继续对话（会话与状态不丢）
  await page.getByLabel('收起对话').click()
  await bar.getByText('停止跟随').click()
  await page.locator('.workbench-composer').getByRole('button', { name: '展开工作台对话' }).click()
  await ask('继续')
  await expect(bar).toContainText('用户已接管')
  expect(state.analyzeCalls[1].work_item.view.receipt).toContain('视图已更新')
  // 同轮回执：第一次命令在页面应用后回传 applied，接管后的第二次命令回传 rejected。
  await expect.poll(() => state.viewReceipts.length).toBeGreaterThanOrEqual(2)
  expect(state.viewReceipts[0]).toMatchObject({ status: 'applied', request_id: 'cmd-1', note_shown: true })
  expect(state.viewReceipts[1]).toMatchObject({ status: 'rejected', request_id: 'cmd-2' })
  if (subject === 'FA-2') {
    await page.getByLabel('收起对话').click()
    await bar.getByRole('button', { name: /带入不通过原因/ }).click()
    await openQueue(page)
    await page.locator('.wbq-option').filter({ hasText: subject }).getByRole('button', { name: '不通过', exact: true }).click()
    await expect(page.locator('.wbq-action-panel textarea')).toHaveValue('请复核恢复时间')
  }
  expect(state.feedback).toHaveLength(0)
  expect(state.dispatch).toHaveLength(0)
})


async function openQuestionStream(baseURL) {
  let pending
  let response
  const frame = (type, data = {}) => `data: ${JSON.stringify({ type, data: {
    session_id: pending.sessionId, run_id: pending.runId, mode: pending.mode, ...data
  } })}\n\n`
  const server = createServer(async (request, reply) => {
    if (!request.url.endsWith('/agent/analyze')) {
      const upstream = proxyRequest(new URL(request.url, baseURL), incoming => {
        reply.writeHead(incoming.statusCode, incoming.headers)
        incoming.pipe(reply)
      })
      upstream.on('error', () => reply.writeHead(502).end())
      request.pipe(upstream)
      return
    }
    const chunks = []
    for await (const chunk of request) chunks.push(chunk)
    const body = JSON.parse(Buffer.concat(chunks).toString('utf8'))
    pending = {
      sessionId: body.session_id || 'workbench-ask-1', runId: 'run-ask-e2e',
      mode: body.mode, workItem: body.work_item
    }
    response = reply
    reply.writeHead(200, { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache' })
    reply.write(frame('start'))
    reply.write(frame('interaction_required', {
      kind: 'structured_question', continuation: 'same_run', interaction_id: 'it-ask-e2e',
      questions: ASK_QUESTIONS, work_item: pending.workItem
    }))
  })
  await new Promise((resolve, reject) => {
    server.once('error', reject)
    server.listen(0, '127.0.0.1', resolve)
  })
  return {
    origin: `http://127.0.0.1:${server.address().port}`,
    get pending() { return pending },
    finish(status, decision) {
      response.write(frame('interaction_resolved', { interaction_id: 'it-ask-e2e', status, decision }))
      response.end(frame('complete', { answer: `本轮研判结论：${status}。` }))
    },
    close() {
      server.closeAllConnections()
      return new Promise(resolve => server.close(resolve))
    }
  }
}

for (const [workbench, subject, outcome] of [
  ['jiangsu-smart-event-review', 'EVT-2', 'resolved'],
  ['jiangsu-fault-work-order-review', 'FA-2', 'cancelled'],
  ['jiangsu-smart-event-review', 'EVT-2', 'expired']
]) test(`工作台主动询问：原分析流继续 ${subject} ${outcome}（C3 浏览器层）`, async ({ page, baseURL }) => {
  const questionStream = await openQuestionStream(baseURL)
  try {
    const { state } = await open(page, { workbench, subject, questionStream })
    await page.getByRole('button', { name: '展开工作台对话' }).click()
    const input = page.locator('.floating-conversation textarea.input-field')
    await input.fill('缺一个关键事实：现在无法判断是不是现场干扰')
    await input.press('Enter')

    const dialog = page.locator('.interaction-strip')
    await expect(dialog).toContainText('现场是否正在洒水？')
    await expect(page.locator('.floating-conversation .pause-button')).toBeVisible()
    if (outcome === 'resolved') {
      await dialog.locator('.question-option').filter({ hasText: '是' }).locator('input').check()
      await dialog.getByRole('button', { name: '提交' }).click()
    } else if (outcome === 'cancelled') {
      await dialog.getByRole('button', { name: '取消' }).click()
    } else {
      questionStream.finish('expired')
    }

    await expect(dialog).toHaveCount(0)
    await expect(page.locator('.floating-conversation').getByText(`本轮研判结论：${outcome}。`)).toBeVisible()
    expect(state.analyzeCalls).toHaveLength(1)
    if (outcome === 'expired') {
      expect(state.interactionPosts).toHaveLength(0)
    } else {
      expect(state.interactionPosts).toHaveLength(1)
      expect(state.interactionPosts[0]).toMatchObject({
        session_id: questionStream.pending.sessionId, run_id: questionStream.pending.runId,
        interaction_id: 'it-ask-e2e', decision: outcome === 'resolved' ? 'answer' : 'reject',
        work_item: { subject_id: subject }
      })
    }
    expect(state.feedback).toHaveLength(0)
    expect(state.dispatch).toHaveLength(0)
  } finally {
    await questionStream.close()
  }
})


test('运行中补充收尾退回队列后，续发请求保留工作项与工单模式（B）', async ({ page }) => {
  const { state } = await open(page, { workbench: 'jiangsu-smart-event-review', subject: 'EVT-2' })
  await page.getByRole('button', { name: '展开工作台对话' }).click()
  const ask = async text => {
    const input = page.locator('.floating-conversation textarea.input-field')
    await input.fill(text)
    await input.press('Enter')
  }
  const gate = { promise: null, release: null }
  gate.promise = new Promise(resolve => { gate.release = resolve })
  state.analyzeGate = gate
  state.deferSteering = true

  await ask('第一问：当前结论')
  await expect.poll(() => state.analyzeCalls.length).toBe(1)
  // 运行中补充（工作台默认引导投递）→ steer 接受
  await ask('现场正在洒水')
  await expect.poll(() => state.steerCalls.length).toBe(1)
  expect(state.steerCalls[0].message).toBe('现场正在洒水')
  expect(state.steerCalls[0].work_item?.subject_id).toBe('EVT-2')
  expect(state.steerCalls[0].work_item?.review_id).toBeTruthy()

  // 收尾：引导退回队列后自动续发，请求必须带提交时的工作项与模式
  gate.release()
  await expect.poll(() => state.analyzeCalls.length).toBe(2)
  const second = state.analyzeCalls[1]
  expect(second.query).toBe('现场正在洒水')
  expect(second.mode).toBe('jiangsu_smart_event_chat')
  expect(second.work_item?.subject_id).toBe('EVT-2')
  expect(second.work_item?.review_id).toBe(state.steerCalls[0].work_item.review_id)
  // 队列续发沿用原会话：嵌入式浮窗不能被 switchMode 当成“进入模式开新会话”。
  expect(second.session_id).toBe(state.analyzeCalls[0].session_id)
  expect(state.feedback).toHaveLength(0)
  expect(state.dispatch).toHaveLength(0)
})

test('首轮补充遇到 steer 暂未落位（404）时重试，而不是退回下一轮（B）', async ({ page }, testInfo) => {
  testInfo.setTimeout(60000)
  const { state } = await open(page, { workbench: 'jiangsu-smart-event-review', subject: 'EVT-2' })
  await page.getByRole('button', { name: '展开工作台对话' }).click()
  const ask = async text => {
    const input = page.locator('.floating-conversation textarea.input-field')
    await input.fill(text)
    await input.press('Enter')
  }
  const gate = { promise: null, release: null }
  gate.promise = new Promise(resolve => { gate.release = resolve })
  state.analyzeGate = gate
  state.steerStatuses = [404, 200]
  state.emitSteerApplied = true

  await ask('第一问：当前结论')
  await expect.poll(() => state.analyzeCalls.length).toBe(1)
  await ask('现场正在洒水')
  await expect.poll(() => state.steerCalls.length, { timeout: 10000 }).toBe(2)
  expect(state.steerCalls[0].message).toBe('现场正在洒水')
  expect(state.steerCalls[1].message).toBe('现场正在洒水')
  expect(state.steerCalls[1].session_id).toBe(state.analyzeCalls[0].session_id)
  gate.release()
  // 重试成功后补充已注入当前轮，不再产生第二次 analyze
  await expect.poll(() => state.analyzeCalls.length).toBe(1)
  await page.waitForTimeout(800)
  expect(state.analyzeCalls).toHaveLength(1)
  expect(state.analyzeCalls[0].session_id).toBe(state.steerCalls[1].session_id)
})

test('切项后旧目标的排队补充不发送，仅提示重新确认（B）', async ({ page }) => {
  const { state } = await open(page, { workbench: 'jiangsu-smart-event-review' })
  await page.getByRole('button', { name: '展开工作台对话' }).click()
  const ask = async text => {
    const input = page.locator('.floating-conversation textarea.input-field')
    await input.fill(text)
    await input.press('Enter')
  }
  const gate = { promise: null, release: null }
  gate.promise = new Promise(resolve => { gate.release = resolve })
  state.analyzeGate = gate
  state.deferSteering = true

  await ask('第一问：当前结论')
  await expect.poll(() => state.analyzeCalls.length).toBe(1)
  await ask('现场正在洒水')
  await expect.poll(() => state.steerCalls.length).toBe(1)

  // 运行结束前切到另一个事件（浮窗跟随当前工作项）
  await page.locator('.wbq-option').nth(1).click()
  await expect(page.locator('.floating-subtitle')).toHaveText('泰兴站疑似站房环境影响')

  gate.release()
  // 旧目标（EVT-2）的排队项不得自动发送：只有第一问的请求，且出现重新确认提示。
  await expect.poll(() => state.analyzeCalls.length).toBe(1)
  await expect(page.locator('.floating-notice').filter({ hasText: '目标工作项或审核版本已变化' })).toBeVisible()
  expect(state.analyzeCalls.every(call => call.work_item?.subject_id !== 'EVT-2' || call.query === '第一问：当前结论')).toBe(true)
  expect(state.feedback).toHaveLength(0)
  expect(state.dispatch).toHaveLength(0)
})


test('工单：手写值不被旧 AI 预填覆盖，过期后旧预填不再回填（第四轮）', async ({ page }) => {
  test.slow()
  const { state } = await open(page, { workbench: 'jiangsu-fault-work-order-review', subject: 'FA-2' })
  const bar = page.locator('.js-collab')
  state.makeCommand = item => ({
    ...item.view, request: 'r4-v1', type: 'workbench_view', subject: item.subject_id,
    nodes: [item.view.nodes[0].split(' | ')[0]], window: null, note: 'V1_AI 旧意见'
  })
  await page.getByRole('button', { name: '展开工作台对话' }).click()
  const ask = async text => {
    const input = page.locator('.floating-conversation textarea.input-field')
    await input.fill(text)
    await input.press('Enter')
  }
  await ask('定位节点')
  await expect(bar).toContainText('V1_AI 旧意见')
  await bar.getByRole('button', { name: /带入不通过原因/ }).click()
  await page.getByLabel('收起对话').click()
  await openQueue(page)
  const row = page.locator('.wbq-option').filter({ hasText: 'FA-2' })
  await row.getByRole('button', { name: '不通过', exact: true }).click()
  const textarea = page.locator('.wbq-action-panel textarea')
  await expect(textarea).toHaveValue('V1_AI 旧意见')
  // 人工在真实输入框追加手写内容：表单打开期间不得被自动覆盖。
  const handwritten = ['V1_AI 旧意见', '手写补充：已电话确认现场恢复。']
    .join(String.fromCharCode(10))
  await textarea.fill(handwritten)
  await expect(textarea).toHaveValue(handwritten)
  await page.keyboard.press('Escape')

  // 收到过期业务结果：旧 AI 草稿失效并提示刷新（只读上一版区域保留）。
  await page.locator('.workbench-composer').getByRole('button', { name: '展开工作台对话' }).click()
  await ask('查版本')
  await expect(bar).toContainText('页面审核版本落后')
  await expect(bar).toContainText('V1_AI 旧意见')
  await page.keyboard.press('Escape')

  // 重新打开表单：旧 AI 预填不得回填，必须人工重新填写。
  await openQueue(page)
  await row.getByRole('button', { name: '不通过', exact: true }).click()
  await expect(textarea).toHaveValue('')
  await textarea.fill('人工新意见：按当前版本核对。')

  // 旧版本提交仍由业务端 409 拦截。
  state.beforeFeedback = record => { record.version += 1; record.key_reason = '其他审核已产生新版' }
  await page.locator('.wbq-action-panel').getByRole('button', { name: '提交并增量研判' }).click()
  await expect(page.locator('.wbq-action-message')).toContainText('工单研判结果已更新')
})

test('事件：带入归档意见的手写内容不被旧 AI 预填覆盖，过期后旧预填不再回填（第四轮）', async ({ page }) => {
  test.slow()
  const { state } = await open(page, { workbench: 'jiangsu-smart-event-review', subject: 'EVT-2' })
  const bar = page.locator('.js-collab')
  state.makeCommand = item => ({
    ...item.view, request: 'r4-evt-v1', type: 'workbench_view', subject: item.subject_id,
    nodes: [item.view.nodes[0].split(' | ')[0]], window: null, note: 'V1_EVT_AI 旧意见'
  })
  await page.getByRole('button', { name: '展开工作台对话' }).click()
  const ask = async text => {
    const input = page.locator('.floating-conversation textarea.input-field')
    await input.fill(text)
    await input.press('Enter')
  }
  await ask('定位线索')
  await expect(bar).toContainText('V1_EVT_AI 旧意见')
  // 事件没有人工反馈入口：AI 草稿由人带进归档的「审核意见」，带入本身不提交
  await expect(bar.getByRole('button', { name: /带入事件反馈/ })).toHaveCount(0)
  await bar.getByRole('button', { name: /带入归档意见/ }).click()
  await expect(bar).toContainText('核对并提交归档意见')
  await page.getByLabel('收起对话').click()
  await openQueue(page)
  const row = page.locator('.wbq-option').filter({ hasText: '靖江站' })
  await row.getByRole('button', { name: '归档', exact: true }).click()
  const actionPanel = page.locator('.wbq-action-panel')
  await expect(actionPanel).toContainText('确认归档并结束本次处置')
  const textarea = actionPanel.getByRole('textbox')
  await expect(textarea).toHaveValue('V1_EVT_AI 旧意见')
  const handwritten = ['V1_EVT_AI 旧意见', '手写补充：现场已核验。']
    .join(String.fromCharCode(10))
  await textarea.fill(handwritten)
  await expect(textarea).toHaveValue(handwritten)
  await page.keyboard.press('Escape')

  // 同对象过期结果：旧 AI 草稿失效并提示刷新，迟到的失效不覆盖表单手写内容。
  await page.locator('.workbench-composer').getByRole('button', { name: '展开工作台对话' }).click()
  await ask('查版本')
  await expect(bar).toContainText('页面审核版本落后')
  await expect(bar).toContainText('V1_EVT_AI 旧意见')
  await page.keyboard.press('Escape')

  // 重新打开归档表单：旧 AI 预填不得回填；人工照常选原因写意见归档。
  await openQueue(page)
  await row.getByRole('button', { name: '归档', exact: true }).click()
  await expect(textarea).toHaveValue('')
  await actionPanel.locator('.wbq-action-field').first().locator('select').selectOption('已自行恢复')
  await textarea.fill('人工新意见：按当前版本重新核验。')
  await actionPanel.getByRole('button', { name: '确认归档' }).click()
  await expect(page.locator('.wbq-action-message.is-ok')).toContainText('已归档')
  expect(state.decisions).toHaveLength(1)
  expect(state.decisions[0]).toMatchObject({ action: 'confirm', comment: '不派单原因：已自行恢复\n研判评价：未评价\n人工新意见：按当前版本重新核验。' })
})


for (const afterReload of [false, true]) {
test('事件：归档表单打开期间版本过期，旧 AI 预填提交零请求' + (afterReload ? '（第六轮自动刷新）' : '（第五轮）'), async ({ page }) => {
  test.slow()
  const { state } = await open(page, { workbench: 'jiangsu-smart-event-review', subject: 'EVT-2' })
  const bar = page.locator('.js-collab')
  state.makeCommand = item => ({
    ...item.view, request: 'r5-evt-v1', type: 'workbench_view', subject: item.subject_id,
    nodes: [item.view.nodes[0].split(' | ')[0]], window: null, note: 'V1_EVT_AI 旧意见'
  })
  await page.getByRole('button', { name: '展开工作台对话' }).click()
  const ask = async text => {
    const input = page.locator('.floating-conversation textarea.input-field')
    await input.fill(text)
    await input.press('Enter')
  }
  await ask('定位线索')
  await expect(bar).toContainText('V1_EVT_AI 旧意见')
  await bar.getByRole('button', { name: /带入归档意见/ }).click()
  await page.getByLabel('收起对话').click()

  // 挂起“查版本”的响应：表单先打开并完成预填
  let release
  state.versionGate = new Promise(resolve => { release = resolve })
  await page.getByRole('button', { name: '展开工作台对话' }).click()
  await ask('查版本')
  await expect.poll(() => state.analyzeCalls.length).toBe(2)
  await page.getByLabel('收起对话').click()

  await openQueue(page)
  const row = page.locator('.wbq-option').filter({ hasText: '靖江站' })
  await row.getByRole('button', { name: '归档', exact: true }).click()
  const actionPanel = page.locator('.wbq-action-panel')
  const textarea = actionPanel.getByRole('textbox')
  await expect(textarea).toHaveValue('V1_EVT_AI 旧意见')

  // 表单保持打开时释放过期通知
  release()
  await expect(bar).toContainText('页面审核版本落后')
  if (afterReload) {
    const count = state.smartQueries.length
    state.records.find(r => r.subject_id === 'EVT-2').version = 2
    await expect.poll(() => state.smartQueries.length, { timeout: 30000 }).toBeGreaterThan(count)
    await expect(bar).toContainText('已刷新到最新审核版本')
  }
  await expect(textarea).toHaveValue('V1_EVT_AI 旧意见')
  // 归档原因必选：先选原因，旧草稿的提交才会走到「版本已过期」的前端阻断
  await actionPanel.locator('.wbq-action-field').first().locator('select').selectOption('已自行恢复')
  // 不修改内容直接提交：前端阻断，零网络请求
  await actionPanel.getByRole('button', { name: '确认归档' }).click()
  await expect(actionPanel.locator('.wbq-action-error')).toContainText('刷新')
  await expect(textarea).toHaveValue('V1_EVT_AI 旧意见')
  expect(state.decisions).toHaveLength(0)

  if (afterReload) {
    // 刷新后关闭旧表单，新版本的新 AI 草稿可正常提交一次。
    await page.keyboard.press('Escape')
    state.makeCommand = item => ({
      ...item.view, request: 'r6-evt-v2', type: 'workbench_view', subject: item.subject_id,
      nodes: [item.view.nodes[0].split(' | ')[0]], window: null, note: 'V2_EVT_AI 新意见'
    })
    await page.locator('.workbench-composer').getByRole('button', { name: '展开工作台对话' }).click()
    await ask('重新定位线索')
    await expect(bar).toContainText('V2_EVT_AI 新意见')
    await bar.getByRole('button', { name: /带入归档意见/ }).click()
    await page.getByLabel('收起对话').click()
    await openQueue(page)
    await row.getByRole('button', { name: '归档', exact: true }).click()
    await expect(textarea).toHaveValue('V2_EVT_AI 新意见')
    await actionPanel.locator('.wbq-action-field').first().locator('select').selectOption('已自行恢复')
    await actionPanel.getByRole('button', { name: '确认归档' }).click()
    await expect.poll(() => state.decisions.length).toBe(1)
    expect(state.decisions[0]).toMatchObject({ action: 'confirm', version: 2, comment: '不派单原因：已自行恢复\n研判评价：未评价\nV2_EVT_AI 新意见' })
  }
})

test('工单：表单打开期间版本过期，旧 AI 预填提交零请求' + (afterReload ? '（第六轮自动刷新）' : '（第五轮）'), async ({ page }) => {
  test.slow()
  const { state } = await open(page, { workbench: 'jiangsu-fault-work-order-review', subject: 'FA-2' })
  const bar = page.locator('.js-collab')
  state.makeCommand = item => ({
    ...item.view, request: 'r5-order-v1', type: 'workbench_view', subject: item.subject_id,
    nodes: [item.view.nodes[0].split(' | ')[0]], window: null, note: 'V1_AI 旧意见'
  })
  await page.getByRole('button', { name: '展开工作台对话' }).click()
  const ask = async text => {
    const input = page.locator('.floating-conversation textarea.input-field')
    await input.fill(text)
    await input.press('Enter')
  }
  await ask('定位节点')
  await expect(bar).toContainText('V1_AI 旧意见')
  await bar.getByRole('button', { name: /带入不通过原因/ }).click()
  await page.getByLabel('收起对话').click()

  let release
  state.versionGate = new Promise(resolve => { release = resolve })
  await page.getByRole('button', { name: '展开工作台对话' }).click()
  await ask('查版本')
  await expect.poll(() => state.analyzeCalls.length).toBe(2)
  await page.getByLabel('收起对话').click()

  await openQueue(page)
  const row = page.locator('.wbq-option').filter({ hasText: 'FA-2' })
  await row.getByRole('button', { name: '不通过', exact: true }).click()
  const actionPanel = page.locator('.wbq-action-panel')
  const textarea = actionPanel.locator('textarea')
  await expect(textarea).toHaveValue('V1_AI 旧意见')
  // 人工增补后过期：提交前仍须阻断，且保留手写内容。
  const handwritten = ['V1_AI 旧意见', '手写补充：现场已复核。'].join(String.fromCharCode(10))
  await textarea.fill(handwritten)

  release()
  await expect(bar).toContainText('页面审核版本落后')
  if (afterReload) {
    const count = state.orderQueries.length
    state.records.find(r => r.subject_id === 'FA-2').version = 2
    await expect.poll(() => state.orderQueries.length, { timeout: 30000 }).toBeGreaterThan(count)
    await expect(bar).toContainText('已刷新到最新审核版本')
  }
  await actionPanel.getByRole('button', { name: '提交并增量研判' }).click()
  await expect(actionPanel.locator('.wbq-action-error')).toContainText('刷新')
  await expect(textarea).toHaveValue(handwritten)
  expect(state.feedback).toHaveLength(0)

  if (afterReload) {
    // 刷新后关闭旧表单，新版本的新 AI 草稿可正常提交一次（含人工增补）。
    await page.keyboard.press('Escape')
    state.makeCommand = item => ({
      ...item.view, request: 'r6-order-v2', type: 'workbench_view', subject: item.subject_id,
      nodes: [item.view.nodes[0].split(' | ')[0]], window: null, note: 'V2_AI 新意见'
    })
    await page.locator('.workbench-composer').getByRole('button', { name: '展开工作台对话' }).click()
    await ask('重新定位节点')
    await expect(bar).toContainText('V2_AI 新意见')
    await bar.getByRole('button', { name: /带入不通过原因/ }).click()
    await page.getByLabel('收起对话').click()
    await openQueue(page)
    await row.getByRole('button', { name: '不通过', exact: true }).click()
    const fresh = ['V2_AI 新意见', '新增人工补充：按 V2 核对。'].join(String.fromCharCode(10))
    await expect(textarea).toHaveValue('V2_AI 新意见')
    await textarea.fill(fresh)
    await actionPanel.getByRole('button', { name: '提交并增量研判' }).click()
    await expect.poll(() => state.feedback.length).toBe(1)
    expect(state.feedback[0]).toMatchObject({ code: 'FA-2', verdict: 'fail', reason: fresh })
  }
})
}
