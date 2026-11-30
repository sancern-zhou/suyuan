import { setAccountIdentity } from './accountSession.js'

export const AUTH_STORAGE_KEYS = Object.freeze({
  token: 'Access-Token',
  sysCode: 'Access-Sys-Code',
  user: 'Access-User'
})


// 同源部署的噪声平台（/AI/ 之前的那层应用）把登录态写在这些键里。
// 溯源复用它的 token，避免二次登录、也不依赖 SSO 密钥。
export const PLATFORM_STORAGE_KEYS = Object.freeze({
  token: 'pro__Access-Token',
  sysCode: 'pro__Access-Sys-Code'
})


function platformValue(raw) {
  const text = String(raw ?? '').trim()
  if (!text) return ''
  try {
    const parsed = JSON.parse(text)
    if (parsed && typeof parsed === 'object') {
      return String(parsed.value ?? parsed.Value ?? '').trim()
    }
  } catch {
    // 非 JSON：部分部署直接存明文。
  }
  return text
}


export function readPlatformSession(storage, keys = PLATFORM_STORAGE_KEYS) {
  if (!storage) return { token: '', sysCode: '' }
  return {
    token: platformValue(storage.getItem(keys.token)),
    sysCode: platformValue(storage.getItem(keys.sysCode))
  }
}


// 平台实际把 pro__* 登录态写进哪个 Storage 取决于运行期配置
// （storageOptions.storage 由 platform.sessionType||"session" 决定）。
// 本机部署 sessionType 缺省 => sessionStorage；仅 UI 偏好等也落在 sessionStorage。
// 依次尝试各 Storage，取首个非空 token，兼容 session/local 两种部署。
export function readPlatformSessionFrom(storages, keys = PLATFORM_STORAGE_KEYS) {
  let sysCode = ''
  const list = Array.isArray(storages) ? storages : [storages]
  for (const storage of list) {
    if (!storage) continue
    const session = readPlatformSession(storage, keys)
    if (session.sysCode && !sysCode) sysCode = session.sysCode
    if (session.token) return { token: session.token, sysCode: session.sysCode || sysCode }
  }
  return { token: '', sysCode }
}


export function createAuthStorage(storage) {
  return {
    readSession() {
      let user = null
      try {
        const raw = storage.getItem(AUTH_STORAGE_KEYS.user)
        user = raw ? JSON.parse(raw) : null
      } catch {
        user = null
      }
      return {
        token: storage.getItem(AUTH_STORAGE_KEYS.token) || '',
        sysCode: storage.getItem(AUTH_STORAGE_KEYS.sysCode) || '',
        user
      }
    },

    writeSession({ token, sysCode, user }) {
      if (token) storage.setItem(AUTH_STORAGE_KEYS.token, token)
      else storage.removeItem(AUTH_STORAGE_KEYS.token)
      if (sysCode) storage.setItem(AUTH_STORAGE_KEYS.sysCode, sysCode)
      else storage.removeItem(AUTH_STORAGE_KEYS.sysCode)
      if (user) storage.setItem(AUTH_STORAGE_KEYS.user, JSON.stringify(user))
      else storage.removeItem(AUTH_STORAGE_KEYS.user)
      setAccountIdentity(user, sysCode)
    },

    clear() {
      Object.values(AUTH_STORAGE_KEYS).forEach(key => storage.removeItem(key))
      setAccountIdentity(null)
    }
  }
}


export function browserAuthStorage() {
  return createAuthStorage(window.localStorage)
}
