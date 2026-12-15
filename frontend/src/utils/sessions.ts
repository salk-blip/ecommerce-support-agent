import type { ChatMessage, ChatSessionMeta } from '../types/api'

const SESSION_ID_PATTERN = /^[\w-]{1,100}$/
const MAX_LOCAL_SESSIONS = 30

function listKey(user: string) {
  return `commerce.sessions.${user}`
}

function activeKey(user: string) {
  return `commerce.conversation.${user}`
}

export function isValidSessionId(id: string | null | undefined): id is string {
  return Boolean(id && SESSION_ID_PATTERN.test(id))
}

export function readActiveSessionId(user: string): string | null {
  if (!user) return null
  try {
    const stored = localStorage.getItem(activeKey(user))
    return isValidSessionId(stored) ? stored : null
  } catch {
    return null
  }
}

export function readLocalSessions(user: string): ChatSessionMeta[] {
  if (!user) return []
  try {
    const raw = localStorage.getItem(listKey(user))
    const parsed = raw ? (JSON.parse(raw) as unknown) : []
    const valid = Array.isArray(parsed)
      ? parsed.filter((item): item is ChatSessionMeta =>
        Boolean(item && typeof item === 'object'
          && isValidSessionId((item as ChatSessionMeta).session_id)
          && typeof (item as ChatSessionMeta).title === 'string'
          && typeof (item as ChatSessionMeta).updated_at === 'string'))
      : []
    const legacy = localStorage.getItem(activeKey(user))
    if (isValidSessionId(legacy) && !valid.some((item) => item.session_id === legacy)) {
      valid.unshift({
        session_id: legacy,
        title: '默认会话',
        updated_at: new Date().toISOString(),
      })
    }
    return valid.sort((a, b) => b.updated_at.localeCompare(a.updated_at)).slice(0, MAX_LOCAL_SESSIONS)
  } catch {
    return []
  }
}

export function writeLocalSessions(user: string, sessions: ChatSessionMeta[]) {
  if (!user) return
  try {
    const trimmed = sessions
      .filter((item) => isValidSessionId(item.session_id))
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at))
      .slice(0, MAX_LOCAL_SESSIONS)
    localStorage.setItem(listKey(user), JSON.stringify(trimmed))
  } catch {
    /* browser storage is optional */
  }
}

export function activeSessionFor(user: string): { sessionId: string; sessions: ChatSessionMeta[] } {
  const sessions = readLocalSessions(user)
  const stored = readActiveSessionId(user)
  if (stored) {
    if (!sessions.some((item) => item.session_id === stored)) {
      const next = [{ session_id: stored, title: '新会话', updated_at: new Date().toISOString(), persisted: false }, ...sessions]
      writeLocalSessions(user, next)
      return { sessionId: stored, sessions: next }
    }
    return { sessionId: stored, sessions }
  }
  if (sessions.length > 0) {
    setActiveSessionFor(user, sessions[0].session_id)
    return { sessionId: sessions[0].session_id, sessions }
  }
  const freshId = crypto.randomUUID()
  const fresh: ChatSessionMeta = { session_id: freshId, title: '新会话', updated_at: new Date().toISOString(), persisted: false }
  writeLocalSessions(user, [fresh])
  setActiveSessionFor(user, freshId)
  return { sessionId: freshId, sessions: [fresh] }
}

export function setActiveSessionFor(user: string, sessionId: string) {
  if (!user || !isValidSessionId(sessionId)) return
  try {
    localStorage.setItem(activeKey(user), sessionId)
  } catch {
    /* optional */
  }
}

export function summarizeTitle(text: string) {
  const compact = text.replace(/\s+/g, ' ').trim()
  if (!compact) return '新会话'
  return compact.length > 20 ? `${compact.slice(0, 20)}…` : compact
}

export function upsertLocalSession(
  user: string,
  sessions: ChatSessionMeta[],
  sessionId: string,
  patch: Partial<Pick<ChatSessionMeta, 'title' | 'preview' | 'updated_at' | 'persisted'>>,
): ChatSessionMeta[] {
  const now = patch.updated_at ?? new Date().toISOString()
  const existing = sessions.find((item) => item.session_id === sessionId)
  const updated: ChatSessionMeta = existing
    ? {
        ...existing,
        title: patch.title ?? existing.title,
        preview: patch.preview ?? existing.preview,
        updated_at: now,
        persisted: patch.persisted ?? existing.persisted,
      }
    : {
        session_id: sessionId,
        title: patch.title ?? '新会话',
        preview: patch.preview,
        updated_at: now,
        persisted: patch.persisted ?? false,
      }
  const next = [updated, ...sessions.filter((item) => item.session_id !== sessionId)]
  writeLocalSessions(user, next)
  return next
}

export function removeLocalSession(user: string, sessions: ChatSessionMeta[], sessionId: string): ChatSessionMeta[] {
  const next = sessions.filter((item) => item.session_id !== sessionId)
  writeLocalSessions(user, next)
  return next
}

export function mergeServerSessions(
  serverItems: ChatSessionMeta[],
  activeDraft?: ChatSessionMeta,
): ChatSessionMeta[] {
  const normalized = serverItems.map((item) => ({ ...item, persisted: true }))
  const serverIds = new Set(normalized.map((item) => item.session_id))
  const list = activeDraft && !serverIds.has(activeDraft.session_id)
    ? [{ ...activeDraft, persisted: false }, ...normalized]
    : normalized
  return list.sort((a, b) => b.updated_at.localeCompare(a.updated_at))
}

export function prependOlderMessages(current: ChatMessage[], older: ChatMessage[]): ChatMessage[] {
  const existingIds = new Set(current.filter((item) => item.id > 0).map((item) => item.id))
  const uniqueOlder = older
    .filter((item) => !existingIds.has(item.id))
    .map((item) => ({ ...item, clientKey: item.clientKey ?? `msg-${item.id}` }))
  return [...uniqueOlder, ...current]
}

export function mergeLatestHistory(previous: ChatMessage[], latest: ChatMessage[]): ChatMessage[] {
  const previousKeys = new Map<string, string[]>()
  for (const item of previous) {
    const signature = `${item.role}::${item.content}`
    const queue = previousKeys.get(signature) ?? []
    queue.push(item.clientKey ?? `msg-${item.id}`)
    previousKeys.set(signature, queue)
  }
  const latestWithKeys = latest.map((item) => {
    const signature = `${item.role}::${item.content}`
    const queue = previousKeys.get(signature)
    const reused = queue?.shift()
    return { ...item, clientKey: reused ?? `msg-${item.id}` }
  })
  const firstLatestId = latestWithKeys.find((item) => item.id > 0)?.id
  if (firstLatestId === undefined) return latestWithKeys
  const preservedOlder = previous.filter((item) => item.id > 0 && item.id < firstLatestId)
  return [...preservedOlder, ...latestWithKeys]
}
