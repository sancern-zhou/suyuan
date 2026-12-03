const SOURCE_LABELS = Object.freeze({
  web: 'Web',
  knowledge_qa: '知识库',
  social: '微信'
})

const CATALOG_FIELDS = Object.freeze([
  'source',
  'client_channel',
  'owner_user_id',
  'owner_username',
  'owner_display_name',
  'read_only_on_web'
])

const ADMIN_ROLE_CODE = 'SUYUAN_ADMIN'

export function isAdminUser(user = {}) {
  return user?.isAdmin === true
    || user?.admin === true
    || (Array.isArray(user?.roleCodes) && user.roleCodes.includes(ADMIN_ROLE_CODE))
}

export function preserveCatalogFields(existing = {}, incoming = {}) {
  const merged = { ...existing, ...incoming }
  for (const key of CATALOG_FIELDS) {
    if (incoming[key] == null && existing[key] != null) merged[key] = existing[key]
  }
  return merged
}

export function historyRowLabels(session = {}, isAdmin = false) {
  const ownerIdentity = session.owner_username || session.owner_user_id || ''
  const ownerName = session.owner_display_name || ownerIdentity
  const owner = isAdmin && ownerName
    ? (ownerIdentity ? `${ownerName}（${ownerIdentity}）` : ownerName)
    : ''

  const sourceLabel = (session.mode || session.metadata?.mode) === 'assistant' && session.source === 'web'
    ? '助手' : (SOURCE_LABELS[session.source] || session.source || 'Web')

  return {
    source: session.client_channel === 'app' ? 'App' : sourceLabel,
    owner,
    readOnly: session.read_only_on_web === true
  }
}

export function sessionOwnerName(session = {}) {
  return String(
    session.owner_display_name
    || session.owner_username
    || session.owner_user_id
    || ''
  ).trim()
}

export function sidebarOwnerBadge(
  session = {},
  currentUserId = '',
  { includeCurrentUser = false } = {}
) {
  const ownerId = String(session.owner_user_id || '').trim()
  if (!includeCurrentUser && currentUserId && ownerId === String(currentUserId).trim()) return ''
  return sessionOwnerName(session)
}
