import { Alert, Button, Form, Input, Modal, Select, Space } from 'antd'
import { useEffect, useRef, useState } from 'react'
import { normalizeError } from '../api/errors'
import { changeNames, money, supportApi, type ChangeAction, type Confirmation, type Order, type OrderChange, type Product, type ShippingAddress } from '../api/commerce'

export function OrderChangeDialog({ orderId, action, session, onClose, onDone }: {
  orderId: string; action: ChangeAction; session: string; onClose: () => void; onDone: () => void
}) {
  const [order, setOrder] = useState<Order>()
  const [products, setProducts] = useState<Product[]>([])
  const [preview, setPreview] = useState<Confirmation>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const lock = useRef(false)
  const [form] = Form.useForm<{ address: ShippingAddress; sku: string; target_sku: string }>()
  const sourceSku = Form.useWatch('sku', form)
  useEffect(() => {
    let active = true
    Promise.all([supportApi.orders(), supportApi.products()]).then(([orders, catalog]) => {
      if (!active) return
      const current = orders.find((item) => item.id === orderId)
      if (!current) throw new Error('订单不在当前列表中，请刷新后重试')
      setOrder(current); setProducts(catalog)
      form.setFieldsValue({ address: current.address ?? undefined, sku: current.items.length === 1 ? current.items[0].sku : undefined })
    }).catch((failure) => { if (active) setError(normalizeError(failure).message) })
    return () => { active = false }
  }, [orderId, form])

  async function prepare() {
    if (!order || lock.current) return
    lock.current = true; setBusy(true); setError('')
    try {
      const values = await form.validateFields()
      const change: OrderChange = { action, expected_version: order.version }
      if (action === 'address') change.address = values.address
      if (action === 'spec') { change.sku = values.sku; change.target_sku = values.target_sku }
      setPreview(await supportApi.preview(order.id, session, change))
    } catch (failure) { setError(normalizeError(failure).message) }
    finally { lock.current = false; setBusy(false) }
  }
  async function confirm(accepted: boolean) {
    if (!preview || lock.current) return
    lock.current = true; setBusy(true); setError('')
    try {
      const result = await supportApi.confirm(preview.id, accepted)
      setPreview(result)
      if (result.status === 'completed' || result.status === 'cancelled') { onDone(); onClose() }
      if (result.status === 'failed') setError(result.result?.message ?? '订单已变化，请刷新后重新办理')
    } catch (failure) { setError(normalizeError(failure).message) }
    finally { lock.current = false; setBusy(false) }
  }
  const source = products.find((p) => p.sku === sourceSku)
  const line = order?.items.find((item) => item.sku === sourceSku)
  return <Modal title={changeNames[action]} open onCancel={onClose} footer={null} destroyOnHidden>
    <p>{orderId}</p>
    {error && <Alert type="error" title={error} />}
    {preview ? <><p style={{ whiteSpace: 'pre-wrap' }}>{preview.summary}</p>
      <p>{preview.status === 'processing' ? '结果待同步，可重试查询同一笔操作。' : preview.status === 'failed' ? '请关闭窗口并刷新订单后重新办理。' : '确认后提交业务变更。'}</p>
      <Space><Button type="primary" loading={busy} disabled={!['pending', 'processing'].includes(preview.status)} onClick={() => void confirm(true)}>
        {preview.status === 'processing' ? '查询并重试' : '确认提交'}</Button>
        {preview.status === 'pending' && <Button disabled={busy} onClick={() => void confirm(false)}>放弃本次修改</Button>}</Space>
    </> : <Form form={form} layout="vertical" disabled={!order || busy} onFinish={() => void prepare()}>
      {action === 'address' && <>
        {(['recipient', 'phone', 'province', 'city', 'district', 'detail'] as const).map((key, index) =>
          <Form.Item key={key} name={['address', key]} label={['收件人', '手机号', '省', '市', '区县', '详细地址'][index]}
            rules={[{ required: true, whitespace: true }, ...(key === 'phone' ? [{ pattern: /^1[3-9]\d{9}$/, message: '请输入大陆手机号' }] : [])]}>
            <Input maxLength={key === 'detail' ? 200 : 60} autoComplete="off" />
          </Form.Item>)}
      </>}
      {action === 'spec' && <>
        <Form.Item name="sku" label="原商品" rules={[{ required: true }]}><Select
          onChange={() => form.setFieldValue('target_sku', undefined)}
          options={order?.items.map((item) => ({ value: item.sku, label: `${item.name} · ${item.sku}` }))} /></Form.Item>
        <Form.Item name="target_sku" label="目标规格" rules={[{ required: true }]}><Select options={products
          .filter((p) => p.active && source?.spu && p.spu === source.spu && p.sku !== sourceSku && p.price_cents === line?.unit_price_cents)
          .map((p) => ({ value: p.sku, label: `${p.sku} · ${p.color} ${p.size} · ${money(p.price_cents)} · 可售 ${p.available ?? '待核实'}`,
            disabled: !p.stock_initialized || (p.available ?? 0) < (line?.quantity ?? 1) }))} /></Form.Item>
      </>}
      {action === 'cancel' && <p>整单取消会先暂停发货，退款确认后关闭订单。退款异常由运营核实。</p>}
      <Button type="primary" htmlType="submit" loading={busy} disabled={!order}>预览并确认</Button>
    </Form>}
  </Modal>
}
