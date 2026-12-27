import assert from 'node:assert/strict'
import test from 'node:test'

import {
  attachmentItems, factValue, faultWorkOrderView, logs, orderFacts, shortStepDate, stepSections, steps,
} from './jiangsuFaultWorkOrderView.js'

// 工单审核工作台 e2e 夹具同形态的详单：清单条目 order + 主表 wo + 流程定义 + 处置记录 + 附件
const detail = {
  order: { workingOrderCode: 'GD202612040001', currentPointFormCode: 'FaultApprove', stationCode: 'System.Collections.Generic.List`1[System.String]' },
  wo: {
    workingOrderCode: 'GD202612040001', orderTypeStr: '故障工单', orderType: 'Fault',
    province: '江苏省', city: '泰州市', stationName: '兴化站',
    createTime: '2026-12-04T08:10:00', createUserName: '王建单',
    orderTitle: '兴化站自动质控跨度不合格', orderContent: 'NO 首检跨度异常，申请核验故障时段。',
    orderStatusStr: '处理中', otherContent: '首检跨度偏差 12%', isMakeup: false,
  },
  workFlowInfo: { stepList: [
    { guid: 's1', taskName: '创建工单', formCode: 'CreateOrder' },
    { guid: 's2', taskName: '故障处理', formCode: 'FaultProcess' },
    { guid: 's3', taskName: '工单审核', formCode: 'FaultReview', orderDetailDto: {
      isSubmit: true, processStatus: true, submitRemark: '复核通过，同意按申报剔除。',
      processUserName: '赵审核', processTimeStr: '2026-12-06T09:00:00+08:00' } },
    { guid: 's4', taskName: '工单审批', formCode: 'FaultApprove' },
  ] },
  faultDevice: { deviceTypeName: '自动监测设备', deviceBrand: '聚光科技', deviceCode: 'XH-AQM-01', deviceModel: 'AQMS-3000' },
  details: [
    { processStep: 'FaultProcess', processStepName: '现场维修', processUserName: '李处置', faultProcessType: 1,
      processSdtTime: '2026-12-04T09:30:00+08:00', processEdtTime: '2026-12-04T10:00:00+08:00',
      processTimeStr: '2026-12-04T10:00:00+08:00', submitRemark: '检查采样管路并处理。', isSubmit: true, processStatus: true },
    { processStepName: '恢复复测', processUserName: '李处置', processSdtTime: '2026-12-04T10:00:00+08:00',
      processEdtTime: '2026-12-04T11:00:00+08:00', processTimeStr: '2026-12-04T11:00:00+08:00',
      submitRemark: '恢复后完成复测。', isSubmit: true, processStatus: true },
    { processStepName: '运维单位复核', processUserName: '赵审核', processSdtTime: '2026-12-06T08:00:00+08:00',
      processEdtTime: '2026-12-06T09:00:00+08:00', processTimeStr: '2026-12-06T09:00:00+08:00',
      submitRemark: '复核通过。', isSubmit: true, processStatus: true, overRemark: '超时 2 小时' },
  ],
  attachments: [
    { fileName: '现场.jpg', typeCode: 'FaultProcess', download_status: 'success', content_type: 'image/jpeg', size_bytes: 2048 },
    { fileName: '回执.pdf', typeCode: 'FaultProcess', download_status: 'failed' },
    { fileName: '审核说明.png', typeCode: 'FaultReview', download_status: 'success', content_type: 'application/jpg' },
    { fileName: '未下载.jpg', typeCode: 'FaultApprove' },
  ],
}

const attachments = attachmentItems(detail.attachments, { urls: { 0: 'blob:0', 2: 'blob:2' }, failures: new Set([1]) })

test('故障工单左栏视图：步骤条、工单信息、故障设备与故障现象照平台详情页行名行序', () => {
  const view = faultWorkOrderView(detail, { attachments })
  assert.deepEqual(view.steps.map(step => step.name), ['创建工单', '故障处理', '工单审核', '工单审批'])
  assert.deepEqual(view.steps.map(step => step.statusKey), ['pending', 'ok', 'pending', 'info'])
  assert.equal(view.steps[1].user, '李处置')
  assert.deepEqual(view.steps.map(step => step.icon), [1, 2, 3, 4])
  assert.equal(view.infoType, '故障工单')
  assert.deepEqual(view.infoFacts.map(row => [row.label, row.value]), [
    ['工单号', 'GD202612040001'], ['站点', '江苏省 - 泰州市 - 兴化站'], ['建单时间', '2026-12-04 08:10:00'],
    ['建单人', '王建单'], ['工单标题', '兴化站自动质控跨度不合格'],
    ['工单内容', 'NO 首检跨度异常，申请核验故障时段。'], ['工单状态', '处理中'],
  ])
  assert.deepEqual(view.faultDeviceFacts.map(row => [row.label, row.value]), [
    ['设备类型', '自动监测设备'], ['设备品牌', '聚光科技'], ['设备编号', 'XH-AQM-01'], ['设备型号', 'AQMS-3000'],
  ])
  assert.deepEqual(view.symptomFact, { key: 'otherContent', label: '故障现象', value: '首检跨度偏差 12%' })
})

test('步骤处理章节以处置记录为主还原，stepList 没有的步骤随后补上，附件按步骤挂', () => {
  const sections = stepSections(detail, attachments)
  assert.deepEqual(sections.map(section => section.title), ['故障处理', '工单审核', '恢复复测', '运维单位复核'])
  assert.deepEqual(sections[0].rows.map(row => [row.label, row.value]), [
    ['处理方式', '现场维修'], ['处理说明', '检查采样管路并处理。'],
    ['处理人', '李处置'], ['处理时间', '2026-12-04 10:00:00'],
  ])
  // 故障处理的两个附件：一个已就绪、一个加载失败；第三个挂在工单审核
  assert.deepEqual(sections[0].attachments.map(item => [item.name, item.status, item.url]),
    [['现场.jpg', 'success', 'blob:0'], ['回执.pdf', 'load_failed', null]])
  assert.deepEqual(sections[1].rows.map(row => [row.label, row.value]), [
    ['是否通过', '通过'], ['审核说明', '复核通过，同意按申报剔除。'],
    ['处理人', '赵审核'], ['处理时间', '2026-12-06 09:00:00'],
  ])
  assert.deepEqual(sections[1].attachments.map(item => item.name), ['审核说明.png'])
  // 处置记录里没有步骤码的条目没有附件
  assert.deepEqual(sections[2].attachments, [])
})

test('旧证据包的 stepList 带 orderDetailDto 时补充处理方式、远程处理与更换信息', () => {
  const legacy = {
    ...detail,
    details: [{ processStep: 'FaultProcess', processStepName: '故障处理', isSubmit: true, processUserName: '李处置',
      processTimeStr: '2026-12-04T10:00:00+08:00', submitRemark: '返厂处理。' }],
    changeDevice: { deviceTypeName: '自动监测设备', deviceBrand: '聚光科技', deviceCode: 'XH-AQM-09' },
    workFlowInfo: { stepList: [
      { taskName: '创建工单', formCode: 'CreateOrder' },
      { taskName: '故障处理', formCode: 'FaultProcess', orderDetailDto: {
        isSubmit: true, isCancel: false, faultProcessType: 3,
        faultDto: { isRemote: 0, changeTime: '2026-12-05T08:00:00+08:00' } } },
    ] },
  }
  const [section] = stepSections(legacy, [])
  assert.deepEqual(section.rows.map(row => [row.label, row.value]), [
    ['是否作废', '否'], ['远程处理', '否'], ['处理方式', '换回原机'],
    ['更换时间', '2026-12-05 08:00:00'], ['更换设备', '自动监测设备 / 聚光科技 / XH-AQM-09'],
    ['处理说明', '返厂处理。'], ['处理人', '李处置'], ['处理时间', '2026-12-04 10:00:00'],
  ])
  // 远程处理不出现处理方式与更换信息
  const remote = structuredClone(legacy)
  remote.workFlowInfo.stepList[1].orderDetailDto.faultDto.isRemote = 1
  assert.deepEqual(stepSections(remote, [])[0].rows.map(row => row.label), ['是否作废', '远程处理', '处理说明', '处理人', '处理时间'])
  // 什么都没提交的步骤不出章节
  assert.deepEqual(stepSections({ ...detail, details: [] }, [])[0]?.rows.map(row => row.label), ['是否通过', '审核说明', '处理人', '处理时间'])
})

test('日志表取处置记录的全部行：处理状态与超时信息照平台 OrderLogs', () => {
  assert.deepEqual(logs(detail), [
    { index: 1, step: '现场维修', user: '李处置', start: '2026-12-04T09:30:00+08:00', end: '2026-12-04T10:00:00+08:00',
      remark: '检查采样管路并处理。', status: '通过', over: '' },
    { index: 2, step: '恢复复测', user: '李处置', start: '2026-12-04T10:00:00+08:00', end: '2026-12-04T11:00:00+08:00',
      remark: '恢复后完成复测。', status: '通过', over: '' },
    { index: 3, step: '运维单位复核', user: '赵审核', start: '2026-12-06T08:00:00+08:00', end: '2026-12-06T09:00:00+08:00',
      remark: '复核通过。', status: '通过', over: '超时 2 小时' },
  ])
  assert.deepEqual(logs({ details: [{}, null, {}] }), [])
  assert.equal(logs({ details: [{ isSubmit: true, processStatus: false, processStepName: '工单审核' }] })[0].status, '不通过')
})

test('附件条目按扩展名识别图片，加载失败与未下载各有状态', () => {
  assert.deepEqual(attachments.map(item => [item.name, item.isImage, item.status, item.url]), [
    ['现场.jpg', true, 'success', 'blob:0'],
    ['回执.pdf', false, 'load_failed', null],
    // 平台把图片类型写成 application/jpg：按扩展名仍识别为图片
    ['审核说明.png', true, 'success', 'blob:2'],
    ['未下载.jpg', true, 'pending', null],
  ])
  assert.equal(attachmentItems(null).length, 0)
  assert.equal(attachmentItems([{ download_status: 'success' }])[0].name, '附件 1')
})

test('事实值：布尔、时间串与枚举中文', () => {
  assert.equal(factValue(true), '是')
  assert.equal(factValue(false), '否')
  assert.equal(factValue('2026-12-04T08:10'), '2026-12-04 08:10:00')
  assert.equal(factValue('2026-12-04 08:10:00.123'), '2026-12-04 08:10:00')
  assert.equal(factValue(0), '0')
})

test('全量事实列表丢弃平台序列化残留，枚举只留中文字段并按字段顺序排', () => {
  const facts = orderFacts(detail)
  const labels = facts.map(row => row.label)
  // 行名来自标签表：登记了标签的字段才列出（工单标题由页面标题行展示，不在事实列表里）
  assert.ok(labels.includes('工单号') && labels.includes('工单类型'))
  assert.ok(labels.indexOf('工单号') < labels.indexOf('工单类型'))
  assert.ok(!facts.some(row => row.value.startsWith('System.')))
  assert.ok(!facts.some(row => row.key === 'orderType' || row.key === 'currentPoint' || row.key === 'stationCode'))
  assert.ok(facts.length <= 32)
})

test('步骤条与空数据：没有流程定义或处置记录时不报错', () => {
  assert.deepEqual(faultWorkOrderView({}), {
    steps: [], infoType: '', infoFacts: [], symptomFact: null, faultDeviceFacts: [], stepSections: [], logs: [],
  })
  assert.deepEqual(steps(null), [])
  // 清单与主表都没有站点、标题时用调用方给的兜底
  const view = faultWorkOrderView({ order: { workingOrderCode: 'F1' } }, { siteName: '丙站', title: '兜底标题' })
  assert.deepEqual(view.infoFacts.map(row => [row.label, row.value]), [
    ['工单号', 'F1'], ['站点', '丙站'], ['工单标题', '兜底标题'],
  ])
})

test('步骤条日期用 MM-DD HH:mm 短格式', () => {
  assert.equal(shortStepDate(new Date(2026, 11, 6, 9, 5).toString()), '12-06 09:05')
  assert.equal(shortStepDate('不是时间'), '不是时间')
})
