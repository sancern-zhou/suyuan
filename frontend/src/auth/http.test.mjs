import assert from 'node:assert/strict'
import test from 'node:test'

import { createAuthFetch, gatewayUrl } from './http.js'


function sessionStorage() {
  return {
    readSession: () => ({ token: 'company-token', sysCode: 'SUYUAN' }),
    clearCalls: 0,
    clear() { this.clearCalls += 1 }
  }
}


test('internal API paths receive the gateway prefix and company headers', async () => {
  const seen = []
  const storage = sessionStorage()
  const authFetch = createAuthFetch({
    storage,
    apiBaseUrl: '/api/suyuan',
    fetchImpl: async (url, options) => {
      seen.push({ url, options })
      return new Response('{}', { status: 200 })
    }
  })
  const form = new FormData()
  form.append('file', new Blob(['data']), 'data.txt')

  await authFetch('/api/upload/chat', { method: 'POST', body: form })

  assert.equal(seen[0].url, '/api/suyuan/upload/chat')
  assert.equal(seen[0].options.headers.get('Authorization'), 'Bearer company-token')
  assert.equal(seen[0].options.headers.get('SysCode'), 'SUYUAN')
  assert.equal(seen[0].options.body, form)
  assert.equal(seen[0].options.headers.has('Content-Type'), false)
})


test('same-origin URL objects receive the gateway prefix', async () => {
  const seen = []
  const authFetch = createAuthFetch({
    storage: sessionStorage(),
    apiBaseUrl: '/api/suyuan',
    locationOrigin: 'http://localhost',
    fetchImpl: async (url) => {
      seen.push(url)
      return new Response('{}', { status: 200 })
    }
  })

  await authFetch(new URL('http://localhost/api/file-manager/list?path=reports'))

  assert.equal(seen[0], '/api/suyuan/file-manager/list?path=reports')
})


test('cross-origin URL objects require an explicit external opt-in', async () => {
  const authFetch = createAuthFetch({
    storage: sessionStorage(),
    locationOrigin: 'http://localhost',
    fetchImpl: async () => new Response('{}', { status: 200 })
  })

  await assert.rejects(
    () => authFetch(new URL('https://example.test/data')),
    /Absolute URLs require external: true/
  )
})


test('gateway prefixes are not duplicated', () => {
  assert.equal(gatewayUrl('/api/suyuan/info', '/api/suyuan'), '/api/suyuan/info')
  assert.equal(gatewayUrl('/api/info?x=1', '/api/suyuan'), '/api/suyuan/info?x=1')
})


test('server URLs already carrying the gateway prefix are not prefixed twice', () => {
  const contentUrl = '/api/suyuan/sessions/s1/resources/r1/content?preview_ticket=abc'
  assert.equal(
    gatewayUrl(contentUrl, './api/suyuan'),
    './api/suyuan/sessions/s1/resources/r1/content?preview_ticket=abc'
  )
  assert.equal(gatewayUrl(contentUrl, '/api/suyuan'), contentUrl)
  assert.equal(gatewayUrl('/api/suyuan/sessions', './api/suyuan'), './api/suyuan/sessions')
  assert.equal(gatewayUrl('/api/sessions', './api/suyuan'), './api/suyuan/sessions')
})


test('401 clears the session while 403 preserves it', async () => {
  const storage = sessionStorage()
  const statuses = [401, 403]
  const authFetch = createAuthFetch({
    storage,
    apiBaseUrl: '/api/suyuan',
    fetchImpl: async () => new Response('{}', { status: statuses.shift() })
  })

  await authFetch('/api/one')
  await authFetch('/api/two')

  assert.equal(storage.clearCalls, 1)
})


test('a delayed 401 from an old token preserves a newer session', async () => {
  let token = 'old-token'
  const storage = {
    readSession: () => ({ token, sysCode: 'SUYUAN' }),
    clearCalls: 0,
    clear() { this.clearCalls += 1 }
  }
  const authFetch = createAuthFetch({
    storage,
    apiBaseUrl: '/api/suyuan',
    fetchImpl: async () => {
      token = 'new-token'
      return new Response('{}', { status: 401 })
    }
  })

  await authFetch('/api/old-session-request')

  assert.equal(storage.clearCalls, 0)
  assert.equal(token, 'new-token')
})


test('an optional request can preserve the session on 401', async () => {
  const storage = sessionStorage()
  const authFetch = createAuthFetch({
    storage,
    apiBaseUrl: '/api/suyuan',
    fetchImpl: async () => new Response('{}', { status: 401 })
  })

  await authFetch('/api/optional-configuration', { clearOnUnauthorized: false })

  assert.equal(storage.clearCalls, 0)
})


function fakeLocation(pathname = '/assignments', search = '?tab=week', hash = '') {
  const calls = []
  return {
    calls,
    pathname,
    search,
    hash,
    assign(url) { calls.push(url) }
  }
}


test('401 sends the stale page to the login route with a redirect back', async () => {
  const storage = sessionStorage()
  const location = fakeLocation()
  const authFetch = createAuthFetch({
    storage,
    apiBaseUrl: '/api/suyuan',
    fetchImpl: async () => new Response('{}', { status: 401 }),
    loginLocation: location
  })

  await authFetch('/api/one')

  assert.equal(storage.clearCalls, 1)
  assert.deepEqual(
    location.calls,
    ['/login?redirect=' + encodeURIComponent('/assignments?tab=week')]
  )
})


test('login page 401 responses do not re-navigate', async () => {
  const storage = sessionStorage()
  const location = fakeLocation('/login', '', '')
  const authFetch = createAuthFetch({
    storage,
    apiBaseUrl: '/api/suyuan',
    fetchImpl: async () => new Response('{}', { status: 401 }),
    loginLocation: location
  })

  await authFetch('/api/one')

  assert.equal(storage.clearCalls, 1)
  assert.equal(location.calls.length, 0)
})


test('a newer session is neither cleared nor redirected by a delayed 401', async () => {
  let token = 'old-token'
  const storage = {
    readSession: () => ({ token, sysCode: 'SUYUAN' }),
    clearCalls: 0,
    clear() { this.clearCalls += 1 }
  }
  const location = fakeLocation()
  const authFetch = createAuthFetch({
    storage,
    apiBaseUrl: '/api/suyuan',
    fetchImpl: async () => {
      token = 'new-token'
      return new Response('{}', { status: 401 })
    },
    loginLocation: location
  })

  await authFetch('/api/old-session-request')

  assert.equal(storage.clearCalls, 0)
  assert.equal(location.calls.length, 0)
})


test('explicit signed-public and external requests never receive the company token', async () => {
  const seen = []
  const authFetch = createAuthFetch({
    storage: sessionStorage(),
    apiBaseUrl: '/api/suyuan',
    fetchImpl: async (url, options) => {
      seen.push({ url, headers: options.headers })
      return new Response('{}', { status: 200 })
    }
  })

  await authFetch('/api/signed-media/file?signature=x', { public: true })
  await authFetch('https://example.test/data', { external: true })

  assert.equal(seen[0].url, '/api/suyuan/signed-media/file?signature=x')
  assert.equal(seen[0].headers.has('Authorization'), false)
  assert.equal(seen[1].url, 'https://example.test/data')
  assert.equal(seen[1].headers.has('Authorization'), false)
})


test('absolute external URLs require an explicit opt-in', async () => {
  const authFetch = createAuthFetch({
    storage: sessionStorage(),
    fetchImpl: async () => new Response('{}', { status: 200 })
  })

  await assert.rejects(() => authFetch('https://example.test/data'), /external: true/)
})


test('PUT/DELETE/PATCH requests travel as POST with a method override header', async () => {
  const seen = []
  const authFetch = createAuthFetch({
    storage: sessionStorage(),
    apiBaseUrl: '/api/suyuan',
    fetchImpl: async (url, options) => {
      seen.push({ url, options })
      return new Response('{}', { status: 200 })
    }
  })

  await authFetch('/api/admin/coordinator/quick-prompts/1', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ label: 'x' })
  })
  await authFetch('/api/admin/coordinator/quick-prompts/1', { method: 'DELETE' })
  await authFetch('/api/knowledge-bases/1/rules/2', { method: 'PATCH' })

  assert.deepEqual(
    seen.map(({ options }) => options.method),
    ['POST', 'POST', 'POST']
  )
  assert.deepEqual(
    seen.map(({ options }) => options.headers.get('X-HTTP-Method-Override')),
    ['PUT', 'DELETE', 'PATCH']
  )
  assert.equal(seen[0].options.headers.get('Content-Type'), 'application/json')
  assert.ok(seen[0].options.body)
})


test('GET/POST requests keep their method and carry no override header', async () => {
  const seen = []
  const authFetch = createAuthFetch({
    storage: sessionStorage(),
    apiBaseUrl: '/api/suyuan',
    fetchImpl: async (url, options) => {
      seen.push(options)
      return new Response('{}', { status: 200 })
    }
  })

  await authFetch('/api/project/coordinator/quick-prompts')
  await authFetch('/api/admin/coordinator/quick-prompts', { method: 'POST', body: '{}' })

  assert.equal(seen[0].method, undefined)
  assert.equal(seen[0].headers.has('X-HTTP-Method-Override'), false)
  assert.equal(seen[1].method, 'POST')
  assert.equal(seen[1].headers.has('X-HTTP-Method-Override'), false)
})


test('external requests keep the real method without override', async () => {
  const seen = []
  const authFetch = createAuthFetch({
    storage: sessionStorage(),
    fetchImpl: async (url, options) => {
      seen.push(options)
      return new Response('{}', { status: 200 })
    }
  })

  await authFetch('https://example.test/upload', { method: 'PUT', external: true })

  assert.equal(seen[0].method, 'PUT')
  assert.equal(seen[0].headers.has('X-HTTP-Method-Override'), false)
})
