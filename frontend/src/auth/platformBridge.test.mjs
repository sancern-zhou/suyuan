import assert from 'node:assert/strict'
import test from 'node:test'

import { PLATFORM_TOKEN_STORAGE_KEY, readPlatformAccessToken } from './platformBridge.js'


function storageWith(value) {
  const map = new Map(Object.entries(value))
  return {
    getItem: key => map.get(key) ?? null
  }
}


test('reads the vue-ls namespaced platform token', () => {
  const storage = storageWith({
    [PLATFORM_TOKEN_STORAGE_KEY]: JSON.stringify({ value: 'portal-token', expire: null })
  })
  assert.equal(readPlatformAccessToken(storage), 'portal-token')
})

test('returns empty string for missing, malformed, or empty tokens', () => {
  assert.equal(readPlatformAccessToken(storageWith({})), '')
  assert.equal(readPlatformAccessToken(storageWith({ [PLATFORM_TOKEN_STORAGE_KEY]: 'not-json' })), '')
  assert.equal(readPlatformAccessToken(storageWith({ [PLATFORM_TOKEN_STORAGE_KEY]: JSON.stringify({ value: '  ' }) })), '')
  assert.equal(readPlatformAccessToken(null), '')
})

test('ignores an expired platform token', () => {
  const storage = storageWith({
    [PLATFORM_TOKEN_STORAGE_KEY]: JSON.stringify({ value: 'old-token', expire: 1000 })
  })
  assert.equal(readPlatformAccessToken(storage, 2000), '')
  assert.equal(readPlatformAccessToken(storage, 500), 'old-token')
})

test('accepts a bare token string value', () => {
  const storage = storageWith({
    [PLATFORM_TOKEN_STORAGE_KEY]: JSON.stringify('bare-token')
  })
  assert.equal(readPlatformAccessToken(storage), 'bare-token')
})
