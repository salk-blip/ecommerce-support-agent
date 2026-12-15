import { App, Button, Form, Input, InputNumber, Modal, Space, Table, Tag } from 'antd'
import { useRef, useState } from 'react'
import { date, opsApi, type Order, type Product } from '../api/commerce'

const stockActionMeta: Record<string, { label: string; color: string }> = {
  reserve: { label: '预留', color: 'orange' },
  release: { label: '释放', color: 'cyan' },
  ship: { label: '出库', color: 'blue' },
  adjust: { label: '盘点调整', color: 'purple' },
  inspection_restock: { label: '验货入库', color: 'green' },
}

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
      setOpen(false)
      onDone()
      void message.success('库存已调整')
    } catch { /* shared notifier */ }
    finally { setBusy(false) }
  }

  return (
    <Space size={0}>
      <Button type="link" size="small" onClick={() => setOpen(true)}>库存</Button>
      <Button type="link" size="small" onClick={() => void opsApi.stockEvents(product.sku).then(setEvents)}>流水</Button>
      <Modal title={`库存盘点 · ${product.sku}`} open={open} onCancel={() => setOpen(false)} footer={null} destroyOnHidden>
        <p style={{ marginBottom: 14 }}>
          当前已预留 <strong>{product.reserved}</strong> 件，可售 <strong>{product.available ?? '待初始化'}</strong> 件（库存版本 v{product.stock_version}）。
        </p>
        <Form layout="vertical" initialValues={{ on_hand: product.on_hand ?? 0 }} onFinish={(value) => void save(value)}>
          <Form.Item name="on_hand" label="盘点后的在库数量" rules={[{ required: true, message: '请输入在库数量' }]}>
            <InputNumber min={product.reserved} max={1000000} precision={0} style={{ width: '100%' }} />
          </Form.Item>
          <Form.Item name="reason" label="调整原因" rules={[{ required: true, min: 2, message: '请填写至少 2 个字的调整原因' }]}>
            <Input maxLength={200} placeholder="如：期初盘点录入、仓库复盘补货" />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={busy}>保存库存</Button>
        </Form>
      </Modal>
      <Modal title={`库存流水 · ${product.sku}`} open={Boolean(events)} onCancel={() => setEvents(undefined)} footer={null} width={640}>
        <Table
          dataSource={events}
          rowKey={(r) => `${r.created_at}-${r.action}-${r.quantity}-${r.note}`}
          size="small"
          pagination={{ pageSize: 8 }}
          columns={[
            {
              title: '动作',
              width: 100,
              render: (_, row) => {
                const meta = stockActionMeta[row.action]
                return <Tag color={meta?.color ?? 'default'}>{meta?.label ?? row.action}</Tag>
              },
            },
            { title: '变动数量', dataIndex: 'quantity', width: 90 },
            { title: '说明', dataIndex: 'note' },
            { title: '时间', width: 170, render: (_, row) => date(row.created_at) },
          ]}
        />
      </Modal>
    </Space>
  )
}

export function OrderOperations({ order, onDone }: { order: Order; onDone: () => void }) {
  const [busy, setBusy] = useState(false)
  const [action, setAction] = useState<string>()
  const [note, setNote] = useState('')
  const { message } = App.useApp()

  const requiresNote = action === 'retry_cancel' || action === 'abort_cancel'

  function close() {
    setAction(undefined)
    setNote('')
  }

  async function submit() {
    if (!action || busy) return
    const trimmed = note.trim()
    if (requiresNote && trimmed.length < 2) {
      void message.warning('退款异常处理必须填写至少 2 个字的核实说明')
      return
    }
    setBusy(true)
    try {
      await opsApi.orderEvent(order, action, trimmed)
      close()
      onDone()
      void message.success('订单操作已提交')
    } catch { /* shared notifier */ }
    finally { setBusy(false) }
  }

  const options: { value: string; label: string }[] = []
  if (order.status === 'paid' && order.fulfillment_stage === 'pending' && !order.fulfillment) {
    options.push({ value: 'pick', label: '开始拣货' })
    if (!order.inventory_managed) options.push({ value: 'adopt_stock', label: '接管历史库存' })
  }
  if (order.status === 'delivered') options.push({ value: 'complete', label: '完成订单' })
  if (order.cancellation_status === 'manual_review') {
    options.push(
      { value: 'retry_cancel', label: '重试退款' },
      { value: 'abort_cancel', label: '核实并撤销取消' },
    )
  }

  return (
    <Space wrap size={0}>
      {options.map((option) => (
        <Button type="link" size="small" key={option.value} onClick={() => { setNote(''); setAction(option.value) }}>
          {option.label}
        </Button>
      ))}
      <Modal
        title={options.find((v) => v.value === action)?.label}
        open={Boolean(action)}
        onCancel={close}
        onOk={() => void submit()}
        confirmLoading={busy}
        okText="确认提交"
      >
        <p style={{ marginBottom: 6 }}>订单号：<strong>{order.id}</strong>（版本 v{order.version}）</p>
        <p className="muted" style={{ marginBottom: 12 }}>
          {action === 'adopt_stock'
            ? '请确认期初库存包含此旧订单商品，接管会预留订单商品数量。'
            : '请核对订单状态及供应商结果后提交。'}
        </p>
        <Input.TextArea
          value={note}
          onChange={(event) => setNote(event.target.value)}
          maxLength={200}
          rows={3}
          placeholder={requiresNote ? '必填：请填写退款异常核实说明（至少 2 字）' : '可选备注说明'}
        />
      </Modal>
    </Space>
  )
}
