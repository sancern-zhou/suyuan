import { createApp, h } from 'vue'
import { createPinia } from 'pinia'
import WorkbenchFrame from '../src/components/workbench/WorkbenchFrame.vue'
import { getWorkbench } from '../src/components/workbench/workbenchRegistry.js'
import JiangsuSmartEventCenterPanel from '../src/components/management/JiangsuSmartEventCenterPanel.vue'
import JiangsuWorkOrderReviewCenterPanel from '../src/components/management/JiangsuWorkOrderReviewCenterPanel.vue'
import { WORK_ORDER_REVIEW_COMMANDS } from '../src/services/jiangsuWorkOrderReviewWorkspace.js'
// 引入即注册江苏的两个场景包，与 main.js 的接入方式一致
import '../src/workbenchEntries.js'

// 江苏工作台端到端夹具，接口由用例模拟（见 jiangsu-workbench.spec.mjs）：
//   data-workbench         挂载该工作台的外壳
//   data-panel + data-code 不经工作台，直接挂载现有的详情面板（对照入口）
const root = document.querySelector('#app')
const openCode = root.dataset.code

createApp({
  render: () => {
    if (root.dataset.workbench) {
      return h(WorkbenchFrame, {
        definition: getWorkbench(root.dataset.workbench),
        initialSubjectId: root.dataset.subject || ''
      })
    }
    if (root.dataset.panel === 'work-order') {
      return h(JiangsuWorkOrderReviewCenterPanel, {
        workspaceCommand: { type: WORK_ORDER_REVIEW_COMMANDS.OPEN, working_order_code: openCode },
        listReturnCloses: true
      })
    }
    return h(JiangsuSmartEventCenterPanel, { workspaceCommand: { type: 'open_event_detail', event_id: openCode } })
  }
}).use(createPinia()).mount('#app')
