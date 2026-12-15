import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  activeSessionFor, mergeLatestHistory, mergeServerSessions, prependOlderMessages,
  readLocalSessions, removeLocalSession, summarizeTitle, upsertLocalSession,
} from './sessions'

describe('session and history helpers', () => {
  let store: Map<string, string>

  beforeEach(() => {
    store = new Map<string, string>()
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => store.set(key, value),
      removeItem: (key: string) => store.delete(key),
    })
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('migrates legacy single conversation key into session list', () => {
    store.set('commerce.conversation.alice', 'legacy-session-1')
    const sessions = readLocalSessions('alice')
    expect(sessions).toHaveLength(1)
    expect(sessions[0].session_id).toBe('legacy-session-1')
    const active = activeSessionFor('alice')
    expect(active.sessionId).toBe('legacy-session-1')
  })

  it('upserts, sorts by recency, and removes sessions safely', () => {
    const first = upsertLocalSession('alice', [], 's-1', { title: '物流查询', updated_at: '2026-12-01T10:00:00.000Z' })
    const both = upsertLocalSession('alice', first, 's-2', { title: '退货政策', updated_at: '2026-12-02T10:00:00.000Z' })
    expect(both.map((s) => s.session_id)).toEqual(['s-2', 's-1'])
    const remaining = removeLocalSession('alice', both, 's-2')
    expect(remaining.map((s) => s.session_id)).toEqual(['s-1'])
    expect(summarizeTitle('这是一段超过二十个字用于测试标题截断功能的对话内容')).toMatch(/…$/)
  })

  it('merges server sessions with an unsent draft without duplicating persisted ids', () => {
    const server = [
      { session_id: 's-1', title: '已存会话', updated_at: '2026-12-04T08:00:00Z' },
    ]
    const mergedWithDraft = mergeServerSessions(server, {
      session_id: 'draft-1', title: '新会话', updated_at: '2026-12-04T09:00:00Z',
    })
    expect(mergedWithDraft.map((s) => [s.session_id, s.persisted])).toEqual([
      ['draft-1', false],
      ['s-1', true],
    ])
    const mergedDedup = mergeServerSessions(server, {
      session_id: 's-1', title: '旧草稿', updated_at: '2026-12-04T09:00:00Z',
    })
    expect(mergedDedup).toHaveLength(1)
    expect(mergedDedup[0].persisted).toBe(true)
    expect(mergedDedup[0].title).toBe('已存会话')
  })

  it('prepends older paginated messages and preserves them across latest history sync', () => {
    const current = [
      { id: 10, role: 'user', content: '新问题', created_at: null, clientKey: 'k-10' },
      { id: 11, role: 'assistant', content: '新回答', created_at: null, clientKey: 'k-11' },
    ]
    const withOlder = prependOlderMessages(current, [
      { id: 8, role: 'user', content: '老问题', created_at: null },
      { id: 10, role: 'user', content: '新问题', created_at: null },
    ])
    expect(withOlder.map((m) => m.id)).toEqual([8, 10, 11])

    const synced = mergeLatestHistory(withOlder, [
      { id: 10, role: 'user', content: '新问题', created_at: null },
      { id: 11, role: 'assistant', content: '新回答', created_at: null },
      { id: 12, role: 'user', content: '追问', created_at: null },
    ])
    expect(synced.map((m) => m.id)).toEqual([8, 10, 11, 12])
    expect(synced[1].clientKey).toBe('k-10')
  })
})
