import { authFetch } from '@/auth/http.js'
// API客户端 - 处理与后端的所有通信

// API基础配置
const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || '/api').replace(/\/$/, '')

class ApiClient {
  constructor() {
    this.baseURL = API_BASE_URL
  }

  // 通用请求方法
  async request(endpoint, options = {}) {
    const url = `${this.baseURL}${endpoint}`
    const method = (options.method || 'GET').toUpperCase()
    const headers = { ...(options.headers || {}) }
    if (method !== 'GET' && method !== 'HEAD' && !headers['Content-Type']) {
      headers['Content-Type'] = 'application/json'
    }
    const config = {
      ...options,
      method,
      headers,
    }

    try {
      const response = await authFetch(url, config)
      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`)
      }
      return await response.json()
    } catch (error) {
      console.error('API request failed:', error)
      throw error
    }
  }

  // POST 请求方法
  async post(endpoint, data = {}) {
    const url = `${this.baseURL}${endpoint}`
    try {
      const response = await authFetch(url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json'
        },
        body: JSON.stringify(data)
      })
      if (!response.ok) {
        const errorText = await response.text()
        let errorDetail = errorText
        try {
          const errorJson = JSON.parse(errorText)
          errorDetail = errorJson.detail || errorJson.message || errorText
        } catch (e) {
          // Use raw text
        }
        const error = new Error(errorDetail)
        error.response = { data: errorJson }
        throw error
      }
      return await response.json()
    } catch (error) {
      console.error('API POST request failed:', error)
      throw error
    }
  }

  // =============== Fetchers 管理 ===============

  // 获取系统状态（包括Fetchers）
  async getSystemStatus() {
    return this.request('/system/status')
  }

  // 获取Fetchers调度器状态
  async getFetchersStatus() {
    return this.request('/fetchers/status')
  }

  // 手动触发Fetcher
  async triggerFetcher(fetcherName) {
    return this.request(`/fetchers/trigger/${fetcherName}`, {
      method: 'POST'
    })
  }

  // 暂停指定Fetcher
  async pauseFetcher(fetcherName) {
    return this.request(`/fetchers/pause/${fetcherName}`, {
      method: 'POST'
    })
  }

  // 恢复指定Fetcher
  async resumeFetcher(fetcherName) {
    return this.request(`/fetchers/resume/${fetcherName}`, {
      method: 'POST'
    })
  }
}

// 创建API客户端实例
const apiClient = new ApiClient()

// 导出便捷方法
export const api = {
  post: (endpoint, data) => apiClient.post(endpoint, data),

  // Fetchers 管理
  getSystemStatus: () => apiClient.getSystemStatus(),
  getFetchersStatus: () => apiClient.getFetchersStatus(),
  triggerFetcher: (fetcherName) => apiClient.triggerFetcher(fetcherName),
  pauseFetcher: (fetcherName) => apiClient.pauseFetcher(fetcherName),
  resumeFetcher: (fetcherName) => apiClient.resumeFetcher(fetcherName)
}
