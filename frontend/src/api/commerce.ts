import { http } from './client'
import type { ChatMessage, KnowledgeReference, Ticket } from '../types/api'

export type Category = '服饰' | '美妆' | '家电' | '其他'
export type CaseKind = 'refund' | 'return_refund' | 'exchange'
export type CaseAction = 'approve' | 'reject' | 'receive_return' | 'complete'
export type TrackingStatus = 'shipped' | 'in_transit' | 'delivered'
export const kindNames: Record<CaseKind, string> = { refund: '仅退款', return_refund: '退货退款', exchange: '换货' }
export const actionNames: Record<CaseAction, string> = {
  approve: '通过审核', reject: '驳回申请', receive_return: '确认收到退货', complete: '登记完成',
}
export const statusNames: Record<string, string> = {
  cancelled: '已取消', completed: '已完成', pending: '待处理', held: '暂停履约', picking: '拣货打包', closed: '已关闭',
  paid: '待发货', shipped: '已发货', in_transit: '运输中', delivered: '已签收',
  submitted: '已提交', approved: '已审核', waiting_return: '待退货', processing: '处理中',
  rejected: '已驳回', refunded: '已退款', exchanged: '已换货', active: '在售', inactive: '已下架',
}
export const money = (cents: number) => new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' }).format(cents / 100)
export const date = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false })

export interface ProductDraft { sku: string; name: string; category: Category; price_cents: number; description: string; active: boolean; spu?: string; color?: string; size?: string }
export interface Product extends ProductDraft { updated_at: string; stock_initialized: boolean; on_hand: number | null; reserved: number; available: number | null; stock_version: number }
export interface OrderDraft { owner: string; items: { sku: string; quantity: number }[] }
export interface TrackingDraft { carrier: string; tracking_number: string; status: TrackingStatus; note?: string }
export interface Tracking extends TrackingDraft { created_at: string }
export interface Order {
  id: string; owner: string; status: TrackingStatus | 'paid' | 'cancelled' | 'completed'; created_at: string; total_cents: number
  items: { sku: string; name: string; quantity: number; unit_price_cents: number }[]
  tracking: Tracking[]
  fulfillment?: 'held' | 'closed' | null
  version: number; fulfillment_stage: string; allowed_actions: ChangeAction[]; inventory_managed: boolean
  cancellation_status?: string | null; cancellation_reason?: string | null; address?: ShippingAddress | null
}
export type ChangeAction = 'cancel' | 'address' | 'spec'
export const changeNames: Record<ChangeAction, string> = { cancel: '取消订单', address: '修改地址', spec: '修改规格' }
export interface ShippingAddress { recipient: string; phone: string; province: string; city: string; district: string; detail: string }
export interface OrderChange { action: ChangeAction; expected_version: number; address?: ShippingAddress; sku?: string; target_sku?: string }
export interface AfterSale {
  id: string; order_id: string; owner: string; sku: string; kind: CaseKind; reason: string; status: string
  amount_cents: number; public_note: string; reference: string | null; created_at: string; updated_at: string; version: number
  automation_stage?: string | null; exception_reason?: string | null; return_tracking?: string | null
  replacement_sku?: string | null; reconciliation_pending?: boolean
  timeline?: { action: string; stage: string; created_at: string }[]
}
export const automationNames: Record<string, string> = {
  refund_pending: '退款处理中', preparing_return: '生成退货运单', awaiting_return: '等待寄回',
  awaiting_inspection: '退货已签收，等待验货', replacement_pending: '等待换货发出',
  manual_review: '待人工处理', completed: '处理完成', reconciliation_pending: '供应商待对账',
}
export const milestoneNames: Record<string, string> = {
  ...actionNames, submit: '提交申请', auto_eligible: '自动审核通过', auto_review: '转运营复核',
  provider_label: '生成退货运单', provider_received: '仓库签收', provider_inspection_ok: '验货通过',
  provider_inspection_failed: '验货未通过', provider_refunded: '退款已确认', provider_sent: '换货已发出',
  provider_failed: '供应商未受理', reconcile: '进入供应商对账',
}
export interface CaseUpdate { action: CaseAction; note?: string; reference?: string }
export interface Audit { actor: string; action: string; previous_status: string | null; new_status: string; created_at: string }
export interface Confirmation {
  id: string; kind: 'after_sales' | 'handoff' | 'order_change'; summary: string
  status: 'pending' | 'processing' | 'completed' | 'cancelled' | 'expired' | 'failed'
  result: { id?: string; ticket_id?: number; message?: string } | null
}
export interface SupportAnswer {
  answer: string; intent: string; response_type: string; references?: KnowledgeReference[]
  clarification?: string[]; confirmation?: Confirmation | null
  history_saved?: boolean
  order_action?: { order_id: string; action: ChangeAction } | null
}
export interface History { messages: ChatMessage[]; confirmations: Confirmation[] }

export const supportApi = {
  async products() { return (await http.get<Product[]>('/support/products')).data },
  async preview(order: string, session_id: string, change: OrderChange) {
    return (await http.post<Confirmation>(`/support/orders/${order}/preview`, { session_id, change })).data
  },
  async history(id: string, signal?: AbortSignal) {
    return (await http.get<History>(`/chat/history/${id}`, { signal, silent: true })).data
  },
  async chat(session_id: string, question: string, signal?: AbortSignal) {
    return (await http.post<SupportAnswer>('/chat', { session_id, question }, { signal, silent: true })).data
  },
  async confirm(id: string, confirmed: boolean) {
    return (await http.post<Confirmation>(`/chat/confirmations/${id}`, { confirmed }, { silent: true })).data
  },
  async status(id: string) {
    return (await http.get<Confirmation>(`/chat/confirmations/${id}`, { silent: true })).data
  },
  async orders() { return (await http.get<Order[]>('/support/orders')).data },
  async cases() { return (await http.get<AfterSale[]>('/support/cases')).data },
  async handoffs() { return (await http.get<Ticket[]>('/support/handoffs')).data },
}

export const opsApi = {
  async stock(sku: string, on_hand: number, expected_version: number, reason: string, key: string) {
    return (await http.put(`/ops/products/${sku}/stock`, { on_hand, expected_version, reason },
      { headers: { 'Idempotency-Key': key } })).data
  },
  async stockEvents(sku: string) { return (await http.get<{ action: string; quantity: number; note: string; created_at: string }[]>(`/ops/products/${sku}/stock-events`)).data },
  async orderEvent(order: Order, action: string, note = '') {
    return (await http.post<Order>(`/ops/orders/${order.id}/events`, { action, expected_version: order.version, note })).data
  },
  async products() { return (await http.get<Product[]>('/ops/products')).data },
  async saveProduct(product: ProductDraft) { return (await http.put<Product>('/ops/products', { ...product, spu: product.spu || undefined })).data },
  async orders() { return (await http.get<Order[]>('/ops/orders')).data },
  async createOrder(order: OrderDraft, key: string) {
    return (await http.post<Order>('/ops/orders', order, { headers: { 'Idempotency-Key': key } })).data
  },
  async tracking(id: string, event: TrackingDraft) {
    return (await http.post<Order>(`/ops/orders/${id}/tracking`, event)).data
  },
  async cases() { return (await http.get<AfterSale[]>('/ops/cases')).data },
  async updateCase(id: string, event: CaseUpdate) {
    return (await http.post<AfterSale>(`/ops/cases/${id}/events`, event)).data
  },
  async audit(id: string) { return (await http.get<Audit[]>(`/ops/audit/${id}`)).data },
  async handoffs() { return (await http.get<Ticket[]>('/ops/handoffs')).data },
  async updateHandoff(id: number, status: string) {
    return (await http.put<Ticket>(`/ops/handoffs/${id}`, { status })).data
  },
}
