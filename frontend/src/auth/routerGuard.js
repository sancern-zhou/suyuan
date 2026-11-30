import { ENTRY_DES_KEYS, ENTRY_OAUTH_KEYS, ENTRY_TOKEN_KEYS } from './entryToken.js'


export function safeRedirect(value, fallback = '/') {
  if (typeof value !== 'string') return fallback
  if (!value.startsWith('/') || value.startsWith('//') || value.startsWith('/\\')) {
    return fallback
  }
  return value
}


// 入口 token / OAuth 授权码只服务于首次握手；跳转登录页等重定向目标里不携带，
// 避免失效凭证残留在地址栏与跳转链中。
export function queryWithoutEntryCredentials(query = {}) {
  const cleaned = { ...query }
  const sensitiveKeys = [...ENTRY_TOKEN_KEYS, ...ENTRY_OAUTH_KEYS, ...ENTRY_DES_KEYS]
  let changed = false
  for (const key of sensitiveKeys) {
    if (key in cleaned) {
      delete cleaned[key]
      changed = true
    }
  }
  return changed ? cleaned : null
}


export function fullPathWithoutEntryToken(to) {
  const query = { ...(to?.query || {}) }
  const sensitiveKeys = [...ENTRY_TOKEN_KEYS, ...ENTRY_OAUTH_KEYS, ...ENTRY_DES_KEYS]
  const hasEntryCredential = sensitiveKeys.some(key => key in query)
  if (!hasEntryCredential) return to?.fullPath || to?.path || '/'
  for (const key of sensitiveKeys) delete query[key]
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(query)) {
    if (value === null || value === undefined) continue
    for (const item of Array.isArray(value) ? value : [value]) {
      search.append(key, String(item))
    }
  }
  const queryString = search.toString()
  return `${to?.path || '/'}${queryString ? `?${queryString}` : ''}`
}


export function createAuthGuard(authStore, { onOperationLoginRequired = null } = {}) {
  return async to => {
    if (to.path === '/access-denied') return true
    if (!authStore.initialized) {
      try {
        await authStore.bootstrap()
      } catch {
        // The store clears an invalid persisted session before returning here.
      }
    }

    // Accounts denied by the unit whitelist must land on the notice page
    // instead of bouncing back to the ops-platform login forever.
    if (authStore.accessDenied) {
      return { path: '/access-denied' }
    }

    if (to.path === '/login') {
      if (authStore.isAuthenticated) return safeRedirect(to.query?.redirect)
      if (authStore.authMode === 'operation' && onOperationLoginRequired) {
        onOperationLoginRequired()
        return false
      }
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

    // 开发阶段页面（实时地图/现场巡查快报）：仅超级管理员可见；
    // 数据大屏已开放给全部登录用户，不再做 adminOnly 限制；
    // 墙屏令牌直连不受此限（后端令牌校验把关）。
    if (to.meta?.adminOnly && authStore.isAuthenticated) {
      const user = authStore.user
      const isAdmin =
        user?.isAdmin === true ||
        user?.admin === true ||
        (Array.isArray(user?.roleCodes) && user.roleCodes.includes('SUYUAN_ADMIN'))
      if (!isAdmin) return { path: '/' }
    }

    if (authStore.isAuthenticated) {
      // 入口 token/授权码已消费：通过一次 replace 导航让地址栏与路由状态
      // 同步收敛（仅 history.replaceState 会让 vue-router 后续找回旧 query）
      const cleanedQuery = queryWithoutEntryCredentials(to.query || {})
      if (cleanedQuery) {
        return { path: to.path, query: cleanedQuery, hash: to.hash || '', replace: true }
      }
      return true
    }
    if (authStore.authMode === 'operation' && onOperationLoginRequired) {
      onOperationLoginRequired()
      return false
    }
    return {
      path: '/login',
      query: { redirect: safeRedirect(fullPathWithoutEntryToken(to)) }
    }
  }
}


export function installAuthGuard(router, authStore, options = {}) {
  router.beforeEach(createAuthGuard(authStore, options))
}
