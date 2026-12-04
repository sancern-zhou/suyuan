<template>
  <div v-if="floating.enabled" class="assistant-widget-host">
    <Transition name="assistant-panel">
      <div v-if="floating.open" class="floating-window">
        <AssistantFloatingPanel @close="floating.closePanel()" @open-workspace="openWorkspace" />
      </div>
    </Transition>
    <button
      v-if="!floating.open"
      type="button"
      class="assistant-ball"
      :class="{ running: floating.state?.isAnalyzing }"
      :title="ballTitle"
      :aria-label="ballTitle"
      @click="floating.openPanel()"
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
//   1. 浮球固定在 iframe 右下角（iframe 由宿主加载脚本定位在页面右下角），不支持拖动；
//   2. "展开主工作区"改为新标签页打开主站 /suyuan/ 对应页面，不打断运维平台操作；
//   3. 面板开合尺寸变化由 widget-entry.js 上报宿主加载脚本处理。
// 聊天面板复用共享 AssistantFloatingPanel，会话数据走共享浮球 store，与主站完全一致。
import { onBeforeUnmount, onMounted, watch } from 'vue'
import { MessageCircle } from 'lucide-vue-next'
import { useAssistantFloatingStore } from '@/stores/assistantFloating.js'
import AssistantFloatingPanel from '@/components/assistantFloating/AssistantFloatingPanel.vue'

// 助手是面向环境监测分析和运维管理的智能体，不使用可配置人设名。
const assistantName = '智能体'
const ballTitle = `打开${assistantName}`
const floating = useAssistantFloatingStore()
watch(() => floating.visible, value => { if (!value) floating.closePanel() })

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
onMounted(() => { window.addEventListener('keydown', handleKeydown) })
onBeforeUnmount(() => { window.removeEventListener('keydown', handleKeydown) })
</script>

<style scoped>
.assistant-widget-host { position: fixed; inset: 0; z-index: 800; pointer-events: none; }
.floating-window { pointer-events: auto; position: fixed; right: 24px; top: 24px; bottom: 24px; width: min(430px, calc(100vw - 32px)); border: 1px solid var(--border-color, #dfe7ef); border-radius: 14px; box-shadow: 0 16px 50px #18334b2b; overflow: hidden; background: white; }
.assistant-ball { pointer-events: auto; position: fixed; right: 12px; bottom: 14px; width: 62px; height: 62px; border: 0; border-radius: 50%; background: linear-gradient(145deg, #347ecc, #2363a7); color: white; cursor: pointer; box-shadow: 0 5px 20px #1a578d45; display: flex; align-items: center; justify-content: center; flex-direction: column; gap: 1px; user-select: none; transition: box-shadow .18s; }
.assistant-ball:hover { box-shadow: 0 7px 25px #1a578d66; } .assistant-ball.running { background: linear-gradient(145deg, #248f9e, #236b96); }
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
