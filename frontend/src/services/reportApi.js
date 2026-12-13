import { authFetch } from '@/auth/http.js'
import { readReportResponse } from './reportStream.js'

const API_BASE = '/api/report'

/** Generate from an uploaded template and retain its conversation identity. */
export async function generateFromTemplateFile(file, params) {
  const formData = new FormData()
  formData.append('file', file)
  formData.append('start', params.start)
  formData.append('end', params.end)
  if (params.display) formData.append('display', params.display)

  const response = await authFetch(`${API_BASE}/generate-from-template-file`, {
    method: 'POST',
    body: formData
  })
  return readReportResponse(response)
}

/** Saved and uploaded templates share the same response contract. */
export async function generateFromSavedTemplate(templateId, params) {
  const response = await authFetch(`${API_BASE}/templates/${encodeURIComponent(templateId)}/generate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(params)
  })
  return readReportResponse(response)
}

/**
 * 获取模板列表
 * @returns {Promise<Array>} 模板列表
 */
export async function listTemplates() {
  const response = await authFetch(`${API_BASE}/templates`)

  if (!response.ok) {
    throw new Error(`HTTP error! status: ${response.status}`)
  }

  return await response.json()
}
