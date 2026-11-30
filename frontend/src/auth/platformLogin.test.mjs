import assert from 'node:assert/strict'
import test from 'node:test'

import {
  goToLogin,
  isSelfRoot,
  platformLoginTarget,
  resolvePlatformLoginUrl
} from './platformLogin.js'


test('resolves configured platform login URL against the page origin', () => {
  assert.equal(resolvePlatformLoginUrl(''), '')
  assert.equal(resolvePlatformLoginUrl('   '), '')
  assert.equal(
    resolvePlatformLoginUrl('http://10.10.112.141:8188/'),
    'http://10.10.112.141:8188/'
  )
})


test('empty or malformed configuration yields no platform target', () => {
  assert.equal(resolvePlatformLoginUrl('http://[bad'), '')
  assert.equal(platformLoginTarget(), '')
})


test('isSelfRoot guards against redirecting a standalone build to itself', () => {
  assert.equal(isSelfRoot(''), false)
})


test('goToLogin falls back to the internal login route without a platform URL', () => {
  const seen = []
  const router = { replace: path => seen.push(path) }
  goToLogin(router, '/login')
  assert.deepEqual(seen, ['/login'])
})
