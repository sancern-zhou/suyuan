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
export const submitScore = datasetId => request(`/datasets/${encodeURIComponent(datasetId)}/score`, json({}))
export const getJob = jobId => request(`/jobs/${encodeURIComponent(jobId)}`)
export const listRuns = datasetId => request(`/datasets/${encodeURIComponent(datasetId)}/runs`)
export const getRunResult = (runId, { orderCode = null, offset = 0, limit = 30 } = {}) => {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  if (orderCode) query.set('order_code', orderCode)
  return request(`/runs/${encodeURIComponent(runId)}/result?${query}`)
}
export const listComparisons = taskId =>
  request(`/comparisons${taskId ? `?task_id=${encodeURIComponent(taskId)}` : ''}`)
export const getComparison = comparisonId =>
  request(`/comparisons/${encodeURIComponent(comparisonId)}`)

// 调用轨迹：全库模型调用报告由 CLI 子进程生成（首次 3~5 分钟，之后约 1 分钟），页面轮询状态；
// 逐运行索引与报告同时产出。
// 注意：request() 内部已经拼 BASE，这里只能传相对路径。传 `${BASE}/trajectory` 会把
// 前缀拼两遍（线上实测 /api/gd/.../suyuan/api/suyuan/gd/... 404）。
const TRAJECTORY = '/trajectory'
const runQuery = (sessionId, runId) =>
  new URLSearchParams({ session_id: sessionId, run_id: runId }).toString()
export const getTrajectoryReport = () => request(`${TRAJECTORY}/report`)
export const startTrajectoryReport = since => request(`${TRAJECTORY}/report`, json({ since: since || null }))
export const compareTrajectoryReport = () => request(`${TRAJECTORY}/report/compare`)
export const listTrajectoryRuns = () => request(`${TRAJECTORY}/runs`)
export const getTrajectoryAssessment = (sessionId, runId) =>
  request(`${TRAJECTORY}/runs/assessment?${runQuery(sessionId, runId)}`)
export const getTrajectorySteps = (sessionId, runId, { before = null, limit = 25 } = {}) => {
  const query = new URLSearchParams({ limit: String(limit) })
  if (before) query.set('before', before)
  return request(`${TRAJECTORY}/runs/steps?${runQuery(sessionId, runId)}&${query}`)
}
