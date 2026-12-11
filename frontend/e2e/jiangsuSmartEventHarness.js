// 智能事件研判工作台详情面板的 e2e 挂载夹具：路由兜出来的 HTML 只留一行
// <script type="module" src="/e2e/jiangsuSmartEventHarness.js"></script>，挂载逻辑都放这里。
// 不在用例里内联 /node_modules/.vite/deps 的 vue 路径（依赖优化产物路径会变，页面会挂不出来），
// 也不写死组件名（组件改名后整页静默失败）。
//
// HTML 里可在模块脚本之前用经典 <script> 注入两个可选变量：
//   window.__SMART_EVENT_CODE__  打开该事件的详情（必填，事件编号）
//   window.__SMART_EVENT_ITEM__  队列行（状态、建议与可处置性）；缺省按待复核给一份
import { createApp, h, reactive } from 'vue'
import JiangsuSmartEventReviewPanel from '../src/components/management/JiangsuSmartEventReviewPanel.vue'

const code = window.__SMART_EVENT_CODE__ || 'EVT-2'
const props = reactive({
  eventId: code,
  item: window.__SMART_EVENT_ITEM__ || {
    kind: 'smart_event', subjectId: code, reviewId: `review_${code}`, title: '测试事件',
    site: '测试站点', stage: 'review', decision: 'approve',
    row: { status: '待复核', review_version: 1, updated_at: '2026-12-04T11:00:00', actions: {} },
  },
})
window.panelProps = props
window.panelApp = createApp({ render: () => h(JiangsuSmartEventReviewPanel, props) })
window.panelApp.mount('#app')
