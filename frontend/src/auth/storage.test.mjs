import assert from 'node:assert/strict'
import test from 'node:test'

import { readPlatformSession, readPlatformSessionFrom } from './storage.js'


function memoryStorage(initial = {}) {
  const values = new Map(Object.entries(initial))
  return {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)),
    removeItem: key => values.delete(key)
  }
}


test('readPlatformSession unwraps the {value,expire} envelope', () => {
  const storage = memoryStorage({
    'pro__Access-Token': JSON.stringify({ value: 'tok-123', expire: null }),
    'pro__Access-Sys-Code': JSON.stringify({ value: 'NOISE', expire: null })
  })
  assert.deepEqual(readPlatformSession(storage), { token: 'tok-123', sysCode: 'NOISE' })
})


test('readPlatformSessionFrom prefers sessionStorage when it holds the token', () => {
  const local = memoryStorage()
  const session = memoryStorage({
    'pro__Access-Token': JSON.stringify({ value: 'session-tok', expire: null }),
    'pro__Access-Sys-Code': JSON.stringify({ value: 'NOISE', expire: null })
  })
  assert.deepEqual(
    readPlatformSessionFrom([session, local]),
    { token: 'session-tok', sysCode: 'NOISE' }
  )
})


test('readPlatformSessionFrom falls back to localStorage when sessionStorage is empty', () => {
  const local = memoryStorage({
    'pro__Access-Token': JSON.stringify({ value: 'local-tok', expire: null }),
    'pro__Access-Sys-Code': JSON.stringify({ value: 'NOISE', expire: null })
  })
  const session = memoryStorage()
  assert.deepEqual(
    readPlatformSessionFrom([session, local]),
    { token: 'local-tok', sysCode: 'NOISE' }
  )
})


test('readPlatformSessionFrom returns empty when neither storage has a token', () => {
  assert.deepEqual(
    readPlatformSessionFrom([memoryStorage(), memoryStorage()]),
    { token: '', sysCode: '' }
  )
})


test('readPlatformSessionFrom tolerates plain-text (non-JSON) values', () => {
  const session = memoryStorage({ 'pro__Access-Token': 'plain-token' })
  assert.equal(readPlatformSessionFrom([session]).token, 'plain-token')
})
