import { CustomerServiceOutlined, MessageOutlined, PlusOutlined, SendOutlined, StopOutlined } from '@ant-design/icons'
import { Alert, Button, Empty, Input, Space, Tag, Typography } from 'antd'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { askStream } from '../api/chatStream'
import { supportApi, type Confirmation, type ChangeAction } from '../api/commerce'
import { normalizeError } from '../api/errors'
import { useAuthStore } from '../store/auth'
import type { ChatMessage } from '../types/api'

import { OrderChangeDialog } from '../components/OrderChange'

const starters = ['订单号在哪里？', '如何申请退货退款？', '退款多久到账？', '优惠券为什么不生效？']

function sessionFor(user: string) {
  try {
    const id = localStorage.getItem(`commerce.conversation.${user}`)
    if (id && /^[\w-]{1,100}$/.test(id)) return id
  } catch { /* browser storage is optional */ }
  return crypto.randomUUID()
}

export function SupportChat() {
  const user = useAuthStore((state) => state.user?.username) ?? ''
  const [session, setSession] = useState(() => sessionFor(user))
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [confirmations, setConfirmations] = useState<Confirmation[]>([])
  const [options, setOptions] = useState<string[]>([])
  const [draft, setDraft] = useState('')
  const [inFlight, setInFlight] = useState('')
  const [partial, setPartial] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [orderAction, setOrderAction] = useState<{ order_id: string; action: ChangeAction }>()
  const [confirming, setConfirming] = useState<string>()
  const pending = useRef<AbortController | null>(null)
  const scroll = useRef<HTMLDivElement>(null)
  const action = useRef<string | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    try { localStorage.setItem(`commerce.conversation.${user}`, session) } catch { /* optional */ }
    supportApi.history(session, controller.signal).then((history) => {
      if (!controller.signal.aborted && !pending.current) {
        setMessages(history.messages)
        setConfirmations(history.confirmations)
      }
    }).catch((failure: unknown) => {
      if (!controller.signal.aborted) setError(normalizeError(failure).message)
    })
    return () => { controller.abort(); pending.current?.abort(); pending.current = null }
  }, [session, user])

  useEffect(() => {
    scroll.current?.scrollTo({ top: scroll.current.scrollHeight })
  }, [messages, partial, inFlight, confirmations])

  function newSession() {
    if (action.current) return
    pending.current?.abort()
    setInFlight(''); setPartial(''); setError(''); setNotice('')
    setDraft(''); setMessages([]); setConfirmations([]); setOptions([]); setOrderAction(undefined)
    setSession(crypto.randomUUID())
  }

  async function send(question: string) {
    const text = question.trim()
    if (!text || pending.current || action.current) return
    const controller = new AbortController()
    pending.current = controller
    setDraft(''); setError(''); setNotice(''); setPartial(''); setOptions([]); setInFlight(text)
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
      setMessages((current) => [...current,
        { id: -Date.now(), role: 'user', content: text, created_at: null },
        { id: -Date.now() - 1, role: 'assistant', content: response.answer, created_at: null, references: response.references },
      ])
      if (response.confirmation) {
        const preview = response.confirmation
        setConfirmations((current) => [preview, ...current.filter((item) => item.status === 'processing')])
      }
      const persisted = await supportApi.history(session, controller.signal)
      if (!controller.signal.aborted) {
        setMessages(persisted.messages)
        setConfirmations(persisted.confirmations)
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
  }

  async function decide(confirmation: Confirmation, accepted: boolean) {
    if (action.current || pending.current) return
    action.current = confirmation.id
    setConfirming(confirmation.id); setError(''); setNotice('')
    try {
      let result: Confirmation
      try {
        result = await supportApi.confirm(confirmation.id, accepted)
      } catch (failure) {
        result = await supportApi.status(confirmation.id).catch(() => { throw failure })
      }
      setConfirmations((current) => current.map((item) => item.id === result.id ? result : item))
      if (result.status === 'completed') {
        if (confirmation.kind === 'order_change') setNotice('订单变更已提交，请到我的订单查看最新进度。')
        else setNotice(result.result?.id ? `售后单 ${result.result.id} 已提交，可到「售后与人工」查看进度。`
          : `人工客服工单 #${result.result?.ticket_id} 已创建。`)
      } else if (result.status === 'processing') setNotice('结果正在同步，稍后点击「查询并重试」可继续核对同一笔申请。')
      else if (result.status === 'cancelled') setNotice('已取消本次操作。')
      else if (result.status === 'expired') setNotice('确认已过期，请重新发起申请。')
      else if (result.status === 'failed') setError(result.result?.message ?? '操作未完成，请重新检查。')
    } catch (failure) { setError(normalizeError(failure).message) }
    finally { action.current = null; setConfirming(undefined) }
  }

  return <div className="commerce-chat">
    <section className="conversation-panel">
      <div className="conversation-header"><div><h1>客服对话</h1><p>查询订单、物流和售后进度。</p></div>
        <Button icon={<PlusOutlined />} onClick={newSession} disabled={Boolean(confirming)}>新会话</Button>
      </div>
      <div className="conversation-scroll" ref={scroll} role="log" aria-label="会话消息" aria-live="polite">
        {!messages.length && !inFlight && <div className="conversation-empty">
          <div className="conversation-mark"><MessageOutlined /></div>
          <Typography.Title level={3}>你想查询什么？</Typography.Title>
          <Space wrap>{starters.map((question) => <Button key={question} onClick={() => void send(question)}>{question}</Button>)}</Space>
        </div>}
        {messages.map((item) => <div key={item.id} className={`turn ${item.role}`}>
          <span className="turn-label">{item.role === 'user' ? '你' : '客服助手'}</span>
          <div className="turn-content">{item.content}</div>
          {Boolean(item.references?.length) && <details className="sources"><summary>知识出处</summary>
            {item.references?.map((reference) => <div key={reference.source_id}>
              <strong>{reference.title}</strong><p>{reference.steps}</p><small>{reference.source_name} · {reference.source_version}{reference.source_location && ` · ${reference.source_location}`}</small>
            </div>)}
          </details>}
        </div>)}
        {inFlight && <><div className="turn user"><span className="turn-label">你</span><div className="turn-content">{inFlight}</div></div>
          <div className="turn assistant"><span className="turn-label">客服助手</span><div className="turn-content">{partial || '正在查询…'}</div></div></>}
        {options.length > 0 && <Space wrap>{options.map((option) => <Button key={option} onClick={() => void send(option)}>{option}</Button>)}</Space>}
        {!messages.length && !inFlight && !user && <Empty description="请先登录" />}
      </div>
      <div className="conversation-composer">
        {error && <Alert type="error" showIcon title={error} />}
        {notice && <Alert type="info" showIcon title={notice} />}
        <form onSubmit={(event) => { event.preventDefault(); void send(draft) }}>
          <Input.TextArea value={draft} onChange={(event) => setDraft(event.target.value)} aria-label="输入消息"
            placeholder="输入订单号或描述你的问题" autoSize={{ minRows: 2, maxRows: 5 }} maxLength={2000}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                event.preventDefault(); void send(draft)
              }
            }} />
          <div className="composer-actions"><Button type="text" icon={<CustomerServiceOutlined />} disabled={Boolean(inFlight || confirming)}
            onClick={() => void send('转人工')}>转人工</Button>
            {inFlight ? <Button icon={<StopOutlined />} onClick={() => pending.current?.abort()}>停止</Button>
              : <Button type="primary" htmlType="submit" icon={<SendOutlined />} disabled={!draft.trim() || Boolean(confirming)}>发送</Button>}</div>
        </form>
      </div>
    </section>
    {orderAction && <OrderChangeDialog orderId={orderAction.order_id} action={orderAction.action} session={session}
      onClose={() => setOrderAction(undefined)} onDone={() => {
        void supportApi.history(session).then((h) => setConfirmations(h.confirmations))
      }} />}
    <aside className="conversation-side">
      <section className="workspace-card"><h2>业务入口</h2>
        <Link to="/orders">我的订单</Link><Link to="/aftersales">售后与人工</Link>
      </section>
      {confirmations.filter((item) => item.status === 'pending' || item.status === 'processing').map((item) => <section className="workspace-card confirmation-panel" key={item.id}>
        <Space align="center"><h2>{item.kind === 'handoff' ? '人工转接' : item.kind === 'order_change' ? '订单变更' : '售后申请'}</h2><Tag color="gold">{item.status === 'processing' ? '同步中' : '待确认'}</Tag></Space>
        <p>{item.summary}</p>
        <Space wrap>
          <Button type="primary" loading={confirming === item.id} disabled={Boolean(inFlight || (confirming && confirming !== item.id))}
            onClick={() => void decide(item, true)}>{item.status === 'processing' ? '查询并重试' : '确认提交'}</Button>
          {item.status === 'pending' && <Button disabled={Boolean(confirming || inFlight)} onClick={() => void decide(item, false)}>取消</Button>}
        </Space>
      </section>)}
    </aside>
  </div>
}
