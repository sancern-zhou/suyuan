import { createCompanyCrypto, runtimeAuthConfig } from './companyCrypto.js'


function configuredApiBase() {
  return import.meta.env?.VITE_API_BASE_URL || '/api/suyuan'
}


async function responseBody(response) {
  const body = await response.json()
  if (!response.ok || body?.success === false) {
    throw new Error(body?.msg || body?.detail || 'Company authentication failed')
  }
  return body
}


export function createAuthApi({ fetchImpl = globalThis.fetch, storage, config, apiBaseUrl = configuredApiBase() } = {}) {
  const runtime = config || runtimeAuthConfig()
  const crypto = createCompanyCrypto(runtime)
  const authPlatformSysCode = runtime.authPlatformSysCode || 'JCXT'
  const url = path => `${runtime.authBaseUrl || ''}${path}`
  const businessUrl = path => `${String(apiBaseUrl || '').replace(/\/$/, '')}${path}`
  const session = () => storage?.readSession?.() || { token: '', sysCode: runtime.sysCode }

  return {
    async businessUser(token) {
      // 复用平台登录态：由溯源后端复核 token 并返回归一化身份。
      const body = await responseBody(await fetchImpl(businessUrl('/auth/current-user'), {
        cache: 'no-store',
        credentials: 'same-origin',
        headers: {
          Authorization: `Bearer ${token}`,
          SysCode: runtime.sysCode
        }
      }))
      return { result: body?.result ?? body }
    },

    async login({ username, password, verifyCode, captchaKey }) {
      const existing = session()
      const request = crypto.loginRequest(username, password, existing.token, {
        verifyCode,
        captchaKey
      })
      return responseBody(await fetchImpl(url('/auth/token/authentication'), {
        method: 'POST',
        headers: { ...request.headers, SysCode: authPlatformSysCode },
        body: JSON.stringify(request.body)
      }))
    },

    async currentUser(token) {
      const path = '/auth/account/getCurrentUser'
      return responseBody(await fetchImpl(`${url(path)}?isLog=1&logType=4`, {
        headers: {
          ...crypto.requestHeaders(path, token),
          Authorization: `Bearer ${token}`,
          SysCode: authPlatformSysCode
        }
      }))
    },

    async logout(token) {
      const path = '/auth/token/logout'
      return responseBody(await fetchImpl(url(path), {
        method: 'POST',
        headers: {
          ...crypto.requestHeaders(path, token),
          Authorization: `Bearer ${token}`,
          SysCode: authPlatformSysCode
        },
        body: JSON.stringify({ isLog: '1', logType: '6' })
      }))
    }
  }
}
