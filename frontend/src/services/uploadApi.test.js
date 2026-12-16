import test from 'node:test'
import assert from 'node:assert/strict'

import { imageFileFromDataUrl, validateFile } from './uploadApi.js'

test('accepts HTML documents by MIME type', () => {
  const result = validateFile({ name: 'index.html', type: 'text/html', size: 1024 })

  assert.deepEqual(result, { valid: true, category: 'document' })
})

test('accepts HTM documents by extension when MIME type is unavailable', () => {
  const result = validateFile({ name: 'legacy.htm', type: '', size: 1024 })

  assert.deepEqual(result, { valid: true, category: 'document' })
})

test('accepts SVG images by MIME type', () => {
  const result = validateFile({ name: 'framework.svg', type: 'image/svg+xml', size: 1024 })

  assert.deepEqual(result, { valid: true, category: 'image' })
})

test('accepts SVG images by extension when MIME type is unavailable', () => {
  const result = validateFile({ name: 'framework.svg', type: '', size: 1024 })

  assert.deepEqual(result, { valid: true, category: 'image' })
})

test('rejects empty files before upload', () => {
  const result = validateFile({ name: 'image.png', type: 'image/png', size: 0 })

  assert.equal(result.valid, false)
  assert.match(result.message, /为空/)
})

test('rebuilds a stable image file from its preview data url', async () => {
  const bytes = Buffer.from('png-bytes')
  const dataUrl = `data:image/png;base64,${bytes.toString('base64')}`

  const file = imageFileFromDataUrl(dataUrl, 'image.png', 'image/png')

  assert.ok(file)
  assert.equal(file.name, 'image.png')
  assert.equal(file.type, 'image/png')
  assert.equal(file.size, bytes.length)
  assert.deepEqual(Buffer.from(await file.arrayBuffer()), bytes)
})

test('returns null when the preview data url has an empty payload', () => {
  assert.equal(imageFileFromDataUrl('data:image/png;base64,', 'image.png'), null)
})
