import { authFetch } from '@/auth/http.js'

const API_BASE_URL = ((import.meta.env && import.meta.env.VITE_API_BASE_URL) || '/api').replace(/\/$/, '')
const BASE = `${API_BASE_URL}/gd/ops-audit-evaluation`

async function request(path, options = {}) {
  const response = await authFetch(`${BASE}${path}`, options)
  if (!response.ok) {
    const text = await response.text()
    let detail = text
    try {
      detail = JSON.parse(text)?.detail ?? text
    } catch {
      // 非 JSON 错误体保留原文
    }
    throw new Error(typeof detail === 'string' ? detail : `请求失败（${response.status}）`)
  }
  return response.json()
}

const json = body => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body)
})

export const listAuditTasks = () => request('/audit-tasks')
export const listExecutions = taskId => request(`/executions?task_id=${encodeURIComponent(taskId)}`)
export const freezeDataset = body => request('/datasets', json(body))
export const listDatasets = taskId => request(`/datasets${taskId ? `?task_id=${encodeURIComponent(taskId)}` : ''}`)
export const getDiagnostics = datasetId => request(`/datasets/${encodeURIComponent(datasetId)}/diagnostics`)
export const getWorklist = (datasetId, { kind = null, offset = 0, limit = 20 } = {}) => {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  if (kind) query.set('kind', kind)
  return request(`/datasets/${encodeURIComponent(datasetId)}/worklist?${query}`)
}
export const getProgress = datasetId => request(`/datasets/${encodeURIComponent(datasetId)}/progress`)
export const getCase = (datasetId, caseId) =>
  request(`/datasets/${encodeURIComponent(datasetId)}/cases/${encodeURIComponent(caseId)}`)
export const submitLabels = (datasetId, body) =>
  request(`/datasets/${encodeURIComponent(datasetId)}/labels`, json(body))
export const submitScore = (datasetId, body = {}) =>
  request(`/datasets/${encodeURIComponent(datasetId)}/score`, json(body))
export const getJob = jobId => request(`/jobs/${encodeURIComponent(jobId)}`)
export const listRuns = datasetId => request(`/datasets/${encodeURIComponent(datasetId)}/runs`)

// ---- 图片识别阶段 ----
export const getVisualPlan = datasetId =>
  request(`/datasets/${encodeURIComponent(datasetId)}/visual-plan`)
export const sampleDataset = (datasetId, body) =>
  request(`/datasets/${encodeURIComponent(datasetId)}/sample`, json(body))
export const submitSeal = (datasetId, body = {}) =>
  request(`/datasets/${encodeURIComponent(datasetId)}/seal`, json(body))
export const submitPrelabel = (datasetId, body = {}) =>
  request(`/datasets/${encodeURIComponent(datasetId)}/prelabel`, json(body))
export const submitVisualRun = (datasetId, body) =>
  request(`/datasets/${encodeURIComponent(datasetId)}/visual-runs`, json(body))
export const getVisualCase = (datasetId, caseId) =>
  request(`/datasets/${encodeURIComponent(datasetId)}/visual-cases/${encodeURIComponent(caseId)}`)
export const getVisualPrelabel = (datasetId, caseId) =>
  request(`/datasets/${encodeURIComponent(datasetId)}/visual-cases/${encodeURIComponent(caseId)}/prelabel`)
export const getSealedImage = sha256 => request(`/images/${encodeURIComponent(sha256)}`)
export const getVisualResult = (runId, { ruleId = null, reason = null, offset = 0, limit = 30 } = {}) => {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  if (ruleId) query.set('rule_id', ruleId)
  if (reason) query.set('reason', reason)
  return request(`/runs/${encodeURIComponent(runId)}/visual?${query}`)
}
export const getRunResult = (runId, { orderCode = null, offset = 0, limit = 30 } = {}) => {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  if (orderCode) query.set('order_code', orderCode)
  return request(`/runs/${encodeURIComponent(runId)}/result?${query}`)
}
export const listComparisons = taskId =>
  request(`/comparisons${taskId ? `?task_id=${encodeURIComponent(taskId)}` : ''}`)
export const getComparison = comparisonId =>
  request(`/comparisons/${encodeURIComponent(comparisonId)}`)
