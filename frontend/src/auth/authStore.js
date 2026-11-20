import { defineStore } from 'pinia'
import { setAccountIdentity } from './accountSession.js'

import { createAuthApi } from './authApi.js'
import { browserAuthStorage } from './storage.js'


export function createAuthSession({
  api,
  storage,
  sysCode = 'SUYUAN',
  authMode = 'company',
  mockUser = null,
  loginUrl = ''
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
      if (!this.token) return null
      this.loading = true
      try {
        const response = await api.currentUser(this.token)
        this.user = response.result
        storage.writeSession({ token: this.token, sysCode, user: this.user })
        return this.user
      } catch (error) {
        this.clear()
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
        const current = await api.currentUser(this.token)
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
    browserSession = createAuthSession({
      storage,
      api: createAuthApi({ storage }),
      sysCode: browserRuntimeConfig.sysCode || 'SUYUAN',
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
