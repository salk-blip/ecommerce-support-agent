export interface User { username: string; role: 'user' | 'admin' }
export interface LoginResponse { access_token: string; token_type: string; user: User }
export interface RegisterResponse { message: string; username: string; user_id: number }
export interface IdentityResponse { message: string; user: User }
export interface ValidationIssue { type: string; loc: (string | number)[]; msg: string }
export interface ErrorResponse {
  error?: { code: string; message: string | ValidationIssue[]; request_id: string }
  detail?: string | ValidationIssue[]
}
export interface HealthResponse { status: 'alive' | 'ready' }
export interface Ticket {
  id: number; username: string; title: string; description: string; status: string; created_at: string
}
export interface KnowledgeReference {
  title: string; steps: string; source_id: string; source_name: string; source_version: string
  document_id?: string; source_location?: string
}
export type FeedbackRating = 'up' | 'down'
export type FeedbackReason = '答非所问' | '政策过时' | '查单不准' | '语气生硬' | '其他'
export type FeedbackStatus = 'open' | 'resolved' | 'ignored'
export interface MessageFeedback {
  rating: FeedbackRating
  reason_tag?: FeedbackReason | null
  comment?: string | null
}
export interface FeedbackReceipt extends MessageFeedback {
  message_id: number
  updated_at: string
}
export interface BadcaseItem extends FeedbackReceipt {
  id: number
  username: string
  session_id: string
  question: string | null
  answer: string
  intent: string | null
  trace_id: string | null
  references: KnowledgeReference[]
  review_status: FeedbackStatus
  reviewer_note: string | null
  created_at: string
}
export interface BadcaseListResponse {
  items: BadcaseItem[]
}
export interface EvaluationCandidate {
  question: string
  observed_intent: string | null
  reason_tag: FeedbackReason | null
}
export interface ChatMessage {
  id: number; role: string; content: string; created_at: string | null; references?: KnowledgeReference[]
  feedback?: MessageFeedback | null
  clientKey?: string
}
export interface ChatSessionMeta {
  session_id: string
  title: string
  created_at?: string
  updated_at: string
  preview?: string
  persisted?: boolean
}
export interface ChatSessionsResponse {
  items: ChatSessionMeta[]
}
export interface ObservabilityStage {
  count: number
  p95_ms: number
  cache_hits: number
  prompt_tokens: number
  completion_tokens: number
}
export interface TraceSpan {
  trace_id: string
  span_id: string
  parent_id: string | null
  stage: string
  ok: boolean
  duration_ms: number
  intent?: string
  confidence?: number
  article_id?: string
  version?: string
  candidates?: number
  cache_hit?: boolean
  rewritten?: boolean
  operation?: string
  model?: string
  prompt_tokens?: number
  completion_tokens?: number
  total_tokens?: number
  estimated_cost?: number
  error_type?: string
  fallback?: boolean
}
export interface ObservabilitySnapshot {
  process_totals: Record<string, number>
  recent_stages: Record<string, ObservabilityStage>
  events: TraceSpan[]
}
export interface QueueBucket {
  status: string
  count: number
  max_attempts: number
  overdue_seconds: number
}
export interface QueueMetrics {
  provider_jobs?: QueueBucket[]
  order_cancellations?: QueueBucket[]
  [key: string]: QueueBucket[] | undefined
}
export type KnowledgeMode = 'hybrid' | 'lexical'
export interface KnowledgeArticle {
  id: string
  category: string
  title: string
  keywords: string[]
  answer: string
  source: string
  merchant: string
  channel: string
  sku: string
  effective_from: string
  effective_until: string
  policy_version: string
  document_id: string
  source_location: string
}
export interface KnowledgeArticlesResponse {
  version: string
  mode: KnowledgeMode
  total: number
  items: KnowledgeArticle[]
  categories: string[]
}
export interface KnowledgePreviewRequest {
  filename: string
  content: string
  category: string
  merchant?: string
  channel?: string
  policy_version?: string
  max_chars?: number
  overlap?: number
}
export interface KnowledgePreviewResponse {
  chunks: KnowledgeArticle[]
  count: number
  warnings: string[]
}
export interface KnowledgeReleaseResult {
  version: string
  articles: number
  duplicates_removed: number
  mode: KnowledgeMode
  reloaded: boolean
}
export interface KnowledgeVersionItem {
  version: string
  articles: number
  mode: KnowledgeMode
  collection: string | null
  active: boolean
}
export interface KnowledgeVersionsResponse {
  current_version: string
  items: KnowledgeVersionItem[]
}
export interface AttachmentReceipt {
  id: string
  mime_type: string
  size_bytes: number
  created_at: string
}
export interface VisionAdvice {
  summary: string
  confidence: string
  advisory_only: true
}
