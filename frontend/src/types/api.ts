export interface User { username: string; role: 'user' | 'admin' }
export interface LoginResponse { access_token: string; token_type: string; user: User }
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
export interface ChatMessage {
  id: number; role: string; content: string; created_at: string | null; references?: KnowledgeReference[]
}
