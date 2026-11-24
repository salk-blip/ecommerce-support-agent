import { App, Button, Form, Input, InputNumber, Modal, Space, Table } from 'antd'
import { useRef, useState } from 'react'
import { opsApi, type Order, type Product } from '../api/commerce'

export function InventoryActions({ product, onDone }: { product: Product; onDone: () => void }) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [events, setEvents] = useState<{ action: string; quantity: number; note: string; created_at: string }[]>()
  const attempt = useRef<{ body: string; key: string } | undefined>(undefined)
  const { message } = App.useApp()
  async function save(values: { on_hand: number; reason: string }) {
    if (busy) return
    const body = JSON.stringify({ ...values, version: product.stock_version })
    if (attempt.current?.body !== body) attempt.current = { body, key: crypto.randomUUID().replaceAll('-', '') }
    setBusy(true)
    try {
      await opsApi.stock(product.sku, values.on_hand, product.stock_version, values.reason, attempt.current.key)
      setOpen(false); onDone(); void message.success('库存已调整')
    } catch { /* shared notifier */ }
    finally { setBusy(false) }
  }
  return <Space>
    <Button type="link" onClick={() => setOpen(true)}>库存</Button>
    <Button type="link" onClick={() => void opsApi.stockEvents(product.sku).then(setEvents)}>流水</Button>
    <Modal title={`库存 · ${product.sku}`} open={open} onCancel={() => setOpen(false)} footer={null} destroyOnHidden>
      <p>已预留 {product.reserved} 件，可售 {product.available ?? '待初始化'} 件。</p>
      <Form layout="vertical" initialValues={{ on_hand: product.on_hand ?? 0 }} onFinish={(value) => void save(value)}>
        <Form.Item name="on_hand" label="盘点后的在库数量" rules={[{ required: true }]}><InputNumber min={product.reserved} max={1000000} precision={0} /></Form.Item>
        <Form.Item name="reason" label="调整原因" rules={[{ required: true, min: 2 }]}><Input maxLength={200} /></Form.Item>
        <Button type="primary" htmlType="submit" loading={busy}>保存库存</Button>
      </Form>
    </Modal>
    <Modal title={`库存流水 · ${product.sku}`} open={Boolean(events)} onCancel={() => setEvents(undefined)} footer={null}>
      <Table dataSource={events} rowKey={(r) => r.created_at + r.action + r.quantity} size="small" columns={[
        { title: '动作', render: (_, row) => ({ reserve: '预留', release: '释放', ship: '出库', adjust: '盘点调整', inspection_restock: '验货入库' }[row.action] ?? row.action) },
        { title: '数量', dataIndex: 'quantity' }, { title: '原因', dataIndex: 'note' }, { title: '时间', dataIndex: 'created_at' },
      ]} />
    </Modal>
  </Space>
}

export function OrderOperations({ order, onDone }: { order: Order; onDone: () => void }) {
  const [busy, setBusy] = useState(false)
  const [action, setAction] = useState<string>()
  const [note, setNote] = useState('')
  async function submit() {
    if (!action || busy) return
    setBusy(true)
    try { await opsApi.orderEvent(order, action, note); setAction(undefined); setNote(''); onDone() }
    catch { /* shared notifier */ }
    finally { setBusy(false) }
  }
  const options: { value: string; label: string }[] = []
  if (order.status === 'paid' && order.fulfillment_stage === 'pending' && !order.fulfillment) {
    options.push({ value: 'pick', label: '开始拣货' })
    if (!order.inventory_managed) options.push({ value: 'adopt_stock', label: '接管历史库存' })
  }
  if (order.status === 'delivered') options.push({ value: 'complete', label: '完成订单' })
  if (order.cancellation_status === 'manual_review') options.push(
    { value: 'retry_cancel', label: '重试退款' }, { value: 'abort_cancel', label: '核实并撤销取消' })
  return <Space wrap>{options.map((option) => <Button type="link" key={option.value} onClick={() => setAction(option.value)}>{option.label}</Button>)}
    <Modal title={options.find((v) => v.value === action)?.label} open={Boolean(action)} onCancel={() => setAction(undefined)} onOk={() => void submit()} confirmLoading={busy}>
      <p>{order.id}</p>
      <p>{action === 'adopt_stock' ? '请确认期初库存包含此旧订单商品，接管会预留订单商品数量。' : '请核对订单状态及供应商结果后提交。'}</p>
      <Input.TextArea value={note} onChange={(event) => setNote(event.target.value)} maxLength={200} placeholder="核实说明（退款异常处理必填）" />
    </Modal>
  </Space>
}
