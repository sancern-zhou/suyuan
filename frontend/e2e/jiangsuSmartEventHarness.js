// 智能事件中心面板的 e2e 挂载夹具：路由兜出来的 HTML 只留一行
// <script type="module" src="/e2e/jiangsuSmartEventHarness.js"></script>，挂载逻辑都放这里。
// 不在用例里内联 /node_modules/.vite/deps 的 vue 路径（依赖优化产物路径会变，页面会挂不出来），
// 也不写死组件名（组件改名后整页静默失败）。全局样式一并引入，按钮与版面和线上一致。
//
// HTML 里可在模块脚本之前用经典 <script> 注入两个可选变量：
//   window.__SMART_EVENT_CODE__    直接打开该事件详情（默认留空停在列表）
//   window.__SMART_EVENT_REVIEW__  作为 review-context 传入（工作台的审核结果，含核验项与数据处置）
import { createApp, h, reactive } from 'vue'
import '../src/styles/tokens.css'
import '../src/styles/main.scss'
import '../src/styles/components.scss'
import JiangsuSmartEventCenterPanel from '../src/components/management/JiangsuSmartEventCenterPanel.vue'

const code = window.__SMART_EVENT_CODE__ || ''
const props = reactive({
  workspaceCommand: code ? { type: 'open_event_detail', event_id: code } : null,
  reviewContext: window.__SMART_EVENT_REVIEW__ || null,
})
window.panelProps = props
window.panelApp = createApp({ render: () => h(JiangsuSmartEventCenterPanel, props) })
window.panelApp.mount('#app')
