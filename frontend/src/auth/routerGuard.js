import { platformLoginTarget } from './platformLogin.js'


export function safeRedirect(value, fallback = '/') {
  if (typeof value !== 'string') return fallback
  if (!value.startsWith('/') || value.startsWith('//') || value.startsWith('/\\')) {
    return fallback
  }
  return value
}


function leaveForPlatformLogin(url) {
  if (!url) return false
  if (typeof window !== 'undefined' && typeof window.location?.assign === 'function') {
    window.location.assign(url)
  }
  return false
}


export function createAuthGuard(authStore, { platformLogin } = {}) {
  const platformUrl = platformLogin === undefined ? platformLoginTarget() : platformLogin
  return async to => {
    if (!authStore.initialized) {
      try {
        await authStore.bootstrap()
      } catch {
        // The store clears an invalid persisted session before returning here.
      }
    }

    if (to.path === '/login') {
      if (authStore.isAuthenticated) return safeRedirect(to.query?.redirect)
      // 配置了平台登录页时，直接跳平台登录，内建登录页永不出现。
      if (platformUrl) return leaveForPlatformLogin(platformUrl)
      return true
    }

    // 外部平台免登录入口：票据交换后自行写入会话，不能被重定向到登录页。
    if (to.meta?.public) return true

    // 部署级直连：未登录但 URL 携带 access_token 时放行标记了
    // allowDashboardToken 的页面，真实校验在后端
    // （dashboard_api_prefix + dashboard_access_token），
    // 无令牌的 API 请求会 401。
    if (!authStore.isAuthenticated && to.meta?.allowDashboardToken && to.query?.access_token) {
      return true
    }

    // 开发阶段页面（数据大屏/现场巡查快报）：仅超级管理员可见；
    // 墙屏令牌直连不受此限（后端令牌校验把关）。
    if (to.meta?.adminOnly && authStore.isAuthenticated) {
      const user = authStore.user
      const isAdmin =
        user?.isAdmin === true ||
        user?.admin === true ||
        (Array.isArray(user?.roleCodes) && user.roleCodes.includes('SUYUAN_ADMIN'))
      if (!isAdmin) return { path: '/' }
    }

    if (authStore.isAuthenticated) return true

    // 配置了平台登录页时，直接跳回平台登录（溯源不展示自己的登录页）。
    if (platformUrl) return leaveForPlatformLogin(platformUrl)

    return {
      path: '/login',
      query: { redirect: safeRedirect(to.fullPath) }
    }
  }
}


export function installAuthGuard(router, authStore) {
  router.beforeEach(createAuthGuard(authStore))
}
