import {
  CopyOutlined, CustomerServiceOutlined, DeleteOutlined, EditOutlined, HistoryOutlined,
  MessageOutlined, PlusOutlined, RightOutlined, RobotOutlined, SendOutlined,
  ShoppingOutlined, StopOutlined, UpOutlined, UserOutlined,
} from '@ant-design/icons'
import { Alert, App, Button, Drawer, Empty, Input, Modal, Popconfirm, Space, Spin, Tag, Tooltip, Typography } from 'antd'
import { useCallback, useEffect, useRef, useState } from 'react'
import Markdown from 'react-markdown'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { askStream } from '../api/chatStream'
import {
  changeNames, money, shortTime, statusColors, statusNames, supportApi,
  type ChangeAction, type Confirmation, type Order,
} from '../api/commerce'
import { normalizeError } from '../api/errors'
import { AttachmentUploader } from '../components/AttachmentGallery'
import { MessageFeedbackBar } from '../components/MessageFeedbackBar'
import { OrderChangeDialog } from '../components/OrderChange'
import { useAuthStore } from '../store/auth'
import type { ChatMessage, ChatSessionMeta, MessageFeedback } from '../types/api'
import {
  mergeLatestHistory, mergeServerSessions, prependOlderMessages,
  readActiveSessionId, setActiveSessionFor, summarizeTitle,
} from '../utils/sessions'

const starters = [
  '订单号在哪里可以查到？',
  '如何申请退货退款？',
  '退款一般多久到账？',
  '优惠券为什么不生效？',
]

interface ChatNavState {
  prefill?: string
  autoSend?: boolean
}

function makeDraftSession(id: string = crypto.randomUUID(), title = '新会话'): ChatSessionMeta {
  return { session_id: id, title, updated_at: new Date().toISOString(), persisted: false }
}

export function SupportChat() {
  const user = useAuthStore((state) => state.user?.username) ?? ''
  const location = useLocation()
  const navigate = useNavigate()
  const { message } = App.useApp()

  const [initialState] = useState(() => {
    const savedId = readActiveSessionId(user)
    const draft = makeDraftSession(savedId ?? crypto.randomUUID())
    return { sessionId: draft.session_id, draft }
  })

  const [sessions, setSessions] = useState<ChatSessionMeta[]>([initialState.draft])
  const [sessionsLoading, setSessionsLoading] = useState(true)
  const [session, setSession] = useState<string>(initialState.sessionId)
  const [drawerOpen, setDrawerOpen] = useState(false)
  const [renaming, setRenaming] = useState<{ id: string; title: string; persisted: boolean }>()
  const [mutatingSession, setMutatingSession] = useState(false)
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [hasMore, setHasMore] = useState(false)
  const [nextBeforeId, setNextBeforeId] = useState<number | null>(null)
  const [loadingOlder, setLoadingOlder] = useState(false)
  const [confirmations, setConfirmations] = useState<Confirmation[]>([])
  const [recentOrders, setRecentOrders] = useState<Order[]>([])
  const [options, setOptions] = useState<string[]>([])
  const [draft, setDraft] = useState('')
  const [inFlight, setInFlight] = useState('')
  const [partial, setPartial] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [orderAction, setOrderAction] = useState<{ order_id: string; action: ChangeAction }>()
  const [confirming, setConfirming] = useState<string>()
  const [confirmAttachments, setConfirmAttachments] = useState<Record<string, string[]>>({})
  const pending = useRef<AbortController | null>(null)
  const scroll = useRef<HTMLDivElement>(null)
  const action = useRef<string | null>(null)
  const autoScrollRef = useRef(true)
  const sessionRef = useRef(session)
  const hasPrefillRef = useRef(Boolean((location.state as ChatNavState | null)?.prefill))

  useEffect(() => {
    sessionRef.current = session
  }, [session])

  const refreshOrders = useCallback(async () => {
    try {
      const list = await supportApi.orders()
      setRecentOrders(list.slice(0, 4))
    } catch {
      /* non-blocking quick rail */
    }
  }, [])

  const syncServerSessions = useCallback(async (signal?: AbortSignal) => {
    try {
      const items = await supportApi.sessions(30, signal)
      if (signal?.aborted) return
      const activeId = sessionRef.current
      setSessions((prev) => {
        const currentDraft = prev.find((item) => item.session_id === activeId && !item.persisted)
        const merged = mergeServerSessions(items, currentDraft)
        if (merged.length === 0) return [makeDraftSession(activeId)]
        return merged
      })
    } catch {
      /* keep current list if sessions endpoint temporarily fails */
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void supportApi.sessions(30, controller.signal).then((items) => {
      if (controller.signal.aborted) return
      const currentId = sessionRef.current
      const existsOnServer = items.some((item) => item.session_id === currentId)
      if (existsOnServer) {
        setSessions(mergeServerSessions(items))
      } else if (items.length > 0 && !hasPrefillRef.current && !pending.current) {
        setSessions(mergeServerSessions(items))
        setSession(items[0].session_id)
      } else {
        setSessions(mergeServerSessions(items, makeDraftSession(currentId)))
      }
    }).catch(() => {
      /* fallback gracefully to current draft session */
    }).finally(() => {
      if (!controller.signal.aborted) setSessionsLoading(false)
    })
    return () => controller.abort()
  }, [user])

  useEffect(() => {
    let active = true
    void supportApi.orders().then((list) => {
      if (active) setRecentOrders(list.slice(0, 4))
    }).catch(() => { /* non-blocking quick rail */ })
    return () => { active = false }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    autoScrollRef.current = true
    setActiveSessionFor(user, session)
    supportApi.history(session, controller.signal).then((history) => {
      if (!controller.signal.aborted && !pending.current) {
        setMessages((prev) => mergeLatestHistory(prev, history.messages))
        setConfirmations(history.confirmations)
        setHasMore(Boolean(history.has_more))
        setNextBeforeId(history.next_before_id ?? null)
      }
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) setError(normalizeError(failure).message)
    })
    return () => {
      controller.abort()
      pending.current?.abort()
      pending.current = null
    }
  }, [session, user])

  useEffect(() => {
    if (!autoScrollRef.current) return
    scroll.current?.scrollTo({ top: scroll.current.scrollHeight, behavior: 'smooth' })
  }, [messages, partial, inFlight, confirmations])

  async function loadOlderMessages() {
    if (!hasMore || nextBeforeId === null || loadingOlder || pending.current) return
    setLoadingOlder(true)
    autoScrollRef.current = false
    const container = scroll.current
    const prevHeight = container?.scrollHeight ?? 0
    const prevTop = container?.scrollTop ?? 0
    try {
      const older = await supportApi.history(session, undefined, { beforeId: nextBeforeId, limit: 20 })
      setMessages((current) => prependOlderMessages(current, older.messages))
      setHasMore(Boolean(older.has_more))
      setNextBeforeId(older.next_before_id ?? null)
      requestAnimationFrame(() => {
        if (scroll.current) {
          scroll.current.scrollTop = prevTop + (scroll.current.scrollHeight - prevHeight)
        }
      })
    } catch (failure) {
      setError(normalizeError(failure).message)
    } finally {
      setLoadingOlder(false)
    }
  }

  const send = useCallback(async (question: string) => {
    const text = question.trim()
    if (!text || pending.current || action.current) return
    const controller = new AbortController()
    pending.current = controller
    autoScrollRef.current = true
    setDraft('')
    setError('')
    setNotice('')
    setPartial('')
    setOptions([])
    setInFlight(text)
    const userClientKey = `local-u-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`
    const botClientKey = `local-a-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`

    setSessions((prev) => {
      const existing = prev.find((item) => item.session_id === session)
      const nowIso = new Date().toISOString()
      const nextItem: ChatSessionMeta = existing
        ? {
            ...existing,
            title: existing.title === '新会话' || existing.title === '默认会话' ? summarizeTitle(text) : existing.title,
            preview: text.slice(0, 42),
            updated_at: nowIso,
          }
        : { session_id: session, title: summarizeTitle(text), preview: text.slice(0, 42), updated_at: nowIso, persisted: false }
      return [nextItem, ...prev.filter((item) => item.session_id !== session)]
    })

    try {
      const useStream = import.meta.env.VITE_CHAT_STREAM !== 'false'
      const response = useStream
        ? await askStream(text, session, controller.signal, (delta) => setPartial((current) => current + delta))
        : await supportApi.chat(session, text, controller.signal)
      if (controller.signal.aborted) return
      if (response.history_saved === false) {
        setNotice(response.answer)
        return
      }
      setOptions(response.clarification ?? [])
      setOrderAction(response.order_action ?? undefined)
      setInFlight('')
      setPartial('')
      const nowIso = new Date().toISOString()
      setMessages((current) => [
        ...current,
        { id: -Date.now(), role: 'user', content: text, created_at: nowIso, clientKey: userClientKey },
        {
          id: -Date.now() - 1, role: 'assistant', content: response.answer, created_at: nowIso,
          references: response.references, clientKey: botClientKey,
        },
      ])
      if (response.confirmation) {
        const preview = response.confirmation
        setConfirmations((current) => [preview, ...current.filter((item) => item.status === 'processing')])
      }
      const persisted = await supportApi.history(session, controller.signal)
      if (!controller.signal.aborted) {
        setMessages((prev) => mergeLatestHistory(prev, persisted.messages))
        setConfirmations(persisted.confirmations)
        setHasMore((prevHasMore) => prevHasMore || Boolean(persisted.has_more))
        setNextBeforeId((prevCursor) => prevCursor ?? persisted.next_before_id ?? null)
        void syncServerSessions(controller.signal)
      }
    } catch (failure) {
      if (controller.signal.aborted) {
        if (pending.current === controller) setNotice('已停止接收。刷新页面可查看已保存的回复。')
      } else {
        setError(normalizeError(failure).message)
      }
    } finally {
      if (pending.current === controller) {
        pending.current = null
        setInFlight('')
        setPartial('')
      }
    }
  }, [session, syncServerSessions])

  useEffect(() => {
    const state = location.state as ChatNavState | null
    if (!state?.prefill) return
    const text = state.prefill
    const autoSend = Boolean(state.autoSend)
    navigate(location.pathname, { replace: true, state: null })
    queueMicrotask(() => {
      if (autoSend) void send(text)
      else setDraft(text)
    })
  }, [location.pathname, location.state, navigate, send])

  function selectSession(nextId: string) {
    if (action.current || nextId === session) {
      setDrawerOpen(false)
      return
    }
    pending.current?.abort()
    autoScrollRef.current = true
    setInFlight('')
    setPartial('')
    setError('')
    setNotice('')
    setOptions([])
    setOrderAction(undefined)
    setMessages([])
    setHasMore(false)
    setNextBeforeId(null)
    setConfirmations([])
    setSession(nextId)
    setDrawerOpen(false)
  }

  function newSession() {
    if (action.current) return
    pending.current?.abort()
    const fresh = makeDraftSession()
    autoScrollRef.current = true
    setInFlight('')
    setPartial('')
    setError('')
    setNotice('')
    setDraft('')
    setMessages([])
    setHasMore(false)
    setNextBeforeId(null)
    setConfirmations([])
    setOptions([])
    setOrderAction(undefined)
    setSessions((prev) => [fresh, ...prev.filter((item) => item.persisted)])
    setSession(fresh.session_id)
    setDrawerOpen(false)
  }

  async function deleteSession(target: ChatSessionMeta) {
    if (action.current || mutatingSession) return
    setMutatingSession(true)
    try {
      if (target.persisted) {
        await supportApi.deleteSession(target.session_id)
        void message.success('会话已删除')
      }
      const remaining = sessions.filter((item) => item.session_id !== target.session_id)
      if (remaining.length === 0) {
        const fresh = makeDraftSession()
        setSessions([fresh])
        setMessages([])
        setHasMore(false)
        setNextBeforeId(null)
        setConfirmations([])
        setSession(fresh.session_id)
      } else {
        setSessions(remaining)
        if (target.session_id === session) {
          selectSession(remaining[0].session_id)
        }
      }
    } catch (failure) {
      setError(normalizeError(failure).message)
    } finally {
      setMutatingSession(false)
    }
  }

  async function saveRename() {
    if (!renaming || mutatingSession) return
    const trimmed = renaming.title.trim()
    if (!trimmed) return
    const targetTitle = trimmed.slice(0, 60)
    setMutatingSession(true)
    try {
      if (renaming.persisted) {
        const updated = await supportApi.renameSession(renaming.id, targetTitle)
        setSessions((prev) => prev.map((item) => item.session_id === renaming.id ? { ...updated, persisted: true } : item))
        void message.success('会话已重命名')
      } else {
        setSessions((prev) => prev.map((item) => item.session_id === renaming.id ? { ...item, title: targetTitle } : item))
      }
      setRenaming(undefined)
    } catch (failure) {
      setError(normalizeError(failure).message)
    } finally {
      setMutatingSession(false)
    }
  }

  async function decide(confirmation: Confirmation, accepted: boolean) {
    if (action.current || pending.current) return
    action.current = confirmation.id
    setConfirming(confirmation.id)
    setError('')
    setNotice('')
    try {
      let result: Confirmation
      const attachmentIds = accepted && confirmation.kind === 'after_sales'
        ? (confirmAttachments[confirmation.id] ?? [])
        : undefined
      try {
        result = await supportApi.confirm(confirmation.id, accepted, attachmentIds)
      } catch (failure) {
        result = await supportApi.status(confirmation.id).catch(() => { throw failure })
      }
      setConfirmations((current) => current.map((item) => item.id === result.id ? result : item))
      if (result.status === 'completed' || result.status === 'cancelled' || result.status === 'expired') {
        setConfirmAttachments((prev) => {
          const next = { ...prev }
          delete next[confirmation.id]
          return next
        })
      }
      if (result.status === 'completed') {
        void refreshOrders()
        if (confirmation.kind === 'order_change') setNotice('订单变更已提交，请到「我的订单」查看最新进度。')
        else setNotice(result.result?.id ? `售后单 ${result.result.id} 已提交，可到「售后与人工」查看进度。`
          : `人工客服工单 #${result.result?.ticket_id} 已创建。`)
      } else if (result.status === 'processing') setNotice('结果正在同步，稍后点击「查询并重试」可继续核对同一笔申请。')
      else if (result.status === 'cancelled') setNotice('已取消本次操作。')
      else if (result.status === 'expired') setNotice('确认已过期，请重新发起申请。')
      else if (result.status === 'failed') setError(result.result?.message ?? '操作未完成，请重新检查。')
    } catch (failure) {
      setError(normalizeError(failure).message)
    } finally {
      action.current = null
      setConfirming(undefined)
    }
  }

  const copyContent = (text: string) => {
    void navigator.clipboard.writeText(text).then(
      () => message.success('已复制内容'),
      () => message.error('复制失败，请手动选中复制'),
    )
  }

  const updateMessageFeedback = (messageId: number, next: MessageFeedback | null) => {
    setMessages((current) => current.map((item) => item.id === messageId ? { ...item, feedback: next } : item))
  }

  const sessionListContent = (
    <>
      <div className="session-rail-header">
        <h2>历史会话（{sessions.length}）</h2>
        <Button size="small" type="primary" ghost icon={<PlusOutlined />} onClick={newSession} disabled={Boolean(confirming)}>
          新建
        </Button>
      </div>
      <div className="session-rail-list">
        {sessionsLoading && sessions.length <= 1 ? (
          <div style={{ padding: 20, textAlign: 'center' }}><Spin size="small" /></div>
        ) : (
          sessions.map((item) => {
            const isCurrent = item.session_id === session
            return (
              <div
                key={item.session_id}
                role="button"
                tabIndex={0}
                className={`session-item ${isCurrent ? 'active' : ''}`}
                onClick={() => selectSession(item.session_id)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault()
                    selectSession(item.session_id)
                  }
                }}
              >
                <div className="session-item-meta">
                  <span className="session-item-title">{item.title}</span>
                  <span className="session-item-sub">
                    {item.preview || (item.persisted ? shortTime(item.updated_at) : '草稿 · 发送后保存')}
                  </span>
                </div>
                <div className="session-item-actions" onClick={(e) => e.stopPropagation()}>
                  <Tooltip title="重命名">
                    <Button
                      type="text"
                      size="small"
                      disabled={mutatingSession}
                      icon={<EditOutlined />}
                      onClick={() => setRenaming({ id: item.session_id, title: item.title, persisted: Boolean(item.persisted) })}
                    />
                  </Tooltip>
                  <Popconfirm
                    title={item.persisted ? '删除此会话？' : '移除此草稿？'}
                    description={item.persisted
                      ? '将删除该会话聊天记录并取消待确认卡，已提交订单和售后不受影响。'
                      : '移除当前未发送的新会话草稿。'}
                    okText="确认"
                    cancelText="取消"
                    onConfirm={() => void deleteSession(item)}
                  >
                    <Button type="text" size="small" danger disabled={mutatingSession} icon={<DeleteOutlined />} />
                  </Popconfirm>
                </div>
              </div>
            )
          })
        )}
      </div>
    </>
  )

  const activeConfirmations = confirmations.filter((item) => item.status === 'pending' || item.status === 'processing')

  return (
    <div className="commerce-chat with-sessions">
      <aside className="session-rail" aria-label="会话列表">
        {sessionListContent}
      </aside>

      <section className="conversation-panel">
        <div className="conversation-header">
          <div>
            <h1>客服对话</h1>
            <p>支持政策问答、实时订单/物流查询、自助改址改规格与售后办理。</p>
          </div>
          <Space>
            <Button icon={<HistoryOutlined />} onClick={() => setDrawerOpen(true)}>会话列表</Button>
            <Button type="primary" ghost icon={<PlusOutlined />} onClick={newSession} disabled={Boolean(confirming)}>新会话</Button>
          </Space>
        </div>

        <div className="conversation-scroll" ref={scroll} role="log" aria-label="会话消息" aria-live="polite">
          {hasMore && nextBeforeId !== null && (
            <div className="load-older-bar">
              <Button
                size="small"
                shape="round"
                icon={<UpOutlined />}
                loading={loadingOlder}
                disabled={Boolean(inFlight)}
                onClick={() => void loadOlderMessages()}
              >
                加载更早消息
              </Button>
            </div>
          )}

          {!messages.length && !inFlight && (
            <div className="conversation-empty">
              <div className="conversation-mark"><MessageOutlined /></div>
              <Typography.Title level={4} style={{ marginBottom: 6 }}>你好，有什么可以帮你？</Typography.Title>
              <Typography.Text type="secondary">可以直接提问，或在右侧点击近期订单一键查询物流与售后。</Typography.Text>
              <div className="starter-grid">
                {starters.map((question) => (
                  <Button key={question} className="starter-chip" onClick={() => void send(question)}>
                    {question}
                  </Button>
                ))}
              </div>
            </div>
          )}

          {messages.map((item) => {
            const isUser = item.role === 'user'
            return (
              <div key={item.clientKey ?? `msg-${item.id}`} className={`turn-row ${isUser ? 'user' : 'assistant'}`}>
                <div className="turn-avatar" aria-hidden="true">
                  {isUser ? <UserOutlined /> : <RobotOutlined />}
                </div>
                <div className="turn-body">
                  <div className="turn-meta">
                    <span>{isUser ? '你' : '智能客服'}</span>
                    {item.created_at && <span>{shortTime(item.created_at)}</span>}
                    {!isUser && (
                      <>
                        <Button
                          type="text"
                          size="small"
                          className="turn-copy-btn"
                          icon={<CopyOutlined />}
                          onClick={() => copyContent(item.content)}
                        >
                          复制
                        </Button>
                        {item.id > 0 && (
                          <MessageFeedbackBar
                            messageId={item.id}
                            feedback={item.feedback}
                            onChange={(next) => updateMessageFeedback(item.id, next)}
                          />
                        )}
                      </>
                    )}
                  </div>
                  <div className="turn-content">
                    {isUser ? item.content : (
                      <div className="turn-markdown">
                        <Markdown>{item.content}</Markdown>
                      </div>
                    )}
                  </div>
                  {Boolean(item.references?.length) && (
                    <details className="sources-box">
                      <summary>知识出处（{item.references?.length} 条）</summary>
                      <div className="sources-list">
                        {item.references?.map((reference) => (
                          <div key={reference.source_id} className="source-item">
                            <strong>{reference.title}</strong>
                            <p>{reference.steps}</p>
                            <small>
                              {reference.source_name} · 版本 {reference.source_version}
                              {reference.source_location ? ` · ${reference.source_location}` : ''}
                            </small>
                          </div>
                        ))}
                      </div>
                    </details>
                  )}
                </div>
              </div>
            )
          })}

          {inFlight && (
            <>
              <div className="turn-row user">
                <div className="turn-avatar" aria-hidden="true"><UserOutlined /></div>
                <div className="turn-body">
                  <div className="turn-meta"><span>你</span></div>
                  <div className="turn-content">{inFlight}</div>
                </div>
              </div>
              <div className="turn-row assistant">
                <div className="turn-avatar" aria-hidden="true"><RobotOutlined /></div>
                <div className="turn-body">
                  <div className="turn-meta"><span>智能客服</span></div>
                  <div className="turn-content">
                    {partial ? (
                      <div className="turn-markdown"><Markdown>{partial}</Markdown></div>
                    ) : (
                      <span className="thinking-dots" role="status">
                        <span /><span /><span /> 正在查询并核对信息…
                      </span>
                    )}
                  </div>
                </div>
              </div>
            </>
          )}

          {options.length > 0 && (
            <div className="clarification-bar">
              <Typography.Text type="secondary" style={{ display: 'block', fontSize: 12, marginBottom: 8 }}>
                快捷选择继续办理：
              </Typography.Text>
              <Space wrap>
                {options.map((option) => (
                  <Button key={option} size="small" onClick={() => void send(option)}>{option}</Button>
                ))}
              </Space>
            </div>
          )}

          {!messages.length && !inFlight && !user && <Empty description="请先登录" />}
        </div>

        <div className="conversation-composer">
          {error && <Alert type="error" showIcon closable onClose={() => setError('')} title={error} />}
          {notice && <Alert type="info" showIcon closable onClose={() => setNotice('')} title={notice} />}
          <form onSubmit={(event) => { event.preventDefault(); void send(draft) }}>
            <Input.TextArea
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              aria-label="输入消息"
              placeholder="输入订单号或直接描述你的问题（Enter 发送，Shift+Enter 换行）"
              autoSize={{ minRows: 2, maxRows: 5 }}
              maxLength={2000}
              onKeyDown={(event) => {
                if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault()
                  void send(draft)
                }
              }}
            />
            <div className="composer-actions">
              <Space>
                <Button
                  type="text"
                  icon={<CustomerServiceOutlined />}
                  disabled={Boolean(inFlight || confirming)}
                  onClick={() => void send('转人工')}
                >
                  转人工
                </Button>
                <span className="composer-hint">高风险变更均需确认卡二次核对</span>
              </Space>
              {inFlight ? (
                <Button danger icon={<StopOutlined />} onClick={() => pending.current?.abort()}>停止生成</Button>
              ) : (
                <Button type="primary" htmlType="submit" icon={<SendOutlined />} disabled={!draft.trim() || Boolean(confirming)}>
                  发送
                </Button>
              )}
            </div>
          </form>
        </div>
      </section>

      {orderAction && (
        <OrderChangeDialog
          orderId={orderAction.order_id}
          action={orderAction.action}
          session={session}
          onClose={() => setOrderAction(undefined)}
          onDone={() => {
            void refreshOrders()
            void supportApi.history(session).then((h) => setConfirmations(h.confirmations))
          }}
        />
      )}

      <aside className="conversation-side">
        {activeConfirmations.map((item) => (
          <section className="workspace-card confirmation-panel" key={item.id}>
            <div className="workspace-card-head">
              <h2>{item.kind === 'handoff' ? '人工转接确认' : item.kind === 'order_change' ? '订单变更确认' : '售后申请确认'}</h2>
              <Tag color={item.status === 'processing' ? 'processing' : 'warning'} style={{ marginInlineEnd: 0 }}>
                {item.status === 'processing' ? '同步中' : '待确认'}
              </Tag>
            </div>
            <p>{item.summary}</p>
            {item.kind === 'after_sales' && item.status === 'pending' && (
              <AttachmentUploader
                value={confirmAttachments[item.id] ?? []}
                disabled={Boolean(confirming || inFlight)}
                onChange={(next) => setConfirmAttachments((prev) => ({ ...prev, [item.id]: next }))}
              />
            )}
            <Space wrap>
              <Button
                type="primary"
                loading={confirming === item.id}
                disabled={Boolean(inFlight || (confirming && confirming !== item.id))}
                onClick={() => void decide(item, true)}
              >
                {item.status === 'processing' ? '查询并重试' : '确认提交'}
              </Button>
              {item.status === 'pending' && (
                <Button disabled={Boolean(confirming || inFlight)} onClick={() => void decide(item, false)}>
                  取消
                </Button>
              )}
            </Space>
          </section>
        ))}

        <section className="workspace-card">
          <div className="workspace-card-head">
            <h2><ShoppingOutlined /> 我的近期订单</h2>
            <Link to="/orders" style={{ fontSize: 12 }}>全部</Link>
          </div>
          {recentOrders.length === 0 ? (
            <Typography.Text type="secondary" style={{ fontSize: 12.5 }}>暂无订单记录</Typography.Text>
          ) : (
            <div className="quick-orders-list">
              {recentOrders.map((order) => (
                <div key={order.id} className="quick-order-card">
                  <div className="quick-order-top">
                    <span className="quick-order-id">{order.id}</span>
                    <Tag color={statusColors[order.status] ?? 'default'} style={{ marginInlineEnd: 0 }}>
                      {statusNames[order.status] ?? order.status}
                    </Tag>
                  </div>
                  <div className="quick-order-items">
                    {order.items.map((item) => `${item.name} ×${item.quantity}`).join('、')} · {money(order.total_cents)}
                  </div>
                  <div className="quick-order-actions">
                    <Button
                      size="small"
                      disabled={Boolean(inFlight || confirming)}
                      onClick={() => void send(`帮我查一下订单 ${order.id} 的物流`)}
                    >
                      查物流
                    </Button>
                    <Button
                      size="small"
                      disabled={Boolean(inFlight || confirming)}
                      onClick={() => void send(`订单 ${order.id} 可以申请售后吗？`)}
                    >
                      问售后
                    </Button>
                    {(order.allowed_actions ?? []).slice(0, 2).map((act) => (
                      <Button
                        key={act}
                        size="small"
                        type="dashed"
                        disabled={Boolean(inFlight || confirming)}
                        onClick={() => setOrderAction({ order_id: order.id, action: act })}
                      >
                        {changeNames[act]}
                      </Button>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </section>

        <section className="workspace-card">
          <div className="workspace-card-head">
            <h2>业务快捷入口</h2>
          </div>
          <div className="quick-links">
            <Link to="/orders" className="quick-link-item">
              <span>我的订单与物流</span>
              <RightOutlined />
            </Link>
            <Link to="/aftersales" className="quick-link-item">
              <span>售后进度与人工工单</span>
              <RightOutlined />
            </Link>
          </div>
        </section>
      </aside>

      <Drawer title="会话列表" placement="left" size={280} open={drawerOpen} onClose={() => setDrawerOpen(false)} styles={{ body: { padding: 0, display: 'flex', flexDirection: 'column' } }}>
        {sessionListContent}
      </Drawer>

      <Modal
        title="重命名会话"
        open={Boolean(renaming)}
        onCancel={() => setRenaming(undefined)}
        onOk={() => void saveRename()}
        confirmLoading={mutatingSession}
        okText="保存"
        cancelText="取消"
      >
        <Input
          value={renaming?.title ?? ''}
          maxLength={60}
          placeholder="输入会话名称（最多 60 字）"
          onChange={(event) => setRenaming((prev) => prev ? { ...prev, title: event.target.value } : prev)}
          onPressEnter={() => void saveRename()}
        />
      </Modal>
    </div>
  )
}
