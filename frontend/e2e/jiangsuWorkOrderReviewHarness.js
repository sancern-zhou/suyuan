// 故障工单审核面板的 e2e 夹具：以对话右侧 tab 的方式（showListActions: false）挂载审核面板，
// 接口由用例通过路由模拟。页面只需一个 #app、一个全局工单号和一行 import。
//
// 挂载逻辑放在这个由 Vite 转换的真实模块里：以前各用例的页面内联脚本直接写组件路径并引
// /node_modules/.vite/deps 下的 vue.js，组件改名后整页挂不出来（用例全挂），依赖优化产物的路径也会变。
import { createApp, h, reactive } from 'vue'
import Panel from '../src/components/management/JiangsuWorkOrderReviewCenterPanel.vue'
import '../src/styles/tokens.css'

const props = reactive({
  workspaceCommand: { type: 'open_work_order_review', working_order_code: window.__WORK_ORDER_CODE__ },
  showListActions: false,
})
window.panelProps = props
window.panelApp = createApp({ render: () => h(Panel, props) })
window.panelApp.mount('#app')
