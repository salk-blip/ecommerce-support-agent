import { http } from './client'
import type {
  AttachmentReceipt, BadcaseItem, BadcaseListResponse, ChatMessage, ChatSessionMeta, ChatSessionsResponse,
  EvaluationCandidate, FeedbackRating, FeedbackReason, FeedbackReceipt, FeedbackStatus,
  KnowledgeArticle, KnowledgeArticlesResponse, KnowledgePreviewRequest, KnowledgePreviewResponse,
  KnowledgeReference, KnowledgeReleaseResult, KnowledgeVersionsResponse,
  ObservabilitySnapshot, QueueMetrics, Ticket, VisionAdvice,
} from '../types/api'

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
  queued: '排队中', manual_review: '待人工核实', aborted: '已撤销', failed: '失败',
}
export const statusColors: Record<string, string> = {
  paid: 'orange',
  picking: 'cyan',
  shipped: 'processing',
  in_transit: 'blue',
  delivered: 'green',
  completed: 'success',
  cancelled: 'default',
  closed: 'default',
  held: 'gold',
  submitted: 'gold',
  approved: 'cyan',
  waiting_return: 'orange',
  processing: 'processing',
  rejected: 'error',
  refunded: 'success',
  exchanged: 'success',
  queued: 'blue',
  manual_review: 'warning',
  failed: 'error',
  aborted: 'default',
}
export const ticketStatusColors: Record<string, string> = {
  待处理: 'warning',
  处理中: 'processing',
  已解决: 'success',
}
export const feedbackReasons: FeedbackReason[] = ['答非所问', '政策过时', '查单不准', '语气生硬', '其他']
export const feedbackStatusNames: Record<FeedbackStatus, string> = {
  open: '待处理',
  resolved: '已处理',
  ignored: '已忽略',
}
export const feedbackStatusColors: Record<FeedbackStatus, string> = {
  open: 'warning',
  resolved: 'success',
  ignored: 'default',
}
const ALLOWED_IMAGE_EXTS = ['.jpg', '.jpeg', '.png', '.webp']
const MAX_IMAGE_BYTES = 5 * 1024 * 1024
export function validateAttachmentFile(file: File): string | null {
  const lower = file.name.toLowerCase()
  if (!ALLOWED_IMAGE_EXTS.some((ext) => lower.endsWith(ext))) {
    return '仅支持 JPG、PNG 或 WebP 格式的图片'
  }
  if (file.size > MAX_IMAGE_BYTES) {
    return '单张图片大小不能超过 5 MB'
  }
  return null
}
export const stageNames: Record<string, string> = {
  chat: '整轮对话',
  intent_rules: '规则意图识别',
  intent_classification: '模型意图路由',
  intent_model: '分类模型调用',
  knowledge: '知识问答节点',
  query_rewrite: '追问改写',
  retrieval: '混合知识检索',
  reranker: '精排打分',
  business: '业务服务节点',
  llm_call: '大模型调用',
}
export const money = (cents: number) => new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY' }).format(cents / 100)
export const date = (value: string) => {
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return value
  return parsed.toLocaleString('zh-CN', { hour12: false })
}
export const shortTime = (value: string | null | undefined) => {
  if (!value) return ''
  const parsed = new Date(value)
  if (Number.isNaN(parsed.getTime())) return ''
  return parsed.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit', hour12: false })
}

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
  attachment_ids?: string[]
  timeline?: { action: string; stage: string; created_at: string }[]
}
export const automationNames: Record<string, string> = {
  refund_pending: '退款处理中', preparing_return: '生成退货运单', awaiting_return: '等待寄回',
  awaiting_inspection: '退货已签收，等待验货', replacement_pending: '等待换货发出',
  manual_review: '待人工处理', completed: '处理完成', reconciliation_pending: '供应商待对账',
}
export const automationColors: Record<string, string> = {
  refund_pending: 'processing',
  preparing_return: 'cyan',
  awaiting_return: 'orange',
  awaiting_inspection: 'blue',
  replacement_pending: 'cyan',
  manual_review: 'warning',
  completed: 'success',
  reconciliation_pending: 'gold',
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
export interface History {
  messages: ChatMessage[]
  confirmations: Confirmation[]
  has_more?: boolean
  next_before_id?: number | null
}

export const supportApi = {
  async products() { return (await http.get<Product[]>('/support/products')).data },
  async preview(order: string, session_id: string, change: OrderChange) {
    return (await http.post<Confirmation>(`/support/orders/${order}/preview`, { session_id, change })).data
  },
  async sessions(limit = 30, signal?: AbortSignal) {
    return (await http.get<ChatSessionsResponse>('/chat/sessions', { params: { limit }, signal, silent: true })).data.items
  },
  async renameSession(id: string, title: string) {
    return (await http.patch<ChatSessionMeta>(`/chat/sessions/${encodeURIComponent(id)}`, { title })).data
  },
  async deleteSession(id: string) {
    await http.delete(`/chat/sessions/${encodeURIComponent(id)}`)
  },
  async history(id: string, signal?: AbortSignal, options?: { beforeId?: number; limit?: number }) {
    const params = options && (options.beforeId !== undefined || options.limit !== undefined)
      ? {
          ...(options.beforeId !== undefined ? { before_id: options.beforeId } : {}),
          ...(options.limit !== undefined ? { limit: options.limit } : {}),
        }
      : undefined
    return (await http.get<History>(`/chat/history/${id}`, { signal, silent: true, ...(params ? { params } : {}) })).data
  },
  async setFeedback(messageId: number, payload: { rating: FeedbackRating; reason_tag?: FeedbackReason | null; comment?: string | null }) {
    return (await http.put<FeedbackReceipt>(`/chat/messages/${messageId}/feedback`, payload)).data
  },
  async clearFeedback(messageId: number) {
    await http.delete(`/chat/messages/${messageId}/feedback`)
  },
  async chat(session_id: string, question: string, signal?: AbortSignal) {
    return (await http.post<SupportAnswer>('/chat', { session_id, question }, { signal, silent: true })).data
  },
  async confirm(id: string, confirmed: boolean, attachmentIds?: string[]) {
    const body = confirmed && attachmentIds?.length
      ? { confirmed, attachment_ids: attachmentIds }
      : { confirmed }
    return (await http.post<Confirmation>(`/chat/confirmations/${id}`, body, { silent: true })).data
  },
  async uploadAttachment(file: File) {
    const form = new FormData()
    form.append('file', file)
    return (await http.post<AttachmentReceipt>('/support/attachments', form)).data
  },
  async fetchAttachmentBlob(id: string, signal?: AbortSignal) {
    return (await http.get<Blob>(`/support/attachments/${encodeURIComponent(id)}`, {
      responseType: 'blob',
      signal,
      silent: true,
    })).data
  },
  async attachCase(caseId: string, attachmentIds: string[]) {
    return (await http.post<AfterSale>(`/support/cases/${encodeURIComponent(caseId)}/attachments`, {
      attachment_ids: attachmentIds,
    })).data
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
  async observability() {
    return (await http.get<ObservabilitySnapshot>('/ops/observability')).data
  },
  async trace(identifier: string) {
    return (await http.get<ObservabilitySnapshot>(`/ops/observability/traces/${encodeURIComponent(identifier)}`)).data
  },
  async queueMetrics() {
    return (await http.get<QueueMetrics>('/ops/queue-metrics')).data
  },
  async feedback(params: {
    rating?: 'all' | FeedbackRating
    review_status?: 'all' | FeedbackStatus
    reason_tag?: FeedbackReason
    limit?: number
  } = {}) {
    return (await http.get<BadcaseListResponse>('/ops/feedback', { params })).data.items
  },
  async reviewFeedback(feedbackId: number, payload: { review_status: FeedbackStatus; reviewer_note?: string | null }) {
    return (await http.patch<BadcaseItem>(`/ops/feedback/${feedbackId}`, payload)).data
  },
  async exportFeedback(reviewStatus: 'all' | FeedbackStatus = 'open') {
    return (await http.get<EvaluationCandidate[]>('/ops/feedback/export', {
      params: { review_status: reviewStatus },
    })).data
  },
  async knowledgeArticles(params: {
    q?: string
    category?: string
    merchant?: string
    page?: number
    page_size?: number
  } = {}) {
    return (await http.get<KnowledgeArticlesResponse>('/ops/knowledge/articles', { params })).data
  },
  async previewKnowledgeChunks(payload: KnowledgePreviewRequest) {
    return (await http.post<KnowledgePreviewResponse>('/ops/knowledge/preview-chunks', payload)).data
  },
  async publishKnowledge(articles: KnowledgeArticle[], mode: 'merge' | 'replace' = 'merge') {
    return (await http.post<KnowledgeReleaseResult>('/ops/knowledge/publish', { articles, mode })).data
  },
  async knowledgeVersions() {
    return (await http.get<KnowledgeVersionsResponse>('/ops/knowledge/versions')).data
  },
  async activateKnowledgeVersion(version: string) {
    return (await http.post<KnowledgeReleaseResult>(`/ops/knowledge/versions/${encodeURIComponent(version)}/activate`)).data
  },
  async visionReview(caseId: string) {
    return (await http.post<VisionAdvice>(`/ops/cases/${encodeURIComponent(caseId)}/vision-review`, undefined, {
      silent: true,
    })).data
  },
}
