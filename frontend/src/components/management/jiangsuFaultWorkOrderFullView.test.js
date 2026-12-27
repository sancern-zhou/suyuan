import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import * as Vue from 'vue'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { renderToString } from '@vue/server-renderer'

import { attachmentItems, factValue, faultWorkOrderView, shortStepDate } from '../../services/jiangsuFaultWorkOrderView.js'

const read = file => fs.readFileSync(path.join(import.meta.dirname, file), 'utf8')

// 把 <script setup> 编译成组件对象（剥掉 import，依赖由 bindings 注入），模板编译成 render；
// 渲染时把 setup 的返回值作为根实例状态（与 evaluationCenter.test.js 同一做法）
function compileSfc(file, bindings = {}) {
  const { descriptor } = parse(read(file))
  const setup = compileScript(descriptor, { id: `test-${file}` }).content
    .replace(/^import[\s\S]*?from ['"][^'"]+['"];?\s*$/gm, '')
    .replace('export default', 'return')
  const api = { _defineComponent: Vue.defineComponent, computed: Vue.computed, ...bindings }
  const component = new Function('Vue', ...Object.keys(api), setup)(Vue, ...Object.values(api))
  const { code, errors } = compileTemplate({
    source: descriptor.template.content, id: `render-${file}`, compilerOptions: { mode: 'function' },
  })
  assert.deepEqual(errors, [])
  return { component, render: new Function('Vue', code)(Vue) }
}

async function renderSfc({ component, render }, props, components = {}) {
  const warnings = []
  const state = component.setup(props, {
    expose: () => {},
    emit: (...args) => warnings.push(`emitted:${args.join(',')}`),
  })
  const app = Vue.createSSRApp({ components, setup: () => ({ ...state }), render })
  app.config.warnHandler = message => warnings.push(message)
  const html = await renderToString(app)
  assert.deepEqual(warnings, [])
  return html
}

// 附件缩略图组件的等价替身：图片给缩略图按钮，其余按状态写中文说明（与 JiangsuWorkOrderAttachments 同版式）
const attachmentsComponent = {
  props: { attachments: { type: Array, default: () => [] } },
  emits: ['preview'],
  render() {
    const labels = { pending: '待下载', failed: '下载失败', load_failed: '加载失败' }
    return Vue.h('div', { class: 'attachment-grid' }, this.attachments.map(att => Vue.h('figure', {
      'data-name': att.name, 'data-status': att.status,
    }, [
      att.isImage && att.url
        ? Vue.h('button', { type: 'button', class: 'attachment-thumb', title: att.name, onClick: () => this.$emit('preview', att.url) },
          [Vue.h('img', { src: att.url, alt: att.name })])
        : Vue.h('span', { class: 'attachment-file' }, `${att.name}（${att.status === 'success' ? '加载中' : (labels[att.status] || '未就绪')}）`),
      Vue.h('figcaption', att.name),
    ])))
  },
}
const fullView = compileSfc('JiangsuFaultWorkOrderFullView.vue', {
  JiangsuWorkOrderAttachments: attachmentsComponent, factValue, faultWorkOrderView, shortStepDate,
})

// 工单审核工作台 e2e 夹具同形态：步骤条 → 工单类型 → 工单信息 → 故障设备 → 步骤处理（含附件）→ 日志表
const detail = {
  order: { workingOrderCode: 'GD202612040001', currentPointFormCode: 'FaultApprove' },
  wo: {
    workingOrderCode: 'GD202612040001', orderTypeStr: '故障工单', province: '江苏省', city: '泰州市', stationName: '兴化站',
    createTime: '2026-12-04T08:10:00', createUserName: '王建单', orderTitle: '兴化站自动质控跨度不合格',
    orderContent: 'NO 首检跨度异常，申请核验故障时段。', orderStatusStr: '处理中', otherContent: '首检跨度偏差 12%',
  },
  workFlowInfo: { stepList: [
    { guid: 's1', taskName: '创建工单', formCode: 'CreateOrder' },
    { guid: 's2', taskName: '故障处理', formCode: 'FaultProcess' },
    { guid: 's3', taskName: '工单审核', formCode: 'FaultReview', orderDetailDto: {
      isSubmit: true, processStatus: true, submitRemark: '复核通过，同意按申报剔除。', processUserName: '赵审核' } },
    { guid: 's4', taskName: '工单审批', formCode: 'FaultApprove' },
  ] },
  faultDevice: { deviceTypeName: '自动监测设备', deviceBrand: '聚光科技', deviceCode: 'XH-AQM-01', deviceModel: 'AQMS-3000' },
  details: [
    { processStep: 'FaultProcess', processStepName: '现场维修', processUserName: '李处置', faultProcessType: 1,
      processSdtTime: '2026-12-04T09:30:00+08:00', processEdtTime: '2026-12-04T10:00:00+08:00',
      processTimeStr: '2026-12-04T10:00:00+08:00', submitRemark: '检查采样管路并处理。', isSubmit: true, processStatus: true },
    { processStepName: '运维单位复核', processUserName: '赵审核', processSdtTime: '2026-12-06T08:00:00+08:00',
      processEdtTime: '2026-12-06T09:00:00+08:00', processTimeStr: '2026-12-06T09:00:00+08:00',
      submitRemark: '复核通过。', isSubmit: true, processStatus: true, overRemark: '超时 2 小时' },
  ],
  attachments: [
    { fileName: '现场.jpg', typeCode: 'FaultProcess', download_status: 'success', content_type: 'image/jpeg', size_bytes: 2048 },
    { fileName: '回执.pdf', typeCode: 'FaultProcess', download_status: 'failed' },
  ],
}
const attachments = attachmentItems(detail.attachments, { urls: { 0: 'blob:photo' } })
const render = (data = detail, extra = {}) => renderSfc(fullView, {
  data, attachments, siteName: '兴化站', title: '兜底标题', ...extra,
}, { JiangsuWorkOrderAttachments: attachmentsComponent })

test('完整工单视图按平台详情页版式渲染：步骤条、工单信息、故障设备、步骤处理与日志表', async () => {
  const html = await render()
  assert.match(html, /<ol[^>]*aria-label="工单步骤"/)
  assert.match(html, /wor-wo-step-title">创建工单</)
  assert.match(html, /wor-wo-step-title">工单审批</)
  // 故障处理已处理（彩色）并带处理人与短日期；创建工单没有处置记录，灰显
  const items = html.split('wor-wo-step-item').slice(1)
  assert.equal(items.length, 4)
  assert.match(items[1], /^ is-done">/)
  assert.match(items[1], /wor-wo-step-sub">李处置</)
  assert.doesNotMatch(items[0], /^ is-done">/)
  assert.match(html, /wor-wo-maintitle">故障工单</)
  assert.match(html, /wor-wo-heading">工单信息</)
  for (const text of ['GD202612040001', '江苏省 - 泰州市 - 兴化站', '2026-12-04 08:10:00', '王建单',
    'NO 首检跨度异常，申请核验故障时段。', '处理中']) {
    assert.ok(html.includes(text), text)
  }
  // 工单标题只出现一次
  assert.equal(html.split('兴化站自动质控跨度不合格').length - 1, 1)
  assert.match(html, /wor-wo-heading">故障设备</)
  for (const text of ['自动监测设备', '聚光科技', 'XH-AQM-01', 'AQMS-3000', '故障现象', '首检跨度偏差 12%']) {
    assert.ok(html.includes(text), text)
  }
  assert.match(html, /wor-wo-heading">故障处理</)
  assert.match(html, /wor-wo-heading">工单审核</)
  for (const text of ['处理方式', '现场维修', '检查采样管路并处理。', '是否通过', '复核通过，同意按申报剔除。', '李处置', '赵审核']) {
    assert.ok(html.includes(text), text)
  }
  assert.match(html, /wor-wo-heading">日志表</)
  assert.match(html, /<th>序号<\/th><th>步骤<\/th><th>处理人<\/th><th>开始时间<\/th><th>结束时间<\/th><th>说明<\/th><th>处理状态<\/th><th>超时信息<\/th>/)
  assert.match(html, /<td>超时 2 小时<\/td>/)
  assert.match(html, /<td>2026-12-04 09:30:00<\/td>/)
})

test('附件按步骤挂在对应的处理章节里，图片用缩略图、其余按状态说明', async () => {
  const html = await render()
  const faultSection = html.slice(html.indexOf('wor-wo-heading">故障处理'), html.indexOf('wor-wo-heading">工单审核'))
  assert.match(faultSection, /attachment-thumb[^>]*title="现场.jpg"/)
  assert.match(faultSection, /<img[^>]*src="blob:photo"/)
  assert.match(faultSection, /回执.pdf（下载失败）/)
  const reviewSection = html.slice(html.indexOf('wor-wo-heading">工单审核'), html.indexOf('wor-wo-heading">日志表'))
  assert.doesNotMatch(reviewSection, /attachment-grid/)
})

test('清单与主表缺站点、标题时用调用方的兜底；空数据不报错', async () => {
  const html = await render({ order: { workingOrderCode: 'F1' } })
  assert.match(html, /wor-order-fact"><dt>站点<\/dt><dd>兴化站</)
  assert.match(html, /wor-order-fact"><dt>工单标题<\/dt><dd>兜底标题</)
  // 没有流程定义、故障设备与处置记录：只有工单信息一个分区，没有步骤条和日志表
  const body = html.replace(/<!--[\s\S]*?-->/g, '')
  assert.doesNotMatch(body, /wor-wo-step|wor-wo-table|故障设备/)
  assert.equal((body.match(/wor-wo-heading/g) || []).length, 1)
  const bare = await render({}, { attachments: [], siteName: '', title: '' })
  assert.equal(bare.replace(/<!--[\s\S]*?-->/g, ''), '<div class="wor-wo"></div>')
})
