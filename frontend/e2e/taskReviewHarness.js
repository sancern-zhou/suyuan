import { createApp, h, provide, ref } from 'vue'
import { createPinia } from 'pinia'
import TaskSchedulerCenter from '../src/components/coordinator/TaskSchedulerCenter.vue'
import TaskReviewPanel from '../src/components/reviews/TaskReviewPanel.vue'
import { OPEN_FAULT_WORK_ORDER_WORKBENCH } from '../src/services/jiangsuWorkOrderReviewWorkspace.js'

const root = document.querySelector('#app')
createApp({
  setup() {
    const workOrder = ref('')
    if (root.dataset.jiangsu === 'true') {
      provide(OPEN_FAULT_WORK_ORDER_WORKBENCH, { available: ref(true), open: code => { workOrder.value = code } })
    }
    return () => root.dataset.scheduler === 'true'
      ? h(TaskSchedulerCenter)
      : h('div', [h(TaskReviewPanel, { reviewId: 'review_123' }), workOrder.value && h('p', `已打开工单 ${workOrder.value}`)])
  }
}).use(createPinia()).mount(root)
