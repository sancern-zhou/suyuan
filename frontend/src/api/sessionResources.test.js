import assert from 'node:assert/strict'
import test from 'node:test'

import { buildResourceQuery } from './sessionResources.js'

test('serializes only defined catalog filters', () => {
  assert.equal(
    buildResourceQuery({ renderer: 'pdf', status: 'active', cursor: '20' }),
    'renderer=pdf&status=active&cursor=20'
  )
  assert.equal(buildResourceQuery({ status: null, limit: undefined }), '')
})
