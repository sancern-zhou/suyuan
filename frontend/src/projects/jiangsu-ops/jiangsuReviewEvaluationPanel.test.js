import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { compileScript, compileTemplate, parse } from '@vue/compiler-sfc'

const here = dirname(fileURLToPath(import.meta.url))
const read = relative => readFile(resolve(here, relative), 'utf8')

test('评测面板 SFC 可编译，且模板与脚本语言级别合法', async () => {
  const source = await read('./JiangsuReviewEvaluationPanel.vue')
  const { descriptor, errors } = parse(source)
  assert.deepEqual(errors, [])
  const script = compileScript(descriptor, { id: 'panel-test' })
  const template = compileTemplate({
    id: 'panel-test',
    filename: 'JiangsuReviewEvaluationPanel.vue',
    source: descriptor.template.content,
    compilerOptions: { bindingMetadata: script.bindings },
  })
  assert.deepEqual(template.errors, [])
})

test('盲标约束写进面板逻辑：全量标注前不能评分，评分后才揭示 AI 结论', async () => {
  const source = await read('./JiangsuReviewEvaluationPanel.vue')
  // 评分入口经后台作业，而不是同步返回结果
  assert.match(source, /\/score`?\s*,\s*\{\}\s*\)/)
  assert.match(source, /\/jobs\/\$\{encodeURIComponent\(submitted\.job_id\)\}/)
  // 全部可评样本标注后才允许提交评分
  assert.match(source, /labeled >= .+\.total - .+\.ineligible/)
  // 提交独立标注必须填写依据
  assert.match(source, /!expected \|\| !note\.trim\(\)/)
  // 结果区的 AI 结论仅在评分后由 result 行渲染
  assert.match(source, /scoreRows\[item\.id\]/)
})

test('面板登记进评测中心并按项目特性门控', async () => {
  const manifest = await read('./management.js')
  assert.match(manifest, /evaluationCenter:\s*\{\s*label:\s*'研判评测'\s*\}/)
  assert.match(manifest, /requiredFeature:\s*'jiangsu_review_evaluation'/)
  assert.match(manifest, /adminOnly:\s*true/)
})
