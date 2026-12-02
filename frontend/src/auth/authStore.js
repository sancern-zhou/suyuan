import { defineStore } from 'pinia'
import { setAccountIdentity } from './accountSession.js'

import { createAuthApi } from './authApi.js'
import {
  extractDesToken,
  extractEntryToken,
  extractOAuthCode,
  oauthRedirectUri,
  stripEntryToken,
} from './entryToken.js'
import { createOAuthApi, createSessionApi, isJwtShape } from './oauthApi.js'
import { browserAuthStorage, readPlatformSessionFrom } from './storage.js'


const hasBrowserHistory = typeof globalThis.history !== 'undefined' &&
  typeof globalThis.history.replaceState === 'function'

export function createAuthSession({
  api,
  storage,
  sysCode = 'SUYUAN',
  authMode = 'company',
  mockUser = null,
  oauthApi = createOAuthApi(),
  sessionApi = { me: token => api.currentUser(token) },
  platformSession = () => ({ token: '', sysCode: '' }),
  entryLocation = typeof globalThis.location !== 'undefined' ? globalThis.location : null,
  entryHistory = hasBrowserHistory ? globalThis.history : null
}) {
  const persisted = storage.readSession()
  const isMock = authMode === 'mock' && Boolean(mockUser?.id)
  if (isMock) storage.clear()
  const session = {
    authMode: isMock ? 'mock' : 'company',
    mockUser: isMock ? mockUser : null,
    token: !isMock && persisted.sysCode === sysCode ? persisted.token : '',
    user: !isMock && persisted.sysCode === sysCode ? persisted.user : null,
    sysCode,
    loading: false,
    initialized: false,

    // 统一鉴权平台入口握手：入口 URL 带 token 直连，或 OAuth2.0 授权码回跳
    // （directAuthorize ?code=xxx），都在此换取登录会话实现免二次登录；
    // 失效则回落既有本地会话或登录页。
    async bootstrapWithEntryToken() {
      const entryToken = extractEntryToken(entryLocation)
      const oauthCode = extractOAuthCode(entryLocation)
      const desToken = !entryToken && !oauthCode && !this.token
        ? extractDesToken(entryLocation)
        : ''
      if (!entryToken && !oauthCode && !desToken) return undefined

      let token = ''
      try {
        if (entryToken && entryToken !== this.token) {
          token = isJwtShape(entryToken)
            ? (await oauthApi.jwtLogin(entryToken)).accessToken
            : entryToken
        }
        if (!token && oauthCode) {
          token = (await oauthApi.exchangeCode(oauthCode, oauthRedirectUri(entryLocation))).accessToken
        }
        if (!token) {
          // 总系统"需单点登录"菜单：dockingThirdUrl 生成的 des 加密串
          if (desToken) {
            token = (await oauthApi.desLogin(desToken)).accessToken
          }
        }
        if (!token) {
          stripEntryToken(entryLocation, entryHistory)
          return undefined
        }
        return await this.establishEntryIdentity(token)
      } finally {
        // 任何失败路径都清洗入口参数，避免 token/授权码残留于地址与历史记录
        if (!this.token) stripEntryToken(entryLocation, entryHistory)
      }
    },

    async establishEntryIdentity(token) {
      this.loading = true
      try {
        const response = await sessionApi.me(token)
        this.token = token
        this.user = response.result
        storage.writeSession({ token: this.token, sysCode, user: this.user })
        return this.user
      } finally {
        // 成功与否都清洗入口参数，避免 token/授权码残留于地址与历史记录
        stripEntryToken(entryLocation, entryHistory)
        this.loading = false
      }
    },

    async bootstrap() {
      if (this.initialized) return this.user
      if (this.authMode === 'mock') {
        this.initialized = true
        this.user = this.mockUser
        return this.user
      }
      this.initialized = true
      let entryUser
      try {
        entryUser = await this.bootstrapWithEntryToken()
      } catch (error) {
        // 入口 token 无效：回落既有会话或登录页
        entryUser = undefined
      }
      if (entryUser) return entryUser
      // 同源噪声平台（/AI/ iframe 外层应用）已登录时优先复用其 token：
      // 平台把登录态写在 pro__Access-Token，经 /auth/me 复核即免二次登录。
      const platform = platformSession() || { token: '' }
      const token = platform.token || this.token
      if (!token) return null
      this.loading = true
      try {
        const response = await sessionApi.me(token)
        this.token = token
        this.user = response.result
        storage.writeSession({ token, sysCode, user: this.user })
        return this.user
      } catch (error) {
        this.clear()
        // 平台 token 失效（用户平台侧已登出）不应抛出，回落登录页即可。
        if (platform.token) return null
        throw error
      } finally {
        this.loading = false
      }
    },

    async login(credentials) {
      if (this.authMode === 'mock') {
        this.initialized = true
        this.user = this.mockUser
        return this.user
      }
      this.loading = true
      try {
        const response = await api.login(credentials)
        this.token = response?.result?.accessToken || ''
        if (!this.token) throw new Error('Company login returned no access token')
        const current = await sessionApi.me(this.token)
        this.user = current.result
        this.initialized = true
        storage.writeSession({ token: this.token, sysCode, user: this.user })
        return this.user
      } catch (error) {
        this.clear()
        throw error
      } finally {
        this.loading = false
      }
    },

    async logout() {
      if (this.authMode === 'mock') {
        storage.clear()
        this.token = ''
        this.user = this.mockUser
        this.initialized = true
        return
      }
      const token = this.token
      try {
        if (token) await api.logout(token)
      } finally {
        this.clear()
      }
    },

    adoptSession({ token, sysCode: sessionSysCode, user }) {
      if (!token || !user?.id) throw new Error('外部登录会话不完整')
      this.authMode = 'company'
      this.mockUser = null
      this.token = token
      this.user = user
      this.initialized = true
      storage.writeSession({
        token,
        sysCode: sessionSysCode || sysCode,
        user
      })
      return this.user
    },
    clear() {
      this.token = ''
      this.user = null
      this.initialized = true
      storage.clear()
    }
  }
  if (persisted.sysCode && persisted.sysCode !== sysCode) storage.clear()
  return session
}


let browserSession
let browserRuntimeConfig = {
  authMode: 'company',
  sysCode: 'SUYUAN',
  mockUser: null
}


function configureBrowserSession(runtimeConfig) {
  browserRuntimeConfig = runtimeConfig
  browserSession = undefined
}

function getBrowserSession() {
  if (!browserSession) {
    const storage = browserAuthStorage()
    const sysCode = browserRuntimeConfig.sysCode || 'SUYUAN'
    browserSession = createAuthSession({
      storage,
      api: createAuthApi({ storage }),
      oauthApi: createOAuthApi(),
      sessionApi: createSessionApi({ sysCode }),
      sysCode,
      authMode: browserRuntimeConfig.authMode,
      mockUser: browserRuntimeConfig.mockUser,
      platformSession: () => readPlatformSessionFrom([window.sessionStorage, window.localStorage])
    })
  }
  return browserSession
}


export const useAuthStore = defineStore('suyuan-auth', {
  state: () => ({
    authMode: 'company',
    token: '',
    user: null,
    sysCode: 'SUYUAN',
    loading: false,
    initialized: false
  }),
  getters: {
    isAuthenticated: state => Boolean(
      state.user && (state.authMode === 'mock' || state.token)
    )
  },
  actions: {
    _sync(session) {
      setAccountIdentity(session.user, session.sysCode)
      this.authMode = session.authMode
      this.token = session.token
      this.user = session.user
      this.sysCode = session.sysCode || this.sysCode
      this.loading = session.loading
      this.initialized = session.initialized
    },
    configure(runtimeConfig) {
      configureBrowserSession(runtimeConfig)
      this._sync(getBrowserSession())
    },
    async bootstrap() {
      const session = getBrowserSession()
      try { return await session.bootstrap() } finally { this._sync(session) }
    },
    async login(credentials) {
      const session = getBrowserSession()
      try { return await session.login(credentials) } finally { this._sync(session) }
    },
    async adoptSession(payload) {
      const session = getBrowserSession()
      try { return session.adoptSession(payload) } finally { this._sync(session) }
    },
    async logout() {
      const session = getBrowserSession()
      try { await session.logout() } finally { this._sync(session) }
    },
    clear() {
      const session = getBrowserSession()
      session.clear()
      this._sync(session)
    }
  }
})
