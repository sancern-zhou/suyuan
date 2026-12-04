import { createApp, defineComponent, h, watch } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { installAccountStoreReset } from '@/auth/accountStoreReset.js'
import { discardLegacyConversationState } from '@/auth/accountSession.js'
import { useAuthStore } from '@/auth/authStore.js'
import { initializeAuthStore } from '@/auth/runtimeConfig.js'
import { agentAPI } from '@/services/reactApi.js'
import { registerVitePreloadRecovery } from '@/services/vitePreloadRecovery.js'
import { useAssistantFloatingStore } from '@/stores/assistantFloating.js'
import AssistantWidgetHost from './AssistantWidgetHost.vue'
import '@/styles/tokens.css'
import '@/styles/main.scss'
import '@/styles/components.scss'

registerVitePreloadRecovery()

// 运维平台浮球 widget 入口（frontend/guangdong/widget.html，仅 PROJECT=guangdong 构建）。
// 由网关注入的 frontend/public/guangdong/assistant-widget.js 以隐藏 iframe 加载：
//   1. 静默完成运维平台登录态换取（与主站同一套 operation 鉴权代码路径，同源共享
//      localStorage，会话/未读角标/后台委派状态完全延续）；
//   2. 把鉴权结果与面板开合通知宿主页面（宿主据此显示浮球 iframe、放大/缩小）；
//   3. 鉴权失败只上报 hide，绝不在 iframe 里发起任何页面跳转。
// iframe 内容与运维平台页面的样式、脚本完全隔离。
function reportToParent(type) {
  if (window.parent === window) return
  window.parent.postMessage({ type }, window.location.origin)
}

// widget 的路由只服务于组件内 useRoute()/route.meta 的读取（浮球可见性判定、
// pageContext 构造都依赖 router 上下文）。无名路由让 buildAssistantPageContext
// 返回 null，不会向助手发送宿主页面以外的上下文。
function createWidgetRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:pathMatch(.*)*', component: { render: () => null } }]
  })
}

async function bootstrap() {
  discardLegacyConversationState(window.localStorage)
  const app = createApp(defineComponent({
    setup() {
      const floating = useAssistantFloatingStore()
      // 面板开合同步宿主 iframe 尺寸：折叠态只容得下浮球，展开态放大到面板大小。
      watch(() => floating.open, open => {
        reportToParent(open ? 'suyuan-widget:expand' : 'suyuan-widget:collapse')
      })
      return () => h(AssistantWidgetHost)
    }
  }))
  const pinia = createPinia()
  installAccountStoreReset(pinia, () => { void agentAPI.cancel() })
  app.use(pinia)
  const authStore = useAuthStore(pinia)
  const router = createWidgetRouter()
  app.use(router)

  let authenticated = false
  try {
    await initializeAuthStore(authStore)
    await authStore.bootstrap()
    authenticated = authStore.isAuthenticated
  } catch {
    // 运维 cookie 失效 / 账号被白名单拦截 / 后端暂不可达：保持零痕迹
    authenticated = false
  }

  await router.isReady()
  document.documentElement.style.background = 'transparent'
  document.body.style.cssText = 'margin:0;background:transparent;overflow:hidden'
  app.mount('#app')
  reportToParent(authenticated ? 'suyuan-widget:show' : 'suyuan-widget:hide')
}

bootstrap()
