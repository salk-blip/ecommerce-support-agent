import {
  BankOutlined, CommentOutlined, CopyOutlined, CustomerServiceOutlined,
  SearchOutlined, ShoppingOutlined, TruckOutlined, UploadOutlined,
} from '@ant-design/icons'
import { App, Button, Card, Collapse, Empty, Input, Segmented, Space, Tag, Timeline, Typography, Upload } from 'antd'
import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import {
  automationColors, automationNames, changeNames, date, kindNames, milestoneNames, money,
  statusColors, statusNames, supportApi, ticketStatusColors, validateAttachmentFile,
  type AfterSale, type ChangeAction, type Order,
} from '../api/commerce'
import { AttachmentGallery, VisionReviewBox } from '../components/AttachmentGallery'
import { OrderChangeDialog } from '../components/OrderChange'
import type { Ticket } from '../types/api'

const cancellationLabels: Record<string, string> = {
  queued: '等待退款',
  processing: '退款确认中',
  manual_review: '待运营核实',
  completed: '退款完成',
  aborted: '已撤销取消',
}

export function OrderDetails({ order }: { order: Order }) {
  const trackingItems = useMemo(
    () => [...order.tracking].reverse().map((event) => ({
      color: event.status === 'delivered' ? 'green' : 'teal',
      children: (
        <div>
          <strong>{statusNames[event.status] ?? event.status}</strong> · {event.carrier} {event.tracking_number}
          <small style={{ display: 'block', color: '#54697a' }}>
            {date(event.created_at)}{event.note ? ` · ${event.note}` : ''}
          </small>
        </div>
      ),
    })),
    [order.tracking],
  )

  return (
    <>
      <Space wrap size={[6, 6]} style={{ marginBottom: 8 }}>
        <Tag color={statusColors[order.fulfillment_stage] ?? 'default'}>
          履约：{statusNames[order.fulfillment_stage] ?? order.fulfillment_stage}
        </Tag>
        {order.fulfillment && (
          <Tag color={order.fulfillment === 'closed' ? 'default' : 'warning'}>
            {order.fulfillment === 'closed' ? '退款后已关闭履约' : '处理中，已暂停发货'}
          </Tag>
        )}
        {order.cancellation_status && (
          <Tag color={statusColors[order.cancellation_status] ?? 'warning'}>
            取消进度：{cancellationLabels[order.cancellation_status] ?? order.cancellation_status}
          </Tag>
        )}
      </Space>
      {order.cancellation_reason && (
        <Typography.Paragraph type="secondary" style={{ fontSize: 12.5, marginBottom: 8 }}>
          取消说明：{order.cancellation_reason}
        </Typography.Paragraph>
      )}
      {order.address && (
        <Collapse
          size="small"
          style={{ marginBottom: 10 }}
          items={[{
            key: 'address',
            label: '收货地址',
            children: (
              <p style={{ margin: 0 }}>
                {order.address.recipient} · {order.address.phone}<br />
                {order.address.province} {order.address.city} {order.address.district} {order.address.detail}
              </p>
            ),
          }]}
        />
      )}
      <div className="order-lines">
        {order.items.map((item) => (
          <div key={item.sku}>
            <span>
              {item.name}
              <small>{item.sku} · 数量 {item.quantity}</small>
            </span>
            <strong>{money(item.unit_price_cents * item.quantity)}</strong>
          </div>
        ))}
      </div>
      <Collapse
        size="small"
        style={{ marginTop: 10 }}
        items={[{
          key: 'tracking',
          label: `物流记录（${order.tracking.length}）`,
          children: trackingItems.length
            ? <Timeline items={trackingItems} />
            : <span className="muted">待运营录入物流。</span>,
        }]}
      />
    </>
  )
}

export function MyOrders() {
  const [orders, setOrders] = useState<Order[]>([])
  const [editing, setEditing] = useState<{ id: string; action: ChangeAction }>()
  const [session] = useState(() => crypto.randomUUID())
  const [loading, setLoading] = useState(true)
  const [query, setQuery] = useState('')
  const [statusFilter, setStatusFilter] = useState<string>('all')
  const navigate = useNavigate()
  const { message } = App.useApp()

  const refresh = async () => {
    try { setOrders(await supportApi.orders()) } catch { /* shared request notifier */ }
    finally { setLoading(false) }
  }
  useEffect(() => {
    let active = true
    void supportApi.orders()
      .then((list) => { if (active) setOrders(list) })
      .catch(() => { /* shared request notifier */ })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [])

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    return orders.filter((order) => {
      if (statusFilter === 'in_delivery' && !['shipped', 'in_transit'].includes(order.status)) return false
      if (statusFilter !== 'all' && statusFilter !== 'in_delivery' && order.status !== statusFilter) return false
      if (!q) return true
      return order.id.toLowerCase().includes(q)
        || order.items.some((item) => item.name.toLowerCase().includes(q) || item.sku.toLowerCase().includes(q))
    })
  }, [orders, query, statusFilter])

  const askAboutOrder = (prefill: string, autoSend = true) => {
    navigate('/chat', { state: { prefill, autoSend } })
  }

  return (
    <section className="record-page">
      <header className="page-heading">
        <div>
          <h1>我的订单</h1>
          <p>查看商品明细与物流时间轴，支持一键咨询客服或发起自助变更。</p>
        </div>
        <Button onClick={() => { setLoading(true); void refresh() }} loading={loading}>刷新</Button>
      </header>

      <div className="filter-toolbar">
        <Segmented
          value={statusFilter}
          onChange={(val) => setStatusFilter(String(val))}
          options={[
            { label: `全部 (${orders.length})`, value: 'all' },
            { label: '待发货', value: 'paid' },
            { label: '配送中', value: 'in_delivery' },
            { label: '已签收', value: 'delivered' },
            { label: '已完成', value: 'completed' },
            { label: '已取消', value: 'cancelled' },
          ]}
        />
        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="搜索订单号、商品名称或 SKU"
          style={{ width: 260 }}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
      </div>

      {!loading && !filtered.length && (
        <Card><Empty description={orders.length ? '没有匹配的订单' : '还没有订单'} /></Card>
      )}

      <div className="record-grid">
        {filtered.map((order) => {
          const badgeText = order.fulfillment === 'closed'
            ? '已关闭履约'
            : order.fulfillment === 'held'
              ? '暂停发货'
              : (statusNames[order.status] ?? order.status)
          const badgeColor = order.fulfillment === 'closed'
            ? 'default'
            : order.fulfillment === 'held'
              ? 'warning'
              : (statusColors[order.status] ?? 'blue')
          return (
            <Card
              key={order.id}
              title={<Space><ShoppingOutlined /><span>{order.id}</span></Space>}
              extra={<Tag color={badgeColor} style={{ marginInlineEnd: 0 }}>{badgeText}</Tag>}
            >
              <div className="order-heading">
                <span>下单时间：{date(order.created_at)}</span>
                <strong>{money(order.total_cents)}</strong>
              </div>
              <OrderDetails order={order} />
              <div className="record-actions">
                <Button
                  type="primary"
                  ghost
                  size="small"
                  icon={<CommentOutlined />}
                  onClick={() => askAboutOrder(`帮我查看订单 ${order.id} 的状态和售后政策`, true)}
                >
                  咨询此订单
                </Button>
                <Button
                  size="small"
                  icon={<TruckOutlined />}
                  onClick={() => askAboutOrder(`帮我查一下订单 ${order.id} 的物流`, true)}
                >
                  查物流
                </Button>
                {(order.allowed_actions ?? []).map((action) => (
                  <Button key={action} size="small" onClick={() => setEditing({ id: order.id, action })}>
                    {changeNames[action]}
                  </Button>
                ))}
                <Button
                  size="small"
                  type="text"
                  icon={<CopyOutlined />}
                  onClick={() => {
                    void navigator.clipboard.writeText(order.id).then(
                      () => message.success('已复制订单号'),
                      () => message.error('请选中订单号手动复制'),
                    )
                  }}
                >
                  复制单号
                </Button>
              </div>
            </Card>
          )
        })}
      </div>

      {editing && (
        <OrderChangeDialog
          orderId={editing.id}
          action={editing.action}
          session={session}
          onClose={() => setEditing(undefined)}
          onDone={() => void refresh()}
        />
      )}
    </section>
  )
}

export function CaseDetails({ item, showVisionReview = false }: { item: AfterSale; showVisionReview?: boolean }) {
  const timelineItems = useMemo(
    () => (item.timeline ?? []).map((step) => ({
      color: step.action.includes('failed') || step.action === 'reject' ? 'red'
        : step.action.includes('refunded') || step.action.includes('sent') || step.action === 'complete' ? 'green'
          : 'teal',
      children: (
        <div>
          <strong>{milestoneNames[step.action] ?? automationNames[step.stage] ?? statusNames[step.stage] ?? '状态更新'}</strong>
          <small style={{ display: 'block', color: '#54697a' }}>{date(step.created_at)}</small>
        </div>
      ),
    })),
    [item.timeline],
  )

  return (
    <>
      <dl className="record-data">
        <div><dt>订单</dt><dd>{item.order_id}</dd></div>
        <div><dt>商品</dt><dd>{item.sku}</dd></div>
        {item.amount_cents > 0 && <div><dt>申请金额</dt><dd><strong>{money(item.amount_cents)}</strong></dd></div>}
        <div><dt>更新时间</dt><dd>{date(item.updated_at)}</dd></div>
        <div><dt>申请原因</dt><dd>{item.reason}</dd></div>
        {item.public_note && <div><dt>运营反馈</dt><dd>{item.public_note}</dd></div>}
        {item.automation_stage && (
          <div>
            <dt>处理阶段</dt>
            <dd>
              <Tag color={automationColors[item.automation_stage] ?? 'blue'}>
                {automationNames[item.automation_stage] ?? item.automation_stage}
              </Tag>
            </dd>
          </div>
        )}
        {item.exception_reason && <div><dt>处理提示</dt><dd><Typography.Text type="warning">{item.exception_reason}</Typography.Text></dd></div>}
        {item.reconciliation_pending && <div><dt>对账状态</dt><dd><Tag color="gold">等待供应商确认</Tag></dd></div>}
        {item.return_tracking && <div><dt>退货运单</dt><dd>{item.return_tracking} · 请按售后指引寄回并保留凭证</dd></div>}
        {item.replacement_sku && <div><dt>换货规格</dt><dd>{item.replacement_sku}</dd></div>}
        {item.reference && <div><dt>{item.status === 'exchanged' ? '换货运单' : '退款凭证'}</dt><dd>{item.reference}</dd></div>}
      </dl>
      {Boolean(item.attachment_ids?.length) && (
        <div className="case-attachments-section">
          <div className="muted" style={{ fontSize: 12.5, marginBottom: 8 }}>
            售后凭证图（{item.attachment_ids?.length} 张，点击可查看大图）
          </div>
          <AttachmentGallery ids={item.attachment_ids ?? []} />
          {showVisionReview && <VisionReviewBox caseId={item.id} />}
        </div>
      )}
      {Boolean(timelineItems.length) && (
        <Collapse
          size="small"
          items={[{
            key: 'timeline',
            label: `售后处理记录（${timelineItems.length}）`,
            children: <Timeline items={timelineItems} />,
          }]}
        />
      )}
      {item.status === 'refunded' && (
        <p className="muted" style={{ marginTop: 10, marginBottom: 0 }}>退款已确认，请在原支付渠道核对到账。</p>
      )}
    </>
  )
}

export function MyAfterSales() {
  const [cases, setCases] = useState<AfterSale[]>([])
  const [handoffs, setHandoffs] = useState<Ticket[]>([])
  const [loading, setLoading] = useState(true)
  const [view, setView] = useState<string>('all')
  const [query, setQuery] = useState('')
  const [attachingCaseId, setAttachingCaseId] = useState<string>()
  const navigate = useNavigate()
  const { message } = App.useApp()

  async function handleSupplementUpload(item: AfterSale, file: File) {
    if (attachingCaseId) return Upload.LIST_IGNORE
    const existing = item.attachment_ids ?? []
    if (existing.length >= 3) {
      void message.warning('单个售后单最多上传 3 张凭证图')
      return Upload.LIST_IGNORE
    }
    const invalid = validateAttachmentFile(file)
    if (invalid) {
      void message.error(invalid)
      return Upload.LIST_IGNORE
    }
    setAttachingCaseId(item.id)
    try {
      const receipt = await supportApi.uploadAttachment(file)
      const updated = await supportApi.attachCase(item.id, [receipt.id])
      setCases((prev) => prev.map((c) => c.id === updated.id ? updated : c))
      void message.success('已补交凭证图')
    } catch {
      /* shared request notifier */
    } finally {
      setAttachingCaseId(undefined)
    }
    return false
  }

  const refresh = async () => {
    const [caseResult, handoffResult] = await Promise.allSettled([supportApi.cases(), supportApi.handoffs()])
    if (caseResult.status === 'fulfilled') setCases(caseResult.value)
    if (handoffResult.status === 'fulfilled') setHandoffs(handoffResult.value)
    setLoading(false)
  }
  useEffect(() => {
    let active = true
    void Promise.allSettled([supportApi.cases(), supportApi.handoffs()]).then(([caseResult, handoffResult]) => {
      if (!active) return
      if (caseResult.status === 'fulfilled') setCases(caseResult.value)
      if (handoffResult.status === 'fulfilled') setHandoffs(handoffResult.value)
      setLoading(false)
    })
    return () => { active = false }
  }, [])

  const filteredCases = useMemo(() => {
    if (view === 'handoffs') return []
    const q = query.trim().toLowerCase()
    if (!q) return cases
    return cases.filter((item) =>
      item.id.toLowerCase().includes(q)
      || item.order_id.toLowerCase().includes(q)
      || item.sku.toLowerCase().includes(q)
      || item.reason.toLowerCase().includes(q),
    )
  }, [cases, query, view])

  const filteredHandoffs = useMemo(() => {
    if (view === 'cases') return []
    const q = query.trim().toLowerCase()
    if (!q) return handoffs
    return handoffs.filter((item) =>
      String(item.id).includes(q)
      || item.title.toLowerCase().includes(q)
      || item.description.toLowerCase().includes(q),
    )
  }, [handoffs, query, view])

  return (
    <section className="record-page">
      <header className="page-heading">
        <div>
          <h1>售后与人工</h1>
          <p>实时跟踪退款、退换货里程碑与人工客服工单处理状态。</p>
        </div>
        <Button onClick={() => { setLoading(true); void refresh() }} loading={loading}>刷新</Button>
      </header>

      <div className="filter-toolbar">
        <Segmented
          value={view}
          onChange={(val) => setView(String(val))}
          options={[
            { label: `全部 (${cases.length + handoffs.length})`, value: 'all' },
            { label: `售后单 (${cases.length})`, value: 'cases' },
            { label: `人工工单 (${handoffs.length})`, value: 'handoffs' },
          ]}
        />
        <Input
          allowClear
          prefix={<SearchOutlined />}
          placeholder="搜索售后单号、订单号、SKU 或工单说明"
          style={{ width: 280 }}
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
      </div>

      <div className="record-grid">
        {filteredCases.map((item) => (
          <Card
            key={item.id}
            title={<Space><BankOutlined /><span>{item.id}</span></Space>}
            extra={
              <Space>
                <Tag>{kindNames[item.kind]}</Tag>
                <Tag color={statusColors[item.status] ?? 'blue'} style={{ marginInlineEnd: 0 }}>
                  {item.status === 'exchanged' && item.automation_stage === 'completed' ? '换货已发出' : (statusNames[item.status] ?? item.status)}
                </Tag>
              </Space>
            }
          >
            <CaseDetails item={item} />
            <div className="record-actions">
              <Button
                size="small"
                icon={<CommentOutlined />}
                onClick={() => navigate('/chat', { state: { prefill: `帮我查一下售后单 ${item.id} 的最新进度`, autoSend: true } })}
              >
                对话跟进
              </Button>
              {['submitted', 'approved', 'waiting_return', 'processing'].includes(item.status)
                && (item.attachment_ids?.length ?? 0) < 3 && (
                <Upload
                  accept=".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp"
                  showUploadList={false}
                  disabled={Boolean(attachingCaseId)}
                  beforeUpload={(file) => handleSupplementUpload(item, file)}
                >
                  <Button
                    size="small"
                    icon={<UploadOutlined />}
                    loading={attachingCaseId === item.id}
                    disabled={Boolean(attachingCaseId && attachingCaseId !== item.id)}
                  >
                    补交凭证图（{item.attachment_ids?.length ?? 0}/3）
                  </Button>
                </Upload>
              )}
            </div>
          </Card>
        ))}

        {filteredHandoffs.map((item) => (
          <Card
            key={`ticket-${item.id}`}
            title={<Space><CustomerServiceOutlined /><span>人工工单 #{item.id}</span></Space>}
            extra={<Tag color={ticketStatusColors[item.status] ?? 'blue'} style={{ marginInlineEnd: 0 }}>{item.status}</Tag>}
          >
            <div className="order-heading">
              <span>{item.title}</span>
              <span style={{ fontSize: 12 }}>{date(item.created_at)}</span>
            </div>
            <div className="ticket-desc">{item.description || '无补充说明'}</div>
          </Card>
        ))}
      </div>

      {!loading && !filteredCases.length && !filteredHandoffs.length && (
        <Card>
          <Empty description={cases.length || handoffs.length ? '没有匹配的记录' : '还没有售后申请或人工工单'}>
            <Link to="/chat"><Button type="primary">进入客服对话</Button></Link>
          </Empty>
        </Card>
      )}
    </section>
  )
}
