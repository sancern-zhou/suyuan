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
import { readPlatformAccessToken } from './platformBridge.js'
import { browserAuthStorage } from './storage.js'


const hasBrowserHistory = typeof globalThis.history !== 'undefined' &&
  typeof globalThis.history.replaceState === 'function'

export function createAuthSession({
  api,
  storage,
  sysCode = 'SUYUAN',
  authMode = 'company',
  mockUser = null,
  loginUrl = '',
  oauthApi = createOAuthApi(),
  sessionApi = { me: token => api.currentUser(token) },
  platformTokenProvider = () => readPlatformAccessToken(),
  entryLocation = typeof globalThis.location !== 'undefined' ? globalThis.location : null,
  entryHistory = hasBrowserHistory ? globalThis.history : null
}) {
  const persisted = storage.readSession()
  const isMock = authMode === 'mock' && Boolean(mockUser?.id)
  const isOperation = authMode === 'operation'
  if (isMock) storage.clear()
  const mode = isMock ? 'mock' : (isOperation ? 'operation' : 'company')
  const session = {
    authMode: mode,
    mockUser: isMock ? mockUser : null,
    token: !isMock && persisted.sysCode === sysCode ? persisted.token : '',
    user: !isMock && persisted.sysCode === sysCode ? persisted.user : null,
    sysCode,
    loginUrl,
    loading: false,
    initialized: false,
    accessDenied: false,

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
      if (this.authMode === 'operation') {
        this.loading = true
        try {
          const response = await api.operationSession()
          this.user = response.user
          this.token = response.sessionToken || ''
          this.accessDenied = false
          storage.writeSession({ token: this.token, sysCode, user: this.user })
          return this.user
        } catch (error) {
          this.clear()
          this.accessDenied = error?.detail === 'operation_account_blocked'
          throw error
        } finally {
          this.loading = false
        }
      }
      let entryUser
      try {
        entryUser = await this.bootstrapWithEntryToken()
      } catch (error) {
        // 入口 token 无效：回落既有会话或登录页
        entryUser = undefined
      }
      if (entryUser) return entryUser

      if (this.token) {
        this.loading = true
        try {
          const response = await sessionApi.me(this.token)
          this.user = response.result
          storage.writeSession({ token: this.token, sysCode, user: this.user })
          return this.user
        } catch {
          // 存量会话失效：清掉后继续尝试同一部署域下的平台免登录
          this.clear()
        } finally {
          this.loading = false
        }
      }

      // 统一鉴权平台以新标签页打开本应用（同在 117.159.53.11:60787 源下）时，
      // 平台登录令牌写在 localStorage(pro__Access-Token)，本应用直接采用它
      // 通过公司网关换取会话，实现门户登录后免二次登录。
      try {
        const platformToken = platformTokenProvider()
        if (platformToken && platformToken !== this.token) {
          return await this.establishEntryIdentity(platformToken)
        }
      } catch {
        // 平台令牌不可用则回落登录页
      }
      return null
    },

    async login(credentials) {
      if (this.authMode === 'mock') {
        this.initialized = true
        this.user = this.mockUser
        return this.user
      }
      if (this.authMode === 'operation') {
        this.loading = true
        try {
          const response = await api.operationSession()
          this.user = response.user
          this.token = response.sessionToken || ''
          this.initialized = true
          this.accessDenied = false
          storage.writeSession({ token: this.token, sysCode, user: this.user })
          return this.user
        } catch (error) {
          this.clear()
          this.accessDenied = error?.detail === 'operation_account_blocked'
          throw error
        } finally {
          this.loading = false
        }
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
      if (this.authMode === 'operation') {
        // The ops platform owns the real session; clear only the local view
        // and hand control back to the ops login page.
        storage.clear()
        this.token = ''
        this.user = null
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
      this.accessDenied = false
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
  mockUser: null,
  loginUrl: ''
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
      loginUrl: browserRuntimeConfig.loginUrl || ''
    })
  }
  return browserSession
}

export function operationLoginUrl() {
  return browserRuntimeConfig.loginUrl || '/Home/LogOn'
}


export const useAuthStore = defineStore('suyuan-auth', {
  state: () => ({
    authMode: 'company',
    token: '',
    user: null,
    sysCode: 'SUYUAN',
    loading: false,
    initialized: false,
    accessDenied: false
  }),
  getters: {
    isAuthenticated: state => Boolean(
      state.user && (state.authMode === 'mock' || state.authMode === 'operation' || state.token)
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
      this.accessDenied = session.accessDenied === true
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
