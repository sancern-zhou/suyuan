import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import * as Vue from 'vue'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'
import { renderToString } from '@vue/server-renderer'

import { attachmentItems } from '../../services/jiangsuFaultWorkOrderView.js'

const read = file => fs.readFileSync(path.join(import.meta.dirname, file), 'utf8')

// 智能事件工作台左栏：关联到运维自建的故障单时完整展示该工单，并收起待派发工单。
// 完整视图组件用标记替身（它自己的渲染在 jiangsuFaultWorkOrderFullView.test.js 里测），
// 这里只验证左栏的选择逻辑：何时用完整视图、何时退回摘要、何时还显示待派发工单。
const fullViewMark = {
  props: { data: { type: Object, required: true }, attachments: { type: Array, default: () => [] }, siteName: { type: String, default: '' } },
  render() {
    return Vue.h('div', { 'data-full-view': '', 'data-attachments': this.attachments.map(item => `${item.name}:${item.status}`).join(',') },
      [Vue.h('b', this.data.wo?.orderTitle || '')])
  },
}
const nullComponent = { render: () => null }

function compilePanel() {
  const { descriptor } = parse(read('JiangsuSmartEventReviewPanel.vue'))
  const fetched = []
  const unmounted = []
  const setup = compileScript(descriptor, { id: 'smart-event-review-panel' }).content
    .replace(/^import[\s\S]*?from ['"][^'"]+['"];?\s*$/gm, '')
    .replace('export default', 'return')
  const api = {
    _defineComponent: Vue.defineComponent,
    computed: Vue.computed,
    ref: Vue.ref,
    onMounted: () => {},
    onBeforeUnmount: callback => { unmounted.push(callback) },
    watch: () => {},
    createPaneWidthPreference: () => ({ read: () => 440, write: () => {}, clamp: value => value, defaultWidth: 440 }),
    fmtDayClock: time => `T${time}`,
    toTime: value => (value ? new Date(value).getTime() : null),
    operationActionLabel: label => label,
    attachmentItems,
    WidthResizer: nullComponent,
    JiangsuSmartEventTimeline: nullComponent,
    JiangsuFaultWorkOrderFullView: fullViewMark,
    getJiangsuSmartEventWorkbench: async () => { throw new Error('not used') },
    fetchJiangsuSmartEventAppFaultOrderAttachmentUrl: async (eventId, code, index) => {
      fetched.push([eventId, code, index])
      return `blob:${code}:${index}`
    },
  }
  const component = new Function('Vue', ...Object.keys(api), setup)(Vue, ...Object.values(api))
  const { code, errors } = compileTemplate({
    source: descriptor.template.content, id: 'smart-event-review-panel-render', compilerOptions: { mode: 'function' },
  })
  assert.deepEqual(errors, [])
  const render = new Function('Vue', code)(Vue)
  return { component, render, fetched, unmounted }
}

async function renderPanel({ orders, draft, actions = { dispatch: true }, loadAttachments = false, collapsed = [] }) {
  const { component, render, fetched, unmounted } = compilePanel()
  const state = component.setup({ eventId: 'alarm:1', item: actions ? { row: { actions } } : null }, { expose: () => {}, emit: () => {} })
  state.detail.value = {
    event: {
      event_id: 'alarm:1', site_name: '丙站', site_id: '3048A', event_status: '待复核', ai_event_type: '疑似仪器故障',
      ai_data_impact: '无数据影响', app_fault_orders: orders, dispatch_draft: draft, operation_records: [],
    },
    review: null,
  }
  if (collapsed.length) state.collapsedOrders.value = new Set(collapsed)
  if (loadAttachments) await state.loadAppAttachments()
  const app = Vue.createSSRApp({
    components: { WidthResizer: nullComponent, JiangsuSmartEventTimeline: nullComponent, JiangsuFaultWorkOrderFullView: fullViewMark },
    setup: () => ({ ...state }),
    render,
  })
  const warnings = []
  app.config.warnHandler = message => warnings.push(message)
  const html = (await renderToString(app)).replace(/<!--[\s\S]*?-->/g, '')
  assert.deepEqual(warnings, [])
  return { html, state, fetched, unmounted }
}

const view = title => ({ built_at: '2026-12-27T09:00:00+08:00', data: {
  order: { workingOrderCode: 'FA1' }, wo: { workingOrderCode: 'FA1', orderTitle: title, orderStatusStr: '处理中' },
  details: [], workFlowInfo: { stepList: [] },
  attachments: [
    { fileName: '现场.jpg', download_status: 'success', size_bytes: 10 },
    { fileName: '回执.pdf', download_status: 'failed' },
    { fileName: '换机.jpg', download_status: 'success', size_bytes: 20 },
  ],
} })
const draft = { title: '丙站智能事件处置工单', description: '请现场核查', assignee: '运维处置人员', order_type_label: '疑似仪器故障' }

test('关联到未作废的故障单：左栏完整展示该工单，不再显示待派发工单', async () => {
  const { html } = await renderPanel({ orders: { FA1: { workingOrderCode: 'FA1', match: 'station_day_device', orderStatus: 'Doing', orderStatusStr: '处理中', view: view('CO 零点漂移') } }, draft })
  assert.match(html, /sep-heading">关联故障工单</)
  assert.match(html, /同站同设备匹配，包含次日工单/)
  assert.match(html, /sep-app-order"[^>]*data-order-code="FA1"/)
  assert.match(html, /<strong>FA1 · 处理中<\/strong>/)
  assert.match(html, /<span>收起<\/span>/)
  // 完整视图拿到的是回查落盘的那份数据
  assert.match(html, /data-full-view[ >]/)
  assert.match(html, /<b>CO 零点漂移<\/b>/)
  assert.doesNotMatch(html, /待派发工单|系统预填/)
  // 旧摘要不再与完整视图重复出现
  assert.doesNotMatch(html, /同站同日故障单/)
})

test('工单作废后恢复待派发工单；作废的工单仍可查看', async () => {
  const { html } = await renderPanel({ orders: { FA1: { workingOrderCode: 'FA1', orderStatus: 'Invalid', orderStatusStr: '已作废', view: view('CO 零点漂移') } }, draft })
  assert.match(html, /<strong>FA1 · 已作废<\/strong>/)
  assert.match(html, /data-full-view[ >]/)
  assert.match(html, /sep-heading">待派发工单</)
  assert.match(html, /丙站智能事件处置工单/)
})

test('没有完整视图时退回摘要；只要有关联的在办单就不显示待派发工单', async () => {
  const orders = {
    FA1: { workingOrderCode: 'FA1', match: 'station_day_device', orderStatus: 'Doing', orderTitle: 'CO 零点漂移', createTime: '2026-12-26 08:00:00',
      creator: '张三', forms: [{ operator: '李四', processed_at: '2026-12-26 09:00:00', process_type_label: '现场维修', remark: '已校准' }] },
    FA2: { workingOrderCode: 'FA2', orderStatus: 'Wait', orderTitle: '标气核查', view_error: 'RuntimeError', forms: [] },
  }
  const { html } = await renderPanel({ orders, draft })
  assert.doesNotMatch(html, /data-full-view/)
  assert.match(html, /CO 零点漂移 · T\d+ · 建单人 张三/)
  assert.match(html, /李四 2026-12-26 09:00:00 · 现场维修 · 已校准/)
  assert.match(html, /已建单，尚无已提交的故障处理表单/)
  assert.match(html, /完整工单获取失败，以上为摘要；请在运维平台核对/)
  assert.doesNotMatch(html, /待派发工单/)
})

test('队列行不给派单（后端 actions.dispatch=false）时不显示待派发工单', async () => {
  const { html } = await renderPanel({ orders: {}, draft, actions: { dispatch: false } })
  assert.doesNotMatch(html, /待派发工单/)
  assert.doesNotMatch(html, /关联故障工单|data-full-view/)
})

test('没有关联故障单时保持原样：显示待派发工单，不出现关联故障工单区块', async () => {
  const { html } = await renderPanel({ orders: {}, draft })
  assert.match(html, /sep-heading">待派发工单</)
  assert.match(html, /丙站智能事件处置工单/)
  assert.doesNotMatch(html, /关联故障工单|data-full-view/)
})

test('附件经附件接口取成对象地址，附件集合没变时不重复取；卸载时释放', async () => {
  const orders = { FA1: { workingOrderCode: 'FA1', match: 'station_day_device', orderStatus: 'Doing', view: view('CO 零点漂移') } }
  const { html, state, fetched, unmounted } = await renderPanel({ orders, draft, loadAttachments: true })
  // 只有下载成功的附件去取文件；失败的那个只在卡片上标出
  assert.deepEqual(fetched, [['alarm:1', 'FA1', 0], ['alarm:1', 'FA1', 2]])
  assert.match(html, /data-attachments="现场.jpg:success,回执.pdf:failed,换机.jpg:success"/)
  await state.loadAppAttachments()
  assert.equal(fetched.length, 2)
  // 工单新增一个附件：整单重新取
  state.detail.value.event.app_fault_orders.FA1.view.data.attachments.push({ fileName: '新增.jpg', download_status: 'success', size_bytes: 5 })
  await state.loadAppAttachments()
  assert.equal(fetched.length, 5)
  const revoked = []
  globalThis.URL.revokeObjectURL = url => revoked.push(url)
  assert.equal(unmounted.length, 1)
  unmounted[0]()
  // 卸载时释放当前持有的对象地址
  assert.deepEqual(revoked.sort(), ['blob:FA1:0', 'blob:FA1:2', 'blob:FA1:3'])
  assert.deepEqual(state.appAttachmentUrls.value, {})
})

test('单号可折叠完整视图', async () => {
  const orders = { FA1: { workingOrderCode: 'FA1', match: 'station_day_device', orderStatus: 'Doing', orderStatusStr: '处理中', view: view('CO 零点漂移') } }
  const { html, state } = await renderPanel({ orders, draft, collapsed: ['FA1'] })
  assert.doesNotMatch(html, /data-full-view/)
  assert.match(html, /<span>展开<\/span>/)
  assert.match(html, /aria-expanded="false"/)
  state.toggleOrder('FA1')
  assert.deepEqual([...state.collapsedOrders.value], [])
  state.toggleOrder('FA1')
  assert.deepEqual([...state.collapsedOrders.value], ['FA1'])
})


test('异设备或待核对的工单不拦截派单', async () => {
  for (const link of [{ match: 'device_mismatch' }, { match: 'device_unknown' },
    { match: 'station_day_device', fault_relation: '不同故障' }]) {
    const { html } = await renderPanel({ orders: { F1: { ...link, workingOrderCode: 'F1', orderStatus: 'Doing' } }, draft })
    assert.match(html, /未关联/)
    assert.match(html, /待派发工单/)
  }
})
