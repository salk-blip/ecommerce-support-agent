import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AxiosError, AxiosHeaders, CanceledError } from 'axios'
import type { AxiosResponse, InternalAxiosRequestConfig } from 'axios'
import { authApi, healthApi } from './index'
import { supportApi } from './commerce'
import { http } from './client'
import { normalizeError, subscribeErrors } from './errors'
import { useAuthStore } from '../store/auth'

const originalAdapter = http.defaults.adapter
const user = { username: 'alice', role: 'user' as const }
const respond = (config: InternalAxiosRequestConfig, data: unknown, status = 200): AxiosResponse => ({
  config, data, status, statusText: '', headers: new AxiosHeaders({ 'x-request-id': 'trace-123' }),
})
function failure(config: InternalAxiosRequestConfig, status: number, data: unknown) {
  return new AxiosError('internal transport text', 'ERR_BAD_RESPONSE', config, undefined, respond(config, data, status))
}
beforeEach(() => {
  const entries = new Map<string, string>()
  vi.stubGlobal('sessionStorage', {
    getItem: (key: string) => entries.get(key) ?? null,
    setItem: (key: string, value: string) => entries.set(key, value),
    removeItem: (key: string) => entries.delete(key),
  })
  useAuthStore.getState().clearSession()
})
afterEach(() => { http.defaults.adapter = originalAdapter; useAuthStore.getState().clearSession(); vi.unstubAllGlobals() })

describe('后端契约与 JWT 请求', () => {
  it('聊天和历史使用相同的 session_id', async () => {
    useAuthStore.getState().setSession('jwt-token', user)
    const signal = new AbortController().signal
    const sessionId = 'chat-1'
    http.defaults.adapter = async (config) => {
      expect(config.headers.get('Authorization')).toBe('Bearer jwt-token')
      expect(config.signal).toBe(signal)
      if (config.method === 'post') {
        expect(config.url).toBe('/chat')
        expect(JSON.parse(config.data)).toEqual({ question: '物流', session_id: sessionId })
        return respond(config, { answer: '订单正在运输中' })
      }
      expect(config.url).toBe('/chat/history/chat-1')
      return respond(config, { messages: [], confirmations: [] })
    }
    expect(await supportApi.chat(sessionId, '物流', signal)).toEqual({ answer: '订单正在运输中' })
    expect((await supportApi.history(sessionId, signal)).confirmations).toEqual([])
  })

  it('登录使用表单，不携带旧令牌，保留原有响应结构', async () => {
    useAuthStore.getState().setSession('old-token', user)
    http.defaults.adapter = async (config) => {
      expect(config.url).toBe('/auth/login')
      expect(config.baseURL).toBe('/api')
      expect(config.headers.get('Authorization')).toBeUndefined()
      expect(config.headers.get('Content-Type')).toContain('application/x-www-form-urlencoded')
      expect(new URLSearchParams(config.data).get('username')).toBe('alice')
      expect(new URLSearchParams(config.data).get('password')).toBe('temporary-password')
      return respond(config, { access_token: 'new-token', token_type: 'bearer', user })
    }
    expect((await authApi.login('alice', 'temporary-password')).access_token).toBe('new-token')
  })
  it('受保护请求添加 Bearer，退出清除会话存储', async () => {
    useAuthStore.getState().setSession('jwt-token', user)
    expect(sessionStorage.getItem('ecommerce-support.jwt')).toBe('jwt-token')
    http.defaults.adapter = async (config) => {
      expect(config.headers.get('Authorization')).toBe('Bearer jwt-token')
      return respond(config, { message: '身份验证成功', user })
    }
    expect((await authApi.me()).user).toEqual(user)
    useAuthStore.getState().clearSession()
    expect(sessionStorage.getItem('ecommerce-support.jwt')).toBeNull()
    expect(useAuthStore.getState().status).toBe('anonymous')
  })
  it('401 清除失效会话，403 保留已认证会话', async () => {
    for (const status of [403, 401]) {
      useAuthStore.getState().setSession('token', user)
      http.defaults.adapter = async (config) => { throw failure(config, status, { detail: '拒绝访问' }) }
      await expect(http.get('/auth/me', { silent: true })).rejects.toMatchObject({ status })
      expect(useAuthStore.getState().token).toBe(status === 401 ? null : 'token')
    }
  })
  it('旧请求迟到的 401 不清除新会话', async () => {
    useAuthStore.getState().setSession('old', user)
    http.defaults.adapter = async (config) => {
      useAuthStore.getState().setSession('new', user)
      throw failure(config, 401, { detail: '旧令牌过期' })
    }
    await expect(http.get('/auth/me', { silent: true })).rejects.toMatchObject({ status: 401 })
    expect(useAuthStore.getState().token).toBe('new')
  })
  it('健康探测不带身份且失败时不弹全局提示', async () => {
    useAuthStore.getState().setSession('token', user)
    const listener = vi.fn()
    const unsubscribe = subscribeErrors(listener)
    try {
      http.defaults.adapter = async (config) => {
        expect(config.headers.get('Authorization')).toBeUndefined()
        expect(config.timeout).toBe(5000)
        throw failure(config, 503, { error: { code: 'SERVICE_NOT_READY', message: '未就绪', request_id: 'r' } })
      }
      await expect(healthApi.ready()).rejects.toMatchObject({ code: 'SERVICE_NOT_READY', requestId: 'r' })
      expect(listener).not.toHaveBeenCalled()
    } finally { unsubscribe() }
  })
})

describe('统一错误处理', () => {
  it('保留后端错误码、请求编号和 Retry-After 并发出一次通知', async () => {
    const listener = vi.fn()
    const unsubscribe = subscribeErrors(listener)
    try {
      http.defaults.adapter = async (config) => {
        const error = failure(config, 429, { error: { code: 'RATE_LIMITED', message: '请求过于频繁', request_id: 'body-id' } })
        error.response!.headers['retry-after'] = '12'
        throw error
      }
      await expect(http.get('/tickets')).rejects.toMatchObject({ status: 429, code: 'RATE_LIMITED', requestId: 'body-id', retryAfter: '12' })
      expect(listener).toHaveBeenCalledTimes(1)
    } finally { unsubscribe() }
  })
  it('兼容旧 detail 和 422 校验列表，并支持响应头中的请求编号', async () => {
    http.defaults.adapter = async (config) => { throw failure(config, 422, { detail: [{ type: 'missing', loc: ['body', 'question'], msg: 'Field required' }] }) }
    await expect(http.get('/chat', { silent: true })).rejects.toMatchObject({ message: 'body.question：Field required', requestId: 'trace-123' })
  })
  it('取消请求不显示错误通知', async () => {
    const listener = vi.fn()
    const unsubscribe = subscribeErrors(listener)
    try {
      http.defaults.adapter = async () => { throw new CanceledError() }
      await expect(http.get('/health/ready')).rejects.toBeInstanceOf(CanceledError)
      expect(listener).not.toHaveBeenCalled()
    } finally { unsubscribe() }
  })
  it('网络和超时信息不暴露原始内部文本', () => {
    expect(normalizeError(new AxiosError('secret', 'ECONNABORTED')).message).toBe('请求超时，请稍后重试。')
    expect(normalizeError(new AxiosError('secret', 'ERR_NETWORK')).message).toContain('无法连接后端')
    expect(normalizeError(new Error('secret')).message).not.toContain('secret')
  })
})
