import axios from 'axios'
import type { ErrorResponse } from '../types/api'

export class ApiError extends Error {
  status?: number
  code?: string
  requestId?: string
  retryAfter?: string
  constructor(message: string, fields: { status?: number; code?: string; requestId?: string; retryAfter?: string } = {}) {
    super(message)
    this.name = 'ApiError'
    Object.assign(this, fields)
  }
}
export function normalizeError(error: unknown): ApiError {
  if (error instanceof ApiError) return error
  if (!axios.isAxiosError<ErrorResponse>(error)) return new ApiError('请求失败，请稍后重试。')
  const response = error.response
  const value = response?.data?.error?.message ?? response?.data?.detail
  const fallback = !response
    ? (error.code === 'ECONNABORTED' ? '请求超时，请稍后重试。' : '无法连接后端，请确认服务已经启动。')
    : '请求失败，请稍后重试。'
  const text = typeof value === 'string' ? value : Array.isArray(value)
    ? value.slice(0, 3).map((issue) => `${issue.loc?.join('.') || '参数'}：${issue.msg}`).join('；') : fallback
  return new ApiError(text, {
    status: response?.status, code: response?.data?.error?.code,
    requestId: response?.data?.error?.request_id || response?.headers['x-request-id'],
    retryAfter: response?.headers['retry-after'],
  })
}
const listeners = new Set<(error: ApiError) => void>()
export function subscribeErrors(listener: (error: ApiError) => void) {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}
export function emitError(error: ApiError) { listeners.forEach((listener) => listener(error)) }
