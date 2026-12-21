import { authFetch } from '@/auth/http.js'

const API_BASE_URL = ((import.meta.env && import.meta.env.VITE_API_BASE_URL) || '/api').replace(/\/$/, '')
const BASE = `${API_BASE_URL}/jiangsu/review-evaluation`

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
  body: JSON.stringify(body),
})

// 历史研判样本：只列已归档且带人工复核动作的当前版本，列表与证据预览都不含 AI 结论。
export const listSources = (scene, offset = 0, limit = 50) =>
  request(`/sources?scene=${encodeURIComponent(scene)}&offset=${offset}&limit=${limit}`)
export const listDatasets = scene => request(`/datasets?scene=${encodeURIComponent(scene)}`)
export const freezeDataset = body => request('/datasets', json(body))
export const getDataset = datasetId => request(`/datasets/${encodeURIComponent(datasetId)}`)
export const getEvidence = (datasetId, caseId) =>
  request(`/datasets/${encodeURIComponent(datasetId)}/cases/${encodeURIComponent(caseId)}`)
export const submitLabel = (datasetId, body) =>
  request(`/datasets/${encodeURIComponent(datasetId)}/labels`, json(body))
// 评分走后台作业队列：这里只提交，结果经 getResult 在完成后揭示。
export const submitScore = datasetId => request(`/datasets/${encodeURIComponent(datasetId)}/score`, json({}))
export const getJob = jobId => request(`/jobs/${encodeURIComponent(jobId)}`)
export const getResult = datasetId => request(`/datasets/${encodeURIComponent(datasetId)}/result`)
