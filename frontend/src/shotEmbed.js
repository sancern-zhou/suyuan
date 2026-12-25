import { createApp, h, nextTick, shallowRef } from 'vue'
import JiangsuSmartEventPush from './components/management/JiangsuSmartEventPush.vue'

// 仅供微信截图使用。禁止加载工作台浮窗、媒体和交互控件。
const payload = shallowRef(null)
createApp({
  setup: () => () => payload.value ? h(JiangsuSmartEventPush, payload.value) : null,
}).mount('#app')
document.body.style.cssText = 'margin:0;background:#fff;color:#333;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei","Helvetica Neue",Helvetica,Arial,sans-serif'
window.renderSuyuanShot = async value => {
  payload.value = value
  await nextTick()
  await document.fonts.ready
  await new Promise(resolve => requestAnimationFrame(() => resolve(true)))
}
window.suyuanShotReady = true
