<template>
  <div v-if="floating.enabled" class="assistant-widget-host">
    <Transition name="assistant-panel">
      <div v-if="floating.open" class="floating-window">
        <AssistantFloatingPanel @close="floating.closePanel()" @open-workspace="openWorkspace" />
      </div>
    </Transition>
    <button
      v-if="!floating.open"
      ref="ballRef"
      type="button"
      class="assistant-ball"
      :class="{ running: floating.state?.isAnalyzing, dragging }"
      :style="ballStyle"
      :title="ballTitle"
      :aria-label="ballTitle"
      @pointerdown="startDrag"
      @click="handleClick"
    >
      <MessageCircle :size="27" aria-hidden="true" />
      <span v-if="floating.unread" class="ball-badge">{{ floating.unread > 99 ? '99+' : floating.unread }}</span>
      <span v-else-if="floating.notificationUnread" class="notification-dot"></span>
      <span class="ball-label">{{ assistantName }}</span>
    </button>
  </div>
</template>

<script setup>
// 运维平台浮球宿主：改编自共享组件 AssistantFloatingHost（frontend/src/components/
// assistantFloating/，共享层保持零改动）。widget iframe 里的差异点：
//   1. 浮球支持拖动：iframe 折叠态只有 90×90，拖出边界后指针事件无法进入 iframe，
//      因此 pointerdown 先请宿主加载脚本把 iframe 临时铺满视口（透明），随后在
//      整个视口范围内拖拽，松手回传落点让宿主缩回并持久化位置；
//   2. "展开主工作区"改为新标签页打开主站 /suyuan/ 对应页面，不打断运维平台操作；
//   3. 面板开合尺寸变化由 widget-entry.js 上报宿主加载脚本处理。
// 聊天面板复用共享 AssistantFloatingPanel，会话数据走共享浮球 store，与主站完全一致。
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { MessageCircle } from 'lucide-vue-next'
import { useAssistantFloatingStore } from '@/stores/assistantFloating.js'
import AssistantFloatingPanel from '@/components/assistantFloating/AssistantFloatingPanel.vue'

// 助手是面向环境监测分析和运维管理的智能体，不使用可配置人设名。
const assistantName = '智能体'
const ballTitle = `打开${assistantName}（可拖动）`
const BALL_SIZE = 62
// 折叠 iframe 内球相对右下角的固定偏移（与加载脚本 BALL_INSET 保持一致）。
const COLLAPSED_INSET = { x: 12, y: 14 }
const floating = useAssistantFloatingStore()
const ballRef = ref(null)
const position = ref({ ...COLLAPSED_INSET })
const dragging = ref(false)
const ballStyle = computed(() => ({ right: `${position.value.x}px`, bottom: `${position.value.y}px` }))
let drag = null
let ackTimer = null
let suppressClick = false

watch(() => floating.visible, value => { if (!value) floating.closePanel() })

function post(type, payload) {
  if (window.parent === window) return
  window.parent.postMessage({ type, ...(payload || {}) }, window.location.origin)
}

function handleClick() {
  if (suppressClick) { suppressClick = false; return }
  floating.openPanel()
}

// 宿主视口尺寸基准：拖动期间 iframe 已铺满宿主视口（原点 0,0），统一以父窗口
// 为准——消息到达 iframe 时其自身 innerWidth 可能尚未完成布局更新。
function hostViewport() {
  const win = window.parent !== window ? window.parent : window
  return { width: win.innerWidth, height: win.innerHeight }
}

// 按视口坐标定位球：right/bottom 语义与共享浮球一致（视口右/下边距）。
function ballPositionFor(viewportX, viewportY) {
  const { width, height } = hostViewport()
  const left = viewportX - drag.offsetX
  const top = viewportY - drag.offsetY
  return {
    x: Math.round(Math.max(8, Math.min(width - BALL_SIZE - 8, width - left - BALL_SIZE))),
    y: Math.round(Math.max(8, Math.min(height - BALL_SIZE - 8, height - top - BALL_SIZE)))
  }
}

function startDrag(event) {
  if (event.button !== 0) return
  // 直接打开 widget.html（无宿主）时没有铺满视口的能力，不启用拖动。
  if (window.parent === window) return
  const rect = event.currentTarget.getBoundingClientRect()
  // 折叠态 iframe 位于视口右下角：pointerdown 的 clientX/clientY 是 iframe
  // 局部坐标，必须叠加 iframe 当时在宿主视口中的位置才能换算成视口坐标
  // （frameElement 同源可取；取不到时按原点 0 处理）。
  const frameRect = typeof window.frameElement?.getBoundingClientRect === 'function'
    ? window.frameElement.getBoundingClientRect()
    : null
  drag = {
    offsetX: event.clientX - rect.left,
    offsetY: event.clientY - rect.top,
    clientX: event.clientX,
    clientY: event.clientY,
    frameLeft: frameRect?.left || 0,
    frameTop: frameRect?.top || 0,
    active: false,
    moved: false
  }
  try { event.currentTarget.setPointerCapture(event.pointerId) } catch { /* 捕获失败不影响点击 */ }
  ackTimer = setTimeout(cancelPendingDrag, 800)
  window.addEventListener('pointerup', settlePendingDrag, { once: true })
  post('suyuan-widget:drag-begin')
}

function cancelPendingDrag() {
  clearTimeout(ackTimer)
  ackTimer = null
  drag = null
}

// ack 未到达就松手（极快点击等）：通知宿主恢复折叠态，避免透明全屏 iframe
// 残留（不带坐标 = 不改动已存位置）。
function settlePendingDrag() {
  if (!drag || drag.active) return
  clearTimeout(ackTimer)
  ackTimer = null
  drag = null
  post('suyuan-widget:drag-end')
}

function onMessage(event) {
  if (event.origin !== window.location.origin) return
  if (event.data?.type !== 'suyuan-widget:drag-begin-ack') return
  if (!drag || drag.active) return
  clearTimeout(ackTimer)
  ackTimer = null
  drag.active = true
  dragging.value = true
  // ack 到达时 iframe 已铺满视口：指针视口坐标 = 折叠时 iframe 原点 + 局部坐标。
  position.value = ballPositionFor(drag.frameLeft + drag.clientX, drag.frameTop + drag.clientY)
  window.addEventListener('pointermove', onDragMove)
  window.addEventListener('pointerup', stopDrag)
  window.addEventListener('pointercancel', stopDrag)
}

function onDragMove(event) {
  if (!drag?.active) return
  if (!drag.moved && Math.hypot(event.clientX - drag.clientX, event.clientY - drag.clientY) < 4) return
  drag.moved = true
  drag.clientX = event.clientX
  drag.clientY = event.clientY
  // 铺满后 iframe 原点在视口 (0,0)，指针事件坐标即视口坐标。
  position.value = ballPositionFor(event.clientX, event.clientY)
}

function stopDrag() {
  window.removeEventListener('pointermove', onDragMove)
  window.removeEventListener('pointerup', stopDrag)
  window.removeEventListener('pointercancel', stopDrag)
  const current = drag
  drag = null
  dragging.value = false
  if (current?.active && current.moved) {
    // 回传球在视口中的 right/bottom，宿主据此把折叠 iframe 放到落点并持久化。
    post('suyuan-widget:drag-end', { x: position.value.x, y: position.value.y })
    suppressClick = true
  } else {
    // 单击（未移动）：只通知宿主恢复折叠态（不带坐标），不改动已存位置。
    post('suyuan-widget:drag-end')
  }
  position.value = { ...COLLAPSED_INSET }
}

function openWorkspace(sessionId, attachment = null) {
  floating.closePanel()
  const base = import.meta.env.BASE_URL || '/'
  const query = attachment
    ? `?workspace=full&preview_resource=${encodeURIComponent(attachment.resourceId)}`
    : '?workspace=full'
  const url = sessionId
    ? `${base}session/${encodeURIComponent(sessionId)}${query}`
    : `${base}?assistant=1&workspace=full`
  window.open(url, '_blank')
}
function handleKeydown(event) {
  if (event.key === 'Escape' && floating.open) floating.closePanel()
}
onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
  window.addEventListener('message', onMessage)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', handleKeydown)
  window.removeEventListener('message', onMessage)
  window.removeEventListener('pointermove', onDragMove)
  window.removeEventListener('pointerup', stopDrag)
  window.removeEventListener('pointercancel', stopDrag)
  window.removeEventListener('pointerup', settlePendingDrag)
  clearTimeout(ackTimer)
})
</script>

<style scoped>
.assistant-widget-host { position: fixed; inset: 0; z-index: 800; pointer-events: none; }
.floating-window { pointer-events: auto; position: fixed; right: 24px; top: 24px; bottom: 24px; width: min(430px, calc(100vw - 32px)); border: 1px solid var(--border-color, #dfe7ef); border-radius: 14px; box-shadow: 0 16px 50px #18334b2b; overflow: hidden; background: white; }
.assistant-ball { pointer-events: auto; position: fixed; width: 62px; height: 62px; border: 0; border-radius: 50%; background: linear-gradient(145deg, #347ecc, #2363a7); color: white; cursor: grab; box-shadow: 0 5px 20px #1a578d45; display: flex; align-items: center; justify-content: center; flex-direction: column; gap: 1px; touch-action: none; user-select: none; transition: box-shadow .18s; }
.assistant-ball:hover { box-shadow: 0 7px 25px #1a578d66; } .assistant-ball.dragging { cursor: grabbing; transition: none; } .assistant-ball.running { background: linear-gradient(145deg, #248f9e, #236b96); }
.ball-label { font-size: 11px; line-height: 1; } .ball-badge { position: absolute; top: -4px; right: -5px; min-width: 20px; height: 20px; box-sizing: border-box; border: 2px solid white; background: #e45555; border-radius: 11px; padding: 0 4px; font-size: 10px; line-height: 16px; } .notification-dot { position: absolute; width: 11px; height: 11px; border-radius: 50%; border: 2px solid white; background: #e45555; top: 1px; right: 2px; }
.assistant-panel-enter-active, .assistant-panel-leave-active { transition: opacity .18s, transform .18s; } .assistant-panel-enter-from, .assistant-panel-leave-to { opacity: 0; transform: translateX(18px); }
@media (max-width: 600px) { .floating-window { inset: 8px; width: auto; border-radius: 10px; } }
</style>

<!-- 非 scoped：穿透到共享子组件内部的 widget 专属适配。
     .assistant-widget-host 只在 widget 入口存在，不影响主站浮窗。 -->
<style>
/* 空会话欢迎区的 hero 入口胶囊按全屏新对话页设计（padding 12px 32px、不换行，
   四枚约 514px 宽），在 ~430px 浮窗里横向溢出、胶囊被裁切并带出横向滚动条。
   收敛为紧凑可换行胶囊：单行可容纳四枚，更长入口名时自动换行居中。 */
.assistant-widget-host .assistant-entry-switch--hero {
  flex-wrap: wrap;
  justify-content: center;
  max-width: 100%;
  row-gap: 8px;
}
.assistant-widget-host .assistant-entry-switch--hero .entry-pill {
  padding: 10px 18px;
  font-size: 14px;
  line-height: 20px;
}
/* 任何残余横向溢出不再产生滚动条（消息列表是 overflow-y:auto 容器，
   overflow-x 未显式设置时按规范计算为 auto）。 */
.assistant-widget-host .react-message-list {
  overflow-x: hidden;
}
/* InputBox 的 max-width:768px 移动端断点在 iframe 视口内会激活，把输入框
   底部排成竖向；浮窗面板自身的桌面覆盖样式不含 flex-direction，这里恢复
   横排（+ 在左，麦克风/发送在右），与主站浮窗一致。 */
.assistant-widget-host .input-area .input-footer {
  flex-direction: row;
  align-items: flex-end;
  gap: 8px;
}
.assistant-widget-host .input-area .action-group {
  width: auto;
  justify-content: flex-end;
}
</style>
