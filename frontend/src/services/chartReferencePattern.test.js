import test from 'node:test'
import assert from 'node:assert/strict'
import { createChartMarkdown, chartReferenceIds } from './chartReferencePattern.js'

const id = 'ab'.repeat(16)
const marker = `[[chart:${id}]]`
const table = '| A |\n| - |\n| B |'

function render(content, env = { chartReferences: true }) {
  const md = createChartMarkdown()
  md.renderer.rules.chart_reference = (tokens, index) => `@@${tokens[index].meta.resourceId}@@`
  return md.render(content, env)
}

test('a chart marker after a table is repaired and stays outside the caption', () => {
  for (const content of [`${table}\n\n${marker}`, `${table}\n${marker}`]) {
    const html = render(content)
    assert.doesNotMatch(html, /<caption/)
    assert.ok(html.indexOf(`@@${id}@@`) > html.indexOf('</table>'))
    assert.match(html, /<\/table>\n<p>@@/)
  }
})

test('a chart marker before a table keeps its document order', () => {
  const html = render(`${marker}\n\n${table}`)
  assert.doesNotMatch(html, /<caption/)
  assert.ok(html.indexOf(`@@${id}@@`) < html.indexOf('<table>'))
})

test('genuine table captions are preserved', () => {
  const html = render(`${table}\n\n[表1 说明]`)
  assert.match(html, /<caption[^>]*>表1 说明<\/caption>/)
  assert.equal(html.includes('@@'), false)
})

test('chart markers stay literal inside code fences, inline code and indentation', () => {
  for (const content of [
    `${table}\n\n\`\`\`\n${marker}\n\`\`\``,
    `${table}\n\n\`${marker}\``,
    `    ${marker}`
  ]) {
    const html = render(content)
    assert.equal(html.includes(`@@${id}@@`), false)
    assert.equal(html.includes(marker), true)
  }
})

test('chartReferenceIds sees markers captured by table captions, in order', () => {
  const secondId = 'cd'.repeat(16)
  const content = [
    `${marker}\n\n${table}`,
    `${table}\n\n${marker}`,
    `${table}\n\n[[chart:${secondId}]]\n\n${marker}`
  ]
  assert.deepEqual(chartReferenceIds(content[0]), [id])
  assert.deepEqual(chartReferenceIds(content[1]), [id])
  assert.deepEqual(chartReferenceIds(content[2]), [secondId, id])
})

test('invalid markers stay unrecognized and render as captions', () => {
  for (const invalid of [
    `[[chart:${id.toUpperCase()}]]`,
    `[[chart:${id.slice(1)}]]`,
    `[[chart:${id}0]]`,
    `[[chart:图表 路径.png]]`,
    `[chart:${id}]`
  ]) {
    const html = render(`${table}\n\n${invalid}`)
    assert.match(html, /<caption/)
    assert.equal(html.includes('@@'), false)
  }
  assert.deepEqual(chartReferenceIds(`${table}\n\n[[chart:${id.toUpperCase()}]]`), [])
})

test('repair stays off when chart references are disabled', () => {
  const html = render(`${table}\n\n${marker}`, {})
  assert.match(html, /<caption/)
  assert.equal(html.includes('@@'), false)
})
