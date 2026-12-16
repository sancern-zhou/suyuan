import { authFetch } from '../auth/http.js'

const API_BASE_URL = ((import.meta.env && import.meta.env.VITE_API_BASE_URL) || '/api').replace(/\/$/, '')
const BASE = `${API_BASE_URL}/evaluation/trajectory`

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
    const error = new Error(
      typeof detail === 'string'
        ? detail
        : (detail && typeof detail.message === 'string' ? detail.message : `请求失败（${response.status}）`)
    )
    error.status = response.status
    if (detail && Array.isArray(detail.errors)) error.fieldErrors = detail.errors
    throw error
  }
  return response.json()
}

const json = body => ({
  method: 'POST',
  headers: { 'Content-Type': 'application/json' },
  body: JSON.stringify(body)
})

// 会话与运行标识进查询串必须转义。
export const runQuery = (sessionId, runId) =>
  new URLSearchParams({ session_id: sessionId, run_id: runId }).toString()

export const stepsQuery = (sessionId, runId, { before = null, limit = 25 } = {}) => {
  const query = new URLSearchParams({ limit: String(limit) })
  if (before) query.set('before', before)
  return `${runQuery(sessionId, runId)}&${query}`
}

// 全库模型调用报告由 CLI 子进程生成（首次 3~5 分钟，之后约 1 分钟），页面只轮询状态；
// 逐运行索引与报告同时产出。
export const getReport = () => request('/report')
export const startReport = since => request('/report', json({ since: since || null }))
export const compareReport = () => request('/report/compare')
export const listRuns = () => request('/runs')
export const getAssessment = (sessionId, runId) => request(`/runs/assessment?${runQuery(sessionId, runId)}`)
export const getSteps = (sessionId, runId, paging = {}) => request(`/runs/steps?${stepsQuery(sessionId, runId, paging)}`)

// 冻结数据集：预览不落盘；确认时携带 preview_hash 校验证据未变；读取只返回已保存内容。
export const previewTrajectoryDataset = (name, runs) =>
  request('/datasets/preview', json({ name, runs }))
export const createTrajectoryDataset = (name, runs, previewHash) =>
  request('/datasets', json({ name, runs, preview_hash: previewHash }))
export const getTrajectoryDataset = datasetId =>
  request(`/datasets/${encodeURIComponent(datasetId)}`)

// 数据集目录：只列本人冻结诊断与问数数据集，先过滤后分页。
export const listDatasetCatalog = ({ type = '', q = '', offset = 0, limit = 20 } = {}) => {
  const query = new URLSearchParams({ offset: String(offset), limit: String(limit) })
  if (type) query.set('type', type)
  if (q) query.set('q', q)
  return request(`/dataset-catalog?${query}`)
}
export const getDatasetCatalogDetail = datasetId =>
  request(`/dataset-catalog/${encodeURIComponent(datasetId)}`)

// 问数样例导入：预览不落盘；保存携带 preview_hash 由服务端重新构造核验。
export const previewQueryDataset = payload => request('/query-datasets/preview', json(payload))
export const createQueryDataset = (payload, previewHash) =>
  request('/query-datasets', json({ ...payload, preview_hash: previewHash }))

// 诊断复评实验：复用共享评测队列；评分器固定为服务端内置版本。
export const listExperimentEvaluators = () => request('/experiments/evaluators')
export const submitExperiment = (datasetId, evaluator) =>
  request('/experiments', json({ dataset_id: datasetId, evaluator }))
export const listExperiments = ({ offset = 0, limit = 10 } = {}) =>
  request(`/experiments?offset=${encodeURIComponent(offset)}&limit=${encodeURIComponent(limit)}`)
export const getExperiment = jobId => request(`/experiments/${encodeURIComponent(jobId)}`)
export const cancelExperiment = jobId =>
  request(`/experiments/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' })
export const compareExperiments = (baselineJobId, candidateJobId) =>
  request('/experiments/compare', json({ baseline_job_id: baselineJobId, candidate_job_id: candidateJobId }))

// 问数评测实验：反馈/回答两阶段，作业 ID 与诊断复评分开不混用。
export const listQueryExperimentEvaluators = () => request('/query-experiments/evaluators')
export const submitQueryExperiment = payload => request('/query-experiments', json(payload))
export const listQueryExperiments = ({ offset = 0, limit = 10 } = {}) =>
  request(`/query-experiments?offset=${encodeURIComponent(offset)}&limit=${encodeURIComponent(limit)}`)
export const getQueryExperiment = jobId => request(`/query-experiments/${encodeURIComponent(jobId)}`)
export const cancelQueryExperiment = jobId =>
  request(`/query-experiments/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' })
export const compareQueryExperiments = (baselineJobId, candidateJobId) =>
  request('/query-experiments/compare', json({ baseline_job_id: baselineJobId, candidate_job_id: candidateJobId }))
