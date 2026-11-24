import { App, Button, Card, Drawer, Empty, Form, Input, InputNumber, Modal, Select, Space, Switch, Table, Tabs, Tag } from 'antd'
import { useEffect, useRef, useState } from 'react'
import { Navigate } from 'react-router-dom'
import {
  actionNames, automationNames, date, kindNames, milestoneNames, money, opsApi, statusNames, type AfterSale, type Audit, type CaseAction, type CaseUpdate,
  type Order, type OrderDraft, type Product, type ProductDraft, type TrackingDraft,
} from '../api/commerce'
import { useAuthStore } from '../store/auth'
import type { Ticket } from '../types/api'
import { CaseDetails, OrderDetails } from './Records'

import { InventoryActions, OrderOperations } from '../components/InventoryActions'

const categories = ['服饰', '美妆', '家电', '其他'].map((value) => ({ value }))
const trackingOptions = ['shipped', 'in_transit', 'delivered'].map((value) => ({ value, label: statusNames[value] }))
const caseActions: Record<string, CaseAction[]> = {
  submitted: ['approve', 'reject'], approved: ['complete'], waiting_return: ['receive_return'], processing: ['complete'],
}
const auditActions: Record<string, string> = {
  ...milestoneNames, create_order: '创建订单', record_tracking: '录入物流', save_product: '保存商品',
}
const required = { required: true, message: '请填写此项' }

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
  const [reviewOnly, setReviewOnly] = useState(false)
  const orderAttempt = useRef<{ body: string; key: string } | undefined>(undefined)
  const [productForm] = Form.useForm<ProductDraft>()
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
  }
  useEffect(() => { void refresh() }, [])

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
    } catch { setAudit((current) => current?.id === id ? undefined : current) }
  }
  function editProduct(item: Product) {
    const { sku, name, category, price_cents, description, active, spu, color, size } = item
    productForm.setFieldsValue({ sku, name, category, price_cents, description, active, spu, color, size })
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

  return <section className="record-page">
    <header className="page-heading"><div><h1>运营后台</h1><p>管理商品、录入订单和物流，审核售后并查看审计。</p></div>
      <Button onClick={() => { setLoading(true); void refresh() }} loading={loading}>刷新数据</Button></header>
    <Tabs items={[
      { key: 'products', label: '商品', children: <div className="ops-grid">
        <Card title="维护商品">
          <Form form={productForm} layout="vertical" initialValues={{ active: true, category: '服饰' }} onFinish={(value) => {
            void save(() => opsApi.saveProduct({ ...value, description: value.description ?? '' }), '商品已保存', () => productForm.resetFields())
          }}>
            <Form.Item name="sku" label="SKU" rules={[required]}><Input maxLength={32} placeholder="如 SHIRT-01" /></Form.Item>
            <Form.Item name="name" label="商品名称" rules={[required]}><Input maxLength={120} /></Form.Item>
            <Form.Item name="category" label="品类" rules={[required]}><Select options={categories} /></Form.Item>
            <Form.Item name="price_cents" label="价格（分）" rules={[required]}><InputNumber min={1} max={10000000} precision={0} /></Form.Item>
            <Form.Item name="spu" label="商品组 SPU（同款共用）"><Input maxLength={32} /></Form.Item>
            <Form.Item name="color" label="颜色"><Input maxLength={120} /></Form.Item>
            <Form.Item name="size" label="尺码 / 规格"><Input maxLength={120} /></Form.Item>
            <Form.Item name="description" label="商品说明"><Input.TextArea maxLength={500} rows={2} /></Form.Item>
            <Form.Item name="active" label="在售" valuePropName="checked"><Switch /></Form.Item>
            <Button type="primary" htmlType="submit" loading={saving}>保存商品</Button>
          </Form>
        </Card>
        <Card title="商品目录"><Table rowKey="sku" size="small" loading={loading} dataSource={products} scroll={{ x: 590 }}
          pagination={{ pageSize: 8 }} columns={[
            { title: 'SKU', dataIndex: 'sku' }, { title: '商品', dataIndex: 'name' }, { title: '品类', dataIndex: 'category' },
            { title: '规格', render: (_, p) => `${p.spu ?? p.sku} · ${p.color ?? ''} ${p.size ?? ''}` },
            { title: '可售 / 预留', render: (_, p) => p.stock_initialized ? `${p.available} / ${p.reserved}` : '待录入期初库存' },
            { title: '价格', render: (_, product) => money(product.price_cents) },
            { title: '状态', render: (_, product) => <Tag color={product.active ? 'green' : 'default'}>{product.active ? '在售' : '已下架'}</Tag> },
            { title: '操作', render: (_, product) => <Space size={0}><Button type="link" onClick={() => editProduct(product)}>编辑</Button>
              <InventoryActions product={product} onDone={() => void refresh()} />
              <Button type="link" onClick={() => void showAudit(product.sku)}>审计</Button></Space> },
          ]} /></Card>
      </div> },
      { key: 'orders', label: '订单与物流', children: <>
        <div className="record-grid">
          <Card title="创建已付款订单"><Form form={orderForm} layout="vertical" initialValues={{ items: [{ quantity: 1 }] }}
            onFinish={createOrder}>
            <Form.Item name="owner" label="已注册买家用户名" rules={[required]}><Input maxLength={50} /></Form.Item>
            <Form.List name="items">{(fields, { add, remove }) => <>{fields.map(({ key, name, ...rest }) =>
              <div className="order-item-form" key={key}>
                <Form.Item {...rest} name={[name, 'sku']} label="商品" rules={[required]}>
                  <Select showSearch options={products.filter((item) => item.active && item.stock_initialized && (item.available ?? 0) > 0).map((item) => ({ value: item.sku, label: `${item.name} · ${item.sku}` }))} />
                </Form.Item>
                <Form.Item {...rest} name={[name, 'quantity']} label="数量" rules={[required]}><InputNumber min={1} max={100} precision={0} /></Form.Item>
                <Button disabled={fields.length < 2} onClick={() => remove(name)}>移除</Button>
              </div>)}
              <Button onClick={() => add({ quantity: 1 })} disabled={fields.length >= 20}>添加商品</Button></>}</Form.List>
            <Button className="form-submit" type="primary" htmlType="submit" loading={saving}>创建订单</Button>
          </Form></Card>
          <Card title="录入物流"><Form form={trackingForm} layout="vertical" onFinish={({ order_id, ...data }) => {
            void save(() => opsApi.tracking(order_id, data), '物流已录入', () => trackingForm.resetFields())
          }}>
            <Form.Item name="order_id" label="订单" rules={[required]}><Select showSearch options={orders.filter((item) => ['paid','shipped','in_transit'].includes(item.status) && !item.fulfillment && item.fulfillment_stage !== 'held')
              .map((item) => ({ value: item.id, label: `${item.id} · ${item.owner}` }))} /></Form.Item>
            <div className="tracking-form-fields">
              <Form.Item name="carrier" label="承运商" rules={[required]}><Input maxLength={120} /></Form.Item>
              <Form.Item name="tracking_number" label="运单号" rules={[required]}><Input maxLength={120} /></Form.Item>
              <Form.Item name="status" label="物流状态" rules={[required]}><Select options={trackingOptions} /></Form.Item>
            </div>
            <Form.Item name="note" label="物流备注"><Input maxLength={500} /></Form.Item>
            <Button type="primary" htmlType="submit" loading={saving}>录入物流</Button>
          </Form></Card>
        </div>
        <Card title="订单记录" className="records-table"><Table rowKey="id" size="small" loading={loading} dataSource={orders}
          expandable={{ expandedRowRender: (order) => <OrderDetails order={order} /> }} scroll={{ x: 650 }}
          pagination={{ pageSize: 8 }} columns={[
            { title: '订单号', dataIndex: 'id' }, { title: '买家', dataIndex: 'owner' },
            { title: '状态', render: (_, order) => <Tag color="blue">{statusNames[order.status]}</Tag> },
            { title: '金额', render: (_, order) => money(order.total_cents) },
            { title: '操作', render: (_, order) => <Space wrap><OrderOperations order={order} onDone={() => void refresh()} />
              <Button type="link" onClick={() => void showAudit(order.id)}>审计</Button></Space> },
          ]} /></Card>
      </> },
      { key: 'cases', label: '售后审核', children: <Card title="售后处理队列"
        extra={<Select aria-label="售后筛选" value={reviewOnly ? 'review' : 'all'} onChange={(value) => setReviewOnly(value === 'review')}
          options={[{ value: 'all', label: '全部售后' }, { value: 'review', label: '人工与对账' }]} />}>
        <Table rowKey="id" size="small" loading={loading}
          dataSource={reviewOnly ? cases.filter((item) => item.exception_reason || !item.automation_stage && item.status === 'submitted') : cases}
          scroll={{ x: 850 }}
          expandable={{ expandedRowRender: (item) => <CaseDetails item={item} /> }} pagination={{ pageSize: 8 }}
          columns={[
            { title: '售后单', dataIndex: 'id' }, { title: '买家', dataIndex: 'owner' },
            { title: '类型', render: (_, item) => kindNames[item.kind] },
            { title: '状态', render: (_, item) => <Tag color={item.exception_reason ? 'gold' : 'blue'}>
              {item.automation_stage && item.automation_stage !== 'completed'
                ? automationNames[item.automation_stage] : statusNames[item.status]}</Tag> },
            { title: '操作', render: (_, item) => <Space wrap size={0}>
              {(!item.automation_stage || item.automation_stage === 'manual_review' && !item.reconciliation_pending
                ? caseActions[item.status] ?? [] : []).map((action) => <Button key={action} type="link" onClick={() => {
                caseForm.resetFields(); setCaseEdit({ item, action })
              }}>{actionNames[action]}</Button>)}
              <Button type="link" onClick={() => void showAudit(item.id)}>审计</Button>
            </Space> },
          ]} />
      </Card> },
      { key: 'handoffs', label: '人工工单', children: <Card><Table rowKey="id" size="small" loading={loading} dataSource={handoffs}
        pagination={{ pageSize: 8 }} scroll={{ x: 550 }} columns={[
          { title: '编号', dataIndex: 'id' }, { title: '买家', dataIndex: 'username' }, { title: '说明', dataIndex: 'description' },
          { title: '状态', render: (_, item) => <Select aria-label={`工单 ${item.id} 状态`} value={item.status} disabled={saving}
            options={['待处理', '处理中', '已解决'].map((value) => ({ value }))}
            onChange={(status) => void save(() => opsApi.updateHandoff(item.id, status), '工单状态已更新')} /> },
        ]} /></Card> },
    ]} />
    <Drawer title={audit ? `审计 · ${audit.id}` : '审计'} open={Boolean(audit)} onClose={() => setAudit(undefined)}>
      {audit?.rows === null ? <p>正在读取审计记录…</p> : audit?.rows?.length
        ? <ol className="tracking-events">{audit.rows.map((event, index) => <li key={`${event.created_at}-${index}`}>
          <strong>{auditActions[event.action] ?? event.action}</strong> · {event.actor}
          <small>{event.previous_status && `${statusNames[event.previous_status] ?? event.previous_status} → `}
            {statusNames[event.new_status] ?? automationNames[event.new_status] ?? event.new_status} · {date(event.created_at)}</small>
        </li>)}</ol> : <Empty description="暂无审计记录" />}
    </Drawer>
    <Modal title={caseEdit ? `${actionNames[caseEdit.action]} · ${caseEdit.item.id}` : '处理售后'}
      open={Boolean(caseEdit)} onCancel={() => setCaseEdit(undefined)} onOk={() => caseForm.submit()} confirmLoading={saving} okText="保存">
      <Form layout="vertical" form={caseForm} onFinish={(values) => {
        if (caseEdit) void save(() => opsApi.updateCase(caseEdit.item.id, { ...values, action: caseEdit.action }),
          '售后状态已更新', () => setCaseEdit(undefined))
      }}>
        <Form.Item name="note" label="给买家的说明" rules={caseEdit?.action === 'reject' ? [required] : []}>
          <Input.TextArea maxLength={500} rows={3} />
        </Form.Item>
        {caseEdit?.action === 'complete' && <Form.Item name="reference"
          label={caseEdit.item.kind === 'exchange' ? '换货运单号' : '已实际处理的退款凭证'} rules={[required]}>
          <Input maxLength={120} />
        </Form.Item>}
      </Form>
    </Modal>
  </section>
}
