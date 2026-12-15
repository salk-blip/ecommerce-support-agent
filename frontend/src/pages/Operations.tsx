import { SearchOutlined } from '@ant-design/icons'
import {
  App, Badge, Button, Card, Drawer, Empty, Form, Input, InputNumber,
  Modal, Select, Space, Switch, Table, Tabs, Tag,
} from 'antd'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Navigate } from 'react-router-dom'
import {
  actionNames, automationColors, automationNames, date, kindNames, milestoneNames, money,
  opsApi, statusColors, statusNames, ticketStatusColors,
  type AfterSale, type Audit, type CaseAction, type CaseUpdate, type Order, type OrderDraft,
  type Product, type ProductDraft, type TrackingDraft,
} from '../api/commerce'
import { InventoryActions, OrderOperations } from '../components/InventoryActions'
import { KnowledgePanel } from '../components/KnowledgePanel'
import { ObservabilityPanel } from '../components/ObservabilityPanel'
import { useAuthStore } from '../store/auth'
import type { Ticket } from '../types/api'
import { CaseDetails, OrderDetails } from './Records'

const categories = ['服饰', '美妆', '家电', '其他'].map((value) => ({ value }))
const trackingOptions = ['shipped', 'in_transit', 'delivered'].map((value) => ({ value, label: statusNames[value] }))
const caseActions: Record<string, CaseAction[]> = {
  submitted: ['approve', 'reject'],
  approved: ['complete'],
  waiting_return: ['receive_return'],
  processing: ['complete'],
}
const auditActions: Record<string, string> = {
  ...milestoneNames,
  create_order: '创建订单',
  record_tracking: '录入物流',
  save_product: '保存商品',
}
const required = { required: true, message: '请填写此项' }

type ProductFormValues = Omit<ProductDraft, 'price_cents'> & { price_yuan: number }

export function OperationsPage() {
  const role = useAuthStore((state) => state.user?.role)
  return role === 'admin' ? <Operations /> : <Navigate to="/chat" replace />
}

function Operations() {
  const [products, setProducts] = useState<Product[]>([])
  const [orders, setOrders] = useState<Order[]>([])
  const [cases, setCases] = useState<AfterSale[]>([])
  const [handoffs, setHandoffs] = useState<Ticket[]>([])
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [audit, setAudit] = useState<{ id: string; rows: Audit[] | null }>()
  const [caseEdit, setCaseEdit] = useState<{ item: AfterSale; action: CaseAction }>()

  const [productQuery, setProductQuery] = useState('')
  const [productCategory, setProductCategory] = useState('all')
  const [orderQuery, setOrderQuery] = useState('')
  const [orderStatus, setOrderStatus] = useState('all')
  const [caseQuery, setCaseQuery] = useState('')
  const [reviewOnly, setReviewOnly] = useState(false)
  const [handoffStatus, setHandoffStatus] = useState('all')
  const [handoffQuery, setHandoffQuery] = useState('')

  const orderAttempt = useRef<{ body: string; key: string } | undefined>(undefined)
  const [productForm] = Form.useForm<ProductFormValues>()
  const [orderForm] = Form.useForm<OrderDraft>()
  const [trackingForm] = Form.useForm<TrackingDraft & { order_id: string }>()
  const [caseForm] = Form.useForm<CaseUpdate>()
  const { message } = App.useApp()

  const refresh = async () => {
    const result = await Promise.allSettled([opsApi.products(), opsApi.orders(), opsApi.cases(), opsApi.handoffs()])
    if (result[0].status === 'fulfilled') setProducts(result[0].value)
    if (result[1].status === 'fulfilled') setOrders(result[1].value)
    if (result[2].status === 'fulfilled') setCases(result[2].value)
    if (result[3].status === 'fulfilled') setHandoffs(result[3].value)
    setLoading(false)
    window.dispatchEvent(new Event('ops-data-changed'))
  }
  useEffect(() => {
    let active = true
    void Promise.allSettled([opsApi.products(), opsApi.orders(), opsApi.cases(), opsApi.handoffs()]).then((result) => {
      if (!active) return
      if (result[0].status === 'fulfilled') setProducts(result[0].value)
      if (result[1].status === 'fulfilled') setOrders(result[1].value)
      if (result[2].status === 'fulfilled') setCases(result[2].value)
      if (result[3].status === 'fulfilled') setHandoffs(result[3].value)
      setLoading(false)
    })
    return () => { active = false }
  }, [])

  async function save(write: () => Promise<unknown>, success: string, done?: () => void) {
    if (saving) return
    setSaving(true)
    try {
      await write()
      done?.()
      void message.success(success)
      setLoading(true)
      await refresh()
    } catch { /* shared request notifier */ }
    finally { setSaving(false) }
  }

  async function showAudit(id: string) {
    setAudit({ id, rows: null })
    try {
      const rows = await opsApi.audit(id)
      setAudit((current) => current?.id === id ? { id, rows } : current)
    } catch {
      setAudit((current) => current?.id === id ? undefined : current)
    }
  }

  function editProduct(item: Product) {
    const { sku, name, category, price_cents, description, active, spu, color, size } = item
    productForm.setFieldsValue({
      sku, name, category, price_yuan: Number((price_cents / 100).toFixed(2)),
      description, active, spu, color, size,
    })
  }

  function createOrder(draft: OrderDraft) {
    if (saving) return
    const body = JSON.stringify(draft)
    if (orderAttempt.current?.body !== body) {
      orderAttempt.current = { body, key: crypto.randomUUID().replaceAll('-', '') }
    }
    const key = orderAttempt.current.key
    void save(() => opsApi.createOrder(draft, key), '订单已创建', () => {
      orderAttempt.current = undefined
      orderForm.resetFields()
    })
  }

  const kpis = useMemo(() => {
    const activeProducts = products.filter((p) => p.active).length
    const uninitializedStock = products.filter((p) => p.active && !p.stock_initialized).length
    const pendingShip = orders.filter((o) => o.status === 'paid' && !o.fulfillment).length
    const manualReviewCases = cases.filter((c) => c.exception_reason || (!c.automation_stage && c.status === 'submitted')).length
    const openHandoffs = handoffs.filter((t) => t.status !== '已解决').length
    return { activeProducts, uninitializedStock, pendingShip, manualReviewCases, openHandoffs }
  }, [cases, handoffs, orders, products])

  const filteredProducts = useMemo(() => {
    const q = productQuery.trim().toLowerCase()
    return products.filter((item) => {
      if (productCategory !== 'all' && item.category !== productCategory) return false
      if (!q) return true
      return item.sku.toLowerCase().includes(q)
        || item.name.toLowerCase().includes(q)
        || (item.spu ?? '').toLowerCase().includes(q)
    })
  }, [productCategory, productQuery, products])

  const filteredOrders = useMemo(() => {
    const q = orderQuery.trim().toLowerCase()
    return orders.filter((item) => {
      if (orderStatus !== 'all' && item.status !== orderStatus) return false
      if (!q) return true
      return item.id.toLowerCase().includes(q) || item.owner.toLowerCase().includes(q)
    })
  }, [orderQuery, orderStatus, orders])

  const filteredCases = useMemo(() => {
    const q = caseQuery.trim().toLowerCase()
    return cases.filter((item) => {
      if (reviewOnly && !(item.exception_reason || (!item.automation_stage && item.status === 'submitted'))) return false
      if (!q) return true
      return item.id.toLowerCase().includes(q)
        || item.order_id.toLowerCase().includes(q)
        || item.owner.toLowerCase().includes(q)
        || item.sku.toLowerCase().includes(q)
    })
  }, [caseQuery, cases, reviewOnly])

  const filteredHandoffs = useMemo(() => {
    const q = handoffQuery.trim().toLowerCase()
    return handoffs.filter((item) => {
      if (handoffStatus !== 'all' && item.status !== handoffStatus) return false
      if (!q) return true
      return String(item.id).includes(q)
        || item.username.toLowerCase().includes(q)
        || item.description.toLowerCase().includes(q)
    })
  }, [handoffQuery, handoffStatus, handoffs])

  return (
    <section className="record-page">
      <header className="page-heading">
        <div>
          <h1>运营后台</h1>
          <p>管理商品与库存、录入订单和物流，审核售后工单并监控 Agent 运行指标。</p>
        </div>
        <Button onClick={() => { setLoading(true); void refresh() }} loading={loading}>刷新数据</Button>
      </header>

      <div className="kpi-grid">
        <div className="kpi-card">
          <span className="kpi-label">在售商品</span>
          <span className="kpi-value">{kpis.activeProducts}</span>
          <span className="kpi-sub">
            共 {products.length} 个 SKU{kpis.uninitializedStock > 0 ? ` · ${kpis.uninitializedStock} 个待录入库存` : ''}
          </span>
        </div>
        <div className="kpi-card">
          <span className="kpi-label">待发货订单</span>
          <span className="kpi-value">{kpis.pendingShip}</span>
          <span className="kpi-sub">总订单 {orders.length} 笔</span>
        </div>
        <div className={`kpi-card ${kpis.manualReviewCases > 0 ? 'attention' : ''}`}>
          <span className="kpi-label">待人工复核售后</span>
          <span className="kpi-value">{kpis.manualReviewCases}</span>
          <span className="kpi-sub">全部售后 {cases.length} 单</span>
        </div>
        <div className={`kpi-card ${kpis.openHandoffs > 0 ? 'attention' : ''}`}>
          <span className="kpi-label">未完结人工工单</span>
          <span className="kpi-value">{kpis.openHandoffs}</span>
          <span className="kpi-sub">累计工单 {handoffs.length} 条</span>
        </div>
      </div>

      <Tabs items={[
        {
          key: 'products',
          label: '商品与库存',
          children: (
            <div className="ops-grid">
              <Card title="维护商品">
                <Form
                  form={productForm}
                  layout="vertical"
                  initialValues={{ active: true, category: '服饰' }}
                  onFinish={({ price_yuan, description, ...rest }) => {
                    const price_cents = Math.round(price_yuan * 100)
                    void save(
                      () => opsApi.saveProduct({ ...rest, price_cents, description: description ?? '' }),
                      '商品已保存',
                      () => productForm.resetFields(),
                    )
                  }}
                >
                  <Form.Item name="sku" label="SKU" rules={[required]}><Input maxLength={32} placeholder="如 SHIRT-01" /></Form.Item>
                  <Form.Item name="name" label="商品名称" rules={[required]}><Input maxLength={120} /></Form.Item>
                  <Form.Item name="category" label="品类" rules={[required]}><Select options={categories} /></Form.Item>
                  <Form.Item
                    name="price_yuan"
                    label="价格（元）"
                    extra="支持两位小数，提交时自动按分保存"
                    rules={[required]}
                  >
                    <InputNumber min={0.01} max={100000} precision={2} prefix="¥" style={{ width: '100%' }} />
                  </Form.Item>
                  <Form.Item name="spu" label="商品组 SPU（同款共用）"><Input maxLength={32} /></Form.Item>
                  <Form.Item name="color" label="颜色"><Input maxLength={120} /></Form.Item>
                  <Form.Item name="size" label="尺码 / 规格"><Input maxLength={120} /></Form.Item>
                  <Form.Item name="description" label="商品说明"><Input.TextArea maxLength={500} rows={2} /></Form.Item>
                  <Form.Item name="active" label="在售" valuePropName="checked"><Switch /></Form.Item>
                  <Space>
                    <Button type="primary" htmlType="submit" loading={saving}>保存商品</Button>
                    <Button onClick={() => productForm.resetFields()}>重置</Button>
                  </Space>
                </Form>
              </Card>
              <Card title={`商品目录（${filteredProducts.length}）`}>
                <div className="table-toolbar">
                  <Input
                    allowClear
                    prefix={<SearchOutlined />}
                    placeholder="搜索 SKU、名称或 SPU"
                    style={{ width: 220 }}
                    value={productQuery}
                    onChange={(event) => setProductQuery(event.target.value)}
                  />
                  <Select
                    value={productCategory}
                    onChange={setProductCategory}
                    style={{ width: 120 }}
                    options={[{ value: 'all', label: '全部品类' }, ...categories]}
                  />
                </div>
                <Table
                  rowKey="sku"
                  size="small"
                  loading={loading}
                  dataSource={filteredProducts}
                  scroll={{ x: 640 }}
                  pagination={{ pageSize: 8 }}
                  columns={[
                    { title: 'SKU', dataIndex: 'sku' },
                    { title: '商品', dataIndex: 'name' },
                    { title: '品类', dataIndex: 'category', width: 72 },
                    { title: '规格', render: (_, p) => `${p.spu ?? p.sku} · ${p.color ?? ''} ${p.size ?? ''}` },
                    {
                      title: '可售 / 预留',
                      render: (_, p) => p.stock_initialized
                        ? <span><strong>{p.available}</strong> / {p.reserved}</span>
                        : <Tag color="warning">待录入期初</Tag>,
                    },
                    { title: '价格', render: (_, product) => money(product.price_cents) },
                    {
                      title: '状态',
                      width: 78,
                      render: (_, product) => <Tag color={product.active ? 'success' : 'default'}>{product.active ? '在售' : '已下架'}</Tag>,
                    },
                    {
                      title: '操作',
                      render: (_, product) => (
                        <Space size={0}>
                          <Button type="link" size="small" onClick={() => editProduct(product)}>编辑</Button>
                          <InventoryActions product={product} onDone={() => void refresh()} />
                          <Button type="link" size="small" onClick={() => void showAudit(product.sku)}>审计</Button>
                        </Space>
                      ),
                    },
                  ]}
                />
              </Card>
            </div>
          ),
        },
        {
          key: 'orders',
          label: '订单与物流',
          children: (
            <>
              <div className="record-grid">
                <Card title="创建已付款订单">
                  <Form form={orderForm} layout="vertical" initialValues={{ items: [{ quantity: 1 }] }} onFinish={createOrder}>
                    <Form.Item name="owner" label="已注册买家用户名" rules={[required]}><Input maxLength={50} /></Form.Item>
                    <Form.List name="items">
                      {(fields, { add, remove }) => (
                        <>
                          {fields.map(({ key, name, ...rest }) => (
                            <div className="order-item-form" key={key}>
                              <Form.Item {...rest} name={[name, 'sku']} label="商品" rules={[required]}>
                                <Select
                                  showSearch
                                  options={products
                                    .filter((item) => item.active && item.stock_initialized && (item.available ?? 0) > 0)
                                    .map((item) => ({ value: item.sku, label: `${item.name} · ${item.sku}（可售 ${item.available}）` }))}
                                />
                              </Form.Item>
                              <Form.Item {...rest} name={[name, 'quantity']} label="数量" rules={[required]}>
                                <InputNumber min={1} max={100} precision={0} />
                              </Form.Item>
                              <Button disabled={fields.length < 2} onClick={() => remove(name)}>移除</Button>
                            </div>
                          ))}
                          <Button onClick={() => add({ quantity: 1 })} disabled={fields.length >= 20}>添加商品</Button>
                        </>
                      )}
                    </Form.List>
                    <Button className="form-submit" type="primary" htmlType="submit" loading={saving}>创建订单</Button>
                  </Form>
                </Card>

                <Card title="录入物流">
                  <Form
                    form={trackingForm}
                    layout="vertical"
                    onFinish={({ order_id, ...data }) => {
                      void save(() => opsApi.tracking(order_id, data), '物流已录入', () => trackingForm.resetFields())
                    }}
                  >
                    <Form.Item name="order_id" label="订单" rules={[required]}>
                      <Select
                        showSearch
                        options={orders
                          .filter((item) => ['paid', 'shipped', 'in_transit'].includes(item.status) && !item.fulfillment && item.fulfillment_stage !== 'held')
                          .map((item) => ({ value: item.id, label: `${item.id} · ${item.owner}` }))}
                      />
                    </Form.Item>
                    <div className="tracking-form-fields">
                      <Form.Item name="carrier" label="承运商" rules={[required]}><Input maxLength={120} /></Form.Item>
                      <Form.Item name="tracking_number" label="运单号" rules={[required]}><Input maxLength={120} /></Form.Item>
                      <Form.Item name="status" label="物流状态" rules={[required]}><Select options={trackingOptions} /></Form.Item>
                    </div>
                    <Form.Item name="note" label="物流备注"><Input maxLength={500} /></Form.Item>
                    <Button type="primary" htmlType="submit" loading={saving}>录入物流</Button>
                  </Form>
                </Card>
              </div>

              <Card title={`订单记录（${filteredOrders.length}）`} className="records-table">
                <div className="table-toolbar">
                  <Input
                    allowClear
                    prefix={<SearchOutlined />}
                    placeholder="搜索订单号或买家用户名"
                    style={{ width: 240 }}
                    value={orderQuery}
                    onChange={(event) => setOrderQuery(event.target.value)}
                  />
                  <Select
                    value={orderStatus}
                    onChange={setOrderStatus}
                    style={{ width: 140 }}
                    options={[
                      { value: 'all', label: '全部状态' },
                      { value: 'paid', label: '待发货' },
                      { value: 'shipped', label: '已发货' },
                      { value: 'in_transit', label: '运输中' },
                      { value: 'delivered', label: '已签收' },
                      { value: 'completed', label: '已完成' },
                      { value: 'cancelled', label: '已取消' },
                    ]}
                  />
                </div>
                <Table
                  rowKey="id"
                  size="small"
                  loading={loading}
                  dataSource={filteredOrders}
                  expandable={{ expandedRowRender: (order) => <OrderDetails order={order} /> }}
                  scroll={{ x: 680 }}
                  pagination={{ pageSize: 8 }}
                  columns={[
                    { title: '订单号', dataIndex: 'id' },
                    { title: '买家', dataIndex: 'owner' },
                    {
                      title: '状态',
                      render: (_, order) => (
                        <Space size={4}>
                          <Tag color={statusColors[order.status] ?? 'default'}>{statusNames[order.status] ?? order.status}</Tag>
                          {order.cancellation_status === 'manual_review' && <Tag color="warning">取消待核实</Tag>}
                        </Space>
                      ),
                    },
                    { title: '金额', render: (_, order) => money(order.total_cents) },
                    {
                      title: '操作',
                      render: (_, order) => (
                        <Space wrap size={0}>
                          <OrderOperations order={order} onDone={() => void refresh()} />
                          <Button type="link" size="small" onClick={() => void showAudit(order.id)}>审计</Button>
                        </Space>
                      ),
                    },
                  ]}
                />
              </Card>
            </>
          ),
        },
        {
          key: 'cases',
          label: (
            <Space size={6}>
              <span>售后审核</span>
              {kpis.manualReviewCases > 0 && <Badge count={kpis.manualReviewCases} size="small" color="#faad14" />}
            </Space>
          ),
          children: (
            <Card title={`售后处理队列（${filteredCases.length}）`}>
              <div className="table-toolbar">
                <Input
                  allowClear
                  prefix={<SearchOutlined />}
                  placeholder="搜索售后单号、订单号、买家或 SKU"
                  style={{ width: 260 }}
                  value={caseQuery}
                  onChange={(event) => setCaseQuery(event.target.value)}
                />
                <Select
                  aria-label="售后筛选"
                  value={reviewOnly ? 'review' : 'all'}
                  style={{ width: 150 }}
                  onChange={(value) => setReviewOnly(value === 'review')}
                  options={[{ value: 'all', label: '全部售后' }, { value: 'review', label: '人工与对账' }]}
                />
              </div>
              <Table
                rowKey="id"
                size="small"
                loading={loading}
                dataSource={filteredCases}
                scroll={{ x: 850 }}
                expandable={{ expandedRowRender: (item) => <CaseDetails item={item} showVisionReview /> }}
                pagination={{ pageSize: 8 }}
                columns={[
                  { title: '售后单', dataIndex: 'id' },
                  { title: '订单号', dataIndex: 'order_id' },
                  { title: '买家', dataIndex: 'owner' },
                  { title: '类型', render: (_, item) => <Tag>{kindNames[item.kind]}</Tag> },
                  {
                    title: '凭证',
                    width: 78,
                    render: (_, item) => item.attachment_ids?.length
                      ? <Tag color="cyan">{item.attachment_ids.length} 张</Tag>
                      : <span className="muted">-</span>,
                  },
                  {
                    title: '状态',
                    render: (_, item) => {
                      const stage = item.automation_stage && item.automation_stage !== 'completed' ? item.automation_stage : null
                      const color = item.exception_reason
                        ? 'warning'
                        : stage ? (automationColors[stage] ?? 'blue') : (statusColors[item.status] ?? 'blue')
                      return (
                        <Tag color={color}>
                          {stage ? (automationNames[stage] ?? stage) : (statusNames[item.status] ?? item.status)}
                        </Tag>
                      )
                    },
                  },
                  {
                    title: '操作',
                    render: (_, item) => (
                      <Space wrap size={0}>
                        {(!item.automation_stage || (item.automation_stage === 'manual_review' && !item.reconciliation_pending)
                          ? caseActions[item.status] ?? [] : []).map((action) => (
                          <Button key={action} type="link" size="small" onClick={() => {
                            caseForm.resetFields()
                            setCaseEdit({ item, action })
                          }}>
                            {actionNames[action]}
                          </Button>
                        ))}
                        <Button type="link" size="small" onClick={() => void showAudit(item.id)}>审计</Button>
                      </Space>
                    ),
                  },
                ]}
              />
            </Card>
          ),
        },
        {
          key: 'handoffs',
          label: (
            <Space size={6}>
              <span>人工工单</span>
              {kpis.openHandoffs > 0 && <Badge count={kpis.openHandoffs} size="small" color="#faad14" />}
            </Space>
          ),
          children: (
            <Card title={`人工工单（${filteredHandoffs.length}）`}>
              <div className="table-toolbar">
                <Input
                  allowClear
                  prefix={<SearchOutlined />}
                  placeholder="搜索工单编号、买家或说明"
                  style={{ width: 240 }}
                  value={handoffQuery}
                  onChange={(event) => setHandoffQuery(event.target.value)}
                />
                <Select
                  value={handoffStatus}
                  onChange={setHandoffStatus}
                  style={{ width: 130 }}
                  options={[
                    { value: 'all', label: '全部状态' },
                    { value: '待处理', label: '待处理' },
                    { value: '处理中', label: '处理中' },
                    { value: '已解决', label: '已解决' },
                  ]}
                />
              </div>
              <Table
                rowKey="id"
                size="small"
                loading={loading}
                dataSource={filteredHandoffs}
                pagination={{ pageSize: 8 }}
                scroll={{ x: 640 }}
                columns={[
                  { title: '编号', dataIndex: 'id', width: 72 },
                  { title: '买家', dataIndex: 'username', width: 120 },
                  { title: '说明', dataIndex: 'description' },
                  { title: '创建时间', width: 170, render: (_, item) => date(item.created_at) },
                  {
                    title: '状态',
                    width: 140,
                    render: (_, item) => (
                      <Space>
                        <Tag color={ticketStatusColors[item.status] ?? 'default'} style={{ marginInlineEnd: 0 }}>
                          {item.status}
                        </Tag>
                        <Select
                          size="small"
                          aria-label={`工单 ${item.id} 状态`}
                          value={item.status}
                          disabled={saving}
                          style={{ width: 92 }}
                          options={['待处理', '处理中', '已解决'].map((value) => ({ value }))}
                          onChange={(status) => void save(() => opsApi.updateHandoff(item.id, status), '工单状态已更新')}
                        />
                      </Space>
                    ),
                  },
                ]}
              />
            </Card>
          ),
        },
        {
          key: 'knowledge',
          label: '知识库',
          children: <KnowledgePanel />,
        },
        {
          key: 'observability',
          label: '监控与队列',
          children: <ObservabilityPanel />,
        },
      ]} />

      <Drawer title={audit ? `审计 · ${audit.id}` : '审计'} open={Boolean(audit)} onClose={() => setAudit(undefined)}>
        {audit?.rows === null ? <p>正在读取审计记录…</p> : audit?.rows?.length
          ? (
            <ol className="tracking-events">
              {audit.rows.map((event, index) => (
                <li key={`${event.created_at}-${index}`}>
                  <strong>{auditActions[event.action] ?? event.action}</strong> · {event.actor}
                  <small>
                    {event.previous_status && `${statusNames[event.previous_status] ?? event.previous_status} → `}
                    {statusNames[event.new_status] ?? automationNames[event.new_status] ?? event.new_status} · {date(event.created_at)}
                  </small>
                </li>
              ))}
            </ol>
          ) : <Empty description="暂无审计记录" />}
      </Drawer>

      <Modal
        title={caseEdit ? `${actionNames[caseEdit.action]} · ${caseEdit.item.id}` : '处理售后'}
        open={Boolean(caseEdit)}
        onCancel={() => setCaseEdit(undefined)}
        onOk={() => caseForm.submit()}
        confirmLoading={saving}
        okText="保存"
      >
        <Form
          layout="vertical"
          form={caseForm}
          onFinish={(values) => {
            if (caseEdit) {
              void save(
                () => opsApi.updateCase(caseEdit.item.id, { ...values, action: caseEdit.action }),
                '售后状态已更新',
                () => setCaseEdit(undefined),
              )
            }
          }}
        >
          <Form.Item name="note" label="给买家的说明" rules={caseEdit?.action === 'reject' ? [required] : []}>
            <Input.TextArea maxLength={500} rows={3} />
          </Form.Item>
          {caseEdit?.action === 'complete' && (
            <Form.Item
              name="reference"
              label={caseEdit.item.kind === 'exchange' ? '换货运单号' : '已实际处理的退款凭证'}
              rules={[required]}
            >
              <Input maxLength={120} />
            </Form.Item>
          )}
        </Form>
      </Modal>
    </section>
  )
}
