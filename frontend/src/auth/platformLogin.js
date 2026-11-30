// 同源平台（如 /AI/ 之外的噪声平台）登录页地址。
// 未登录/平台 token 失效时直接跳回平台登录，而不是展示溯源自带登录页。
// 由项目清单 frontend.platform_login_url 或 VITE_PLATFORM_LOGIN_URL 配置；
// 未配置时返回空串，保持原有登录页行为。
import { projectConfig } from '../config/projectConfig.js'


export function resolvePlatformLoginUrl(raw) {
  const value = String(raw ?? '').trim()
  if (!value) return ''
  const base = typeof window !== 'undefined' && window.location?.href
    ? window.location.href
    : 'http://localhost/'
  try {
    return new URL(value, base).href
  } catch {
    return ''
  }
}


export function platformLoginUrl() {
  // 优先项目清单 frontend.platform_login_url，其次构建期环境变量。
  const configured = projectConfig?.platformLoginUrl
  if (configured) return resolvePlatformLoginUrl(configured)
  const raw = import.meta.env?.VITE_PLATFORM_LOGIN_URL
  return resolvePlatformLoginUrl(raw)
}


// 判断跳转目标是否等于当前应用根，避免独立部署（如直连 5174）时
// 跳到自身导致无限重定向。
export function isSelfRoot(url) {
  if (!url || typeof window === 'undefined' || !window.location) return false
  try {
    const target = new URL(url)
    const here = window.location
    if (target.origin !== here.origin) return false
    const normalize = path => path.replace(/\/+$/, '') || '/'
    return normalize(target.pathname) === normalize(here.pathname)
  } catch {
    return false
  }
}


export function platformLoginTarget() {
  const url = platformLoginUrl()
  if (!url || isSelfRoot(url)) return ''
  return url
}


// 未登录时统一出口：配置了平台登录页就跳平台，否则回退到内建 /login 路由。
export function goToLogin(router, fallbackPath = '/login') {
  const url = platformLoginTarget()
  if (url && typeof window !== 'undefined' && typeof window.location?.assign === 'function') {
    window.location.assign(url)
    return
  }
  void router?.replace?.(fallbackPath)
}
