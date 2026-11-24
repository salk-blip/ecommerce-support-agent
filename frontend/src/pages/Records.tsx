import { BankOutlined, CopyOutlined, CustomerServiceOutlined, ShoppingOutlined } from '@ant-design/icons'
import { App, Button, Card, Collapse, Empty, Space, Tag } from 'antd'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { automationNames, date, kindNames, milestoneNames, money, statusNames, supportApi, type AfterSale, type Order } from '../api/commerce'
import { OrderChangeDialog } from '../components/OrderChange'
import { changeNames } from '../api/commerce'
import type { ChangeAction } from '../api/commerce'
import type { Ticket } from '../types/api'

export function OrderDetails({ order }: { order: Order }) {
  return <>
    <p>履约阶段：{statusNames[order.fulfillment_stage] ?? order.fulfillment_stage}</p>
    {order.cancellation_status && <p>取消进度：{({ queued: '等待退款', processing: '退款确认中', manual_review: '待运营核实', completed: '退款完成', aborted: '已撤销取消' } as Record<string,string>)[order.cancellation_status] ?? order.cancellation_status} {order.cancellation_reason}</p>}
    {order.address && <Collapse size="small" items={[{ key: 'address', label: '收货地址', children: <p>{order.address.recipient} · {order.address.phone}<br />{order.address.province} {order.address.city} {order.address.district} {order.address.detail}</p> }]} />}
    {order.fulfillment && <p>{order.fulfillment === 'closed' ? '退款后已关闭履约' : '处理中，已暂停发货'}</p>}
    <div className="order-lines">{order.items.map((item) => <div key={item.sku}>
      <span>{item.name}<small>{item.sku} · 数量 {item.quantity}</small></span>
      <strong>{money(item.unit_price_cents * item.quantity)}</strong>
    </div>)}</div>
    <Collapse size="small" items={[{ key: 'tracking', label: `物流记录（${order.tracking.length}）`, children: order.tracking.length
      ? <ol className="tracking-events">{[...order.tracking].reverse().map((event, index) => <li key={`${event.created_at}-${index}`}>
        <strong>{statusNames[event.status]}</strong> · {event.carrier} {event.tracking_number}
        <small>{date(event.created_at)} {event.note}</small>
      </li>)}</ol> : <span className="muted">待运营录入物流。</span> }]} />
  </>
}

export function MyOrders() {
  const [orders, setOrders] = useState<Order[]>([])
  const [editing, setEditing] = useState<{ id: string; action: ChangeAction }>()
  const [session] = useState(() => crypto.randomUUID())
  const [loading, setLoading] = useState(true)
  const { message } = App.useApp()
  const refresh = async () => {
    try { setOrders(await supportApi.orders()) } catch { /* shared request notifier */ }
    finally { setLoading(false) }
  }
  useEffect(() => { void refresh() }, [])
  return <section className="record-page">
    <header className="page-heading"><div><h1>我的订单</h1><p>查看商品与物流，并复制订单号发给客服。</p></div>
      <Button onClick={() => { setLoading(true); void refresh() }} loading={loading}>刷新</Button></header>
    {!loading && !orders.length && <Card><Empty description="还没有订单" /></Card>}
    <div className="record-grid">{orders.map((order) => <Card key={order.id}
      title={<Space><ShoppingOutlined />{order.id}</Space>}
      extra={<Tag color={order.status === 'delivered' ? 'green' : 'blue'}>
        {order.fulfillment === 'closed' ? '已关闭履约' : order.fulfillment === 'held' ? '暂停发货' : statusNames[order.status]}
      </Tag>}>
      <div className="order-heading"><span>{date(order.created_at)}</span><strong>{money(order.total_cents)}</strong></div>
      <OrderDetails order={order} />
      <div className="record-actions"><Button icon={<CopyOutlined />} onClick={() => {
        void navigator.clipboard.writeText(order.id).then(() => message.success('已复制订单号'), () => message.error('请选中订单号手动复制'))
      }}>复制订单号</Button>
      {(order.allowed_actions ?? []).map((action) => <Button key={action} onClick={() => setEditing({ id: order.id, action })}>{changeNames[action]}</Button>)}
      <Link to="/chat">打开客服对话</Link></div>
    </Card>)}</div>
    {editing && <OrderChangeDialog orderId={editing.id} action={editing.action} session={session}
      onClose={() => setEditing(undefined)} onDone={() => void refresh()} />}
  </section>
}

export function CaseDetails({ item }: { item: AfterSale }) {
  return <>
    <dl className="record-data"><div><dt>订单</dt><dd>{item.order_id}</dd></div><div><dt>商品</dt><dd>{item.sku}</dd></div>
      {item.amount_cents > 0 && <div><dt>申请金额</dt><dd>{money(item.amount_cents)}</dd></div>}
      <div><dt>更新时间</dt><dd>{date(item.updated_at)}</dd></div>
      <div><dt>申请原因</dt><dd>{item.reason}</dd></div>
      {item.public_note && <div><dt>运营反馈</dt><dd>{item.public_note}</dd></div>}
      {item.automation_stage && <div><dt>处理阶段</dt><dd>{automationNames[item.automation_stage]}</dd></div>}
      {item.exception_reason && <div><dt>处理提示</dt><dd>{item.exception_reason}</dd></div>}
      {item.reconciliation_pending && <div><dt>对账</dt><dd>等待供应商确认</dd></div>}
      {item.return_tracking && <div><dt>退货运单</dt><dd>{item.return_tracking} · 请按售后指引寄回并保留凭证</dd></div>}
      {item.replacement_sku && <div><dt>换货规格</dt><dd>{item.replacement_sku}</dd></div>}
      {item.reference && <div><dt>{item.status === 'exchanged' ? '换货运单' : '退款凭证'}</dt><dd>{item.reference}</dd></div>}
    </dl>
    {Boolean(item.timeline?.length) && <Collapse size="small" items={[{
      key: 'timeline', label: '售后处理记录', children: <ol className="tracking-events">
        {item.timeline?.map((step, index) => <li key={`${step.created_at}-${index}`}>
          {milestoneNames[step.action] ?? automationNames[step.stage] ?? statusNames[step.stage] ?? '状态更新'}
          <small>{date(step.created_at)}</small>
        </li>)}
      </ol>,
    }]} />}
    {item.status === 'refunded' && <p className="muted">退款已确认，请在原支付渠道核对到账。</p>}
  </>
}

export function MyAfterSales() {
  const [cases, setCases] = useState<AfterSale[]>([])
  const [handoffs, setHandoffs] = useState<Ticket[]>([])
  const [loading, setLoading] = useState(true)
  const refresh = async () => {
    const [caseResult, handoffResult] = await Promise.allSettled([supportApi.cases(), supportApi.handoffs()])
    if (caseResult.status === 'fulfilled') setCases(caseResult.value)
    if (handoffResult.status === 'fulfilled') setHandoffs(handoffResult.value)
    setLoading(false)
  }
  useEffect(() => { void refresh() }, [])
  return <section className="record-page">
    <header className="page-heading"><div><h1>售后与人工</h1><p>跟踪退款、退换货申请和人工工单。</p></div>
      <Button onClick={() => { setLoading(true); void refresh() }} loading={loading}>刷新</Button></header>
    <div className="record-grid">
      {cases.map((item) => <Card key={item.id} title={<Space><BankOutlined />{item.id}</Space>}
        extra={<Space><Tag>{kindNames[item.kind]}</Tag><Tag color="blue">{item.status === 'exchanged' && item.automation_stage === 'completed' ? '换货已发出' : statusNames[item.status]}</Tag></Space>}>
        <CaseDetails item={item} />
      </Card>)}
      {handoffs.map((item) => <Card key={`ticket-${item.id}`} title={<Space><CustomerServiceOutlined />人工工单 #{item.id}</Space>}
        extra={<Tag color="blue">{item.status}</Tag>}><p>{item.title}</p></Card>)}
    </div>
    {!loading && !cases.length && !handoffs.length && <Card><Empty description="还没有售后申请或人工工单">
      <Link to="/chat">进入客服对话</Link></Empty></Card>}
  </section>
}
