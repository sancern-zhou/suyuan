// 评测面板 API 模块的请求路径契约。
// 回归：2026-12-10 线上 /trajectory/* 全部 404，URL 变成
//   /api/gd/ops-audit-evaluation/suyuan/api/suyuan/gd/ops-audit-evaluation/trajectory/report
// 原因是 request() 内部已拼 BASE，模块里又写了一次 `${BASE}/trajectory`。
// 这里不读源码正则，而是真的调用导出函数、截获 authFetch，检查最终 URL。
import assert from 'node:assert/strict'
import { dirname, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { test } from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))

// 用数据 URL 注入两个替身模块，再加载被测模块：
//   @/auth/http.js         -> 记录 URL 的假 authFetch
//   import.meta.env 注入   -> 由 node 的 --experimental 不保证可用，改用固定 /api 前缀
const HOOK = `
export const calls = []
export async function authFetch(url, options = {}) {
  calls.push({ url, method: options.method || 'GET' })
  return { ok: true, status: 200, json: async () => ({}), text: async () => '' }
}
`

async function loadApi() {
  // 在临时目录里放一个把别名替换成相对路径的副本不可靠（会丢源码位置），
  // 改用 vm 模块链接：把源码里的 '@\/auth\/http.js' 换成本地替身文件名。
  const { mkdtemp, writeFile, readFile, rm } = await import('node:fs/promises')
  const { tmpdir } = await import('node:os')
  const { join } = await import('node:path')
  const dir = await mkdtemp(join(tmpdir(), 'ops-api-'))
  const source = await readFile(resolve(here, 'opsAuditEvaluation.js'), 'utf8')
  const patched = source
    .replace("from '@/auth/http.js'", "from './http-stub.mjs'")
    // import.meta.env 在 node 里不存在，给一个稳定的运行时前缀。
    .replace(/const API_BASE_URL = .*/, "const API_BASE_URL = '/api'")
  await writeFile(join(dir, 'http-stub.mjs'), HOOK)
  await writeFile(join(dir, 'api.mjs'), patched)
  const module = await import(pathToFileURL(join(dir, 'api.mjs')).href)
  const hook = await import(pathToFileURL(join(dir, 'http-stub.mjs')).href)
  return { module, calls: hook.calls, cleanup: () => rm(dir, { recursive: true, force: true }) }
}

test('trajectory endpoints hit the evaluation prefix exactly once', async () => {
  const { module, calls, cleanup } = await loadApi()
  try {
    await module.getTrajectoryReport()
    await module.startTrajectoryReport('2026-12-01')
    await module.compareTrajectoryReport()
    await module.listTrajectoryRuns()
    await module.getTrajectoryAssessment('sess-1', 'run-1')
    await module.getTrajectorySteps('sess-1', 'run-1', { before: 'step-9', limit: 10 })
    await module.listAuditTasks()
  } finally {
    await cleanup()
  }

  assert.deepEqual(calls.map(call => call.method), ['GET', 'POST', 'GET', 'GET', 'GET', 'GET', 'GET'])
  for (const { url } of calls) {
    assert.ok(url.startsWith('/api/gd/ops-audit-evaluation/'), url)
    // 前缀只能出现一次：重复拼接正是线上 404 的成因。
    assert.equal(url.split('/api/gd/ops-audit-evaluation').length - 1, 1, url)
    assert.ok(!url.includes('/suyuan/api/suyuan'), url)
  }
  assert.deepEqual(calls.map(call => call.url), [
    '/api/gd/ops-audit-evaluation/trajectory/report',
    '/api/gd/ops-audit-evaluation/trajectory/report',
    '/api/gd/ops-audit-evaluation/trajectory/report/compare',
    '/api/gd/ops-audit-evaluation/trajectory/runs',
    '/api/gd/ops-audit-evaluation/trajectory/runs/assessment?session_id=sess-1&run_id=run-1',
    '/api/gd/ops-audit-evaluation/trajectory/runs/steps?session_id=sess-1&run_id=run-1&limit=10&before=step-9',
    '/api/gd/ops-audit-evaluation/audit-tasks'
  ])
})
