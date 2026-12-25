import { createApp, ref, h } from 'vue'
import JiangsuSmartEventTimeline from './components/management/JiangsuSmartEventTimeline.vue'
import './styles/tokens.css'
import './styles/main.scss'

// 推送告警的截图页：只接收数据（事件、审核记录、证据包），渲染与工作台同一套时间线组件；
// 由后端 worker 用无头 Chrome 打开，调用 window.renderSuyuanShot(payload) 后截取事件带与时序图。
const payload = ref(null)
window.renderSuyuanShot = value => { payload.value = value }
createApp({
  setup: () => () => (payload.value
    ? h('div', { class: 'shot-host' }, [
      h(JiangsuSmartEventTimeline, {
        event: payload.value.event,
        review: payload.value.review || null,
        evidencePackage: payload.value.evidencePackage || null,
      }),
    ])
    : h('p', '正在准备截图…')),
}).mount('#app')
document.body.style.cssText = 'margin:0;padding:10px;box-sizing:border-box;background:#fff;width:1200px'
window.suyuanShotReady = true
