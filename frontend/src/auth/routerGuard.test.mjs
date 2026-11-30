import assert from 'node:assert/strict'
import test from 'node:test'
import { createPinia } from 'pinia'

import { useAuthStore } from './authStore.js'
import { createAuthGuard, safeRedirect } from './routerGuard.js'


function store(overrides = {}) {
  return {
    token: '',
    user: null,
    initialized: false,
    get isAuthenticated() { return Boolean(this.token && this.user) },
    async bootstrap() { this.initialized = true; return this.user },
    ...overrides
  }
}


test('protected route bootstraps once and reuses an existing platform session', async () => {
  let calls = 0
  const auth = store({
    token: 'platform-token',
    async bootstrap() {
      calls += 1
      this.user = { id: 'u1' }
      this.initialized = true
      return this.user
    }
  })
  const guard = createAuthGuard(auth)

  assert.equal(await guard({ path: '/', fullPath: '/' }), true)
  assert.equal(await guard({ path: '/knowledge-base', fullPath: '/knowledge-base' }), true)
  assert.equal(calls, 1)
})


test('invalid session redirects to login with a same-origin return path', async () => {
  const auth = store({
    async bootstrap() { this.initialized = true; throw new Error('invalid') }
  })

  assert.deepEqual(
    await createAuthGuard(auth)({ path: '/session/1', fullPath: '/session/1?tab=a' }),
    { path: '/login', query: { redirect: '/session/1?tab=a' } }
  )
})


test('entry token parameters are dropped from the login redirect target', async () => {
  const auth = store({
    async bootstrap() { this.initialized = true; throw new Error('invalid') }
  })

  assert.deepEqual(
    await createAuthGuard(auth)({
      path: '/',
      fullPath: '/?token=stale&from=portal',
      query: { token: 'stale', from: 'portal' }
    }),
    { path: '/login', query: { redirect: '/?from=portal' } }
  )
})


test('authenticated entry landings replace the address without the consumed credentials', async () => {
  const auth = store({
    token: 'oauth-access-token',
    user: { id: 'u1' },
    initialized: true
  })

  assert.deepEqual(
    await createAuthGuard(auth)({
      path: '/',
      fullPath: '/?code=one-time&state=portal',
      query: { code: 'one-time', state: 'portal' },
      hash: ''
    }),
    { path: '/', query: {}, hash: '', replace: true }
  )
  assert.deepEqual(
    await createAuthGuard(auth)({
      path: '/',
      fullPath: '/?from=portal',
      query: { from: 'portal' },
      hash: ''
    }),
    true
  )
})


test('authenticated users leave login for a validated redirect', async () => {
  const auth = store({ token: 'token', user: { id: 'u1' }, initialized: true })
  const guard = createAuthGuard(auth)

  assert.equal(
    await guard({ path: '/login', fullPath: '/login', query: { redirect: '/tools-management' } }),
    '/tools-management'
  )
  assert.equal(
    await guard({ path: '/login', fullPath: '/login', query: { redirect: '//evil.test' } }),
    '/'
  )
})


test('safeRedirect permits only local absolute paths', () => {
  assert.equal(safeRedirect('/knowledge-base?x=1'), '/knowledge-base?x=1')
  assert.equal(safeRedirect('//evil.test'), '/')
  assert.equal(safeRedirect('https://evil.test'), '/')
  assert.equal(safeRedirect('\\evil.test'), '/')
})


test('mock administrator enters protected routes without a company token', async () => {
  const auth = useAuthStore(createPinia())
  auth.authMode = 'mock'
  auth.user = { id: 'local-developer', isAdmin: true }
  auth.initialized = true

  assert.equal(
    await createAuthGuard(auth)({ path: '/knowledge-base', fullPath: '/knowledge-base' }),
    true
  )
})


test('access-denied page is always reachable', async () => {
  const auth = store()

  assert.equal(await createAuthGuard(auth)({ path: '/access-denied', fullPath: '/access-denied' }), true)
})

test('roster-blocked account lands on the access-denied page instead of the ops login', async () => {
  const auth = store({
    accessDenied: true,
    initialized: true
  })
  const onOperationLoginRequired = () => { throw new Error('must not bounce to ops login') }

  assert.deepEqual(
    await createAuthGuard(auth, { onOperationLoginRequired })({ path: '/', fullPath: '/' }),
    { path: '/access-denied' }
  )
})

test('public sso route bypasses login even before a session exists', async () => {
  const auth = store({
    async bootstrap() { this.initialized = true; throw new Error('no session') }
  })
  const guard = createAuthGuard(auth)

  assert.equal(
    await guard({
      path: '/sso',
      fullPath: '/sso?ticket=abc',
      meta: { public: true },
      query: { ticket: 'abc' }
    }),
    true
  )
})


test('dashboard routes pass unauthenticated when the URL carries an access token', async () => {
  const auth = store({
    async bootstrap() { this.initialized = true; throw new Error('no session') }
  })
  const guard = createAuthGuard(auth)

  assert.equal(
    await guard({
      path: '/dashboard-example',
      fullPath: '/dashboard-example?access_token=screen-token',
      meta: { allowDashboardToken: true },
      query: { access_token: 'screen-token' }
    }),
    true
  )
})

test('dashboard routes without a token still redirect to login', async () => {
  const auth = store({
    async bootstrap() { this.initialized = true; throw new Error('no session') }
  })
  const guard = createAuthGuard(auth)

  assert.deepEqual(
    await guard({
      path: '/dashboard-example',
      fullPath: '/dashboard-example',
      meta: { allowDashboardToken: true },
      query: {}
    }),
    { path: '/login', query: { redirect: '/dashboard-example' } }
  )
})
