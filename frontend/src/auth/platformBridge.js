// 统一鉴权平台与溯源应用部署在同一源（同 host:port，路径分别为 / 与 /suyuan/），
// 因此门户把溯源以新标签页打开时，本应用可读取平台 vue-ls 写入的登录令牌，
// 直接作为公司网关令牌换取本应用会话，实现门户侧登录后免二次登录。
//
// 平台 vue-ls 键：storage 命名空间 pro__ + Access-Token，
// 值形如 {"value":"<token>","expire":<timestamp|null>}。
export const PLATFORM_TOKEN_STORAGE_KEY = 'pro__Access-Token'


function defaultStorage() {
  return typeof globalThis.localStorage !== 'undefined' ? globalThis.localStorage : null
}


export function readPlatformAccessToken(storage = defaultStorage(), now = Date.now()) {
  if (!storage || typeof storage.getItem !== 'function') return ''
  let raw = ''
  try {
    raw = storage.getItem(PLATFORM_TOKEN_STORAGE_KEY) || ''
  } catch {
    return ''
  }
  if (!raw) return ''

  let parsed
  try {
    parsed = JSON.parse(raw)
  } catch {
    return ''
  }

  const value = typeof parsed === 'string' ? parsed : parsed?.value
  if (typeof value !== 'string') return ''
  const token = value.trim()
  if (!token) return ''

  const expire = typeof parsed === 'object' && parsed ? parsed.expire : null
  if (typeof expire === 'number' && expire > 0 && expire <= now) return ''

  return token
}
