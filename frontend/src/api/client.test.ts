import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AxiosError, AxiosHeaders, CanceledError } from 'axios'
import type { AxiosResponse, InternalAxiosRequestConfig } from 'axios'
import { authApi, healthApi } from './index'
import { opsApi, supportApi, validateAttachmentFile } from './commerce'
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

  it('会话列表、重命名、删除与历史游标分页契约一致', async () => {
    useAuthStore.getState().setSession('jwt-token', user)
    http.defaults.adapter = async (config) => {
      expect(config.headers.get('Authorization')).toBe('Bearer jwt-token')
      if (config.url === '/chat/sessions' && config.method === 'get') {
        expect(config.params).toEqual({ limit: 30 })
        return respond(config, {
          items: [{ session_id: 's-1', title: '物流查询', preview: '运输中', updated_at: '2026-12-04T08:00:00Z' }],
        })
      }
      if (config.url === '/chat/sessions/s-1' && config.method === 'patch') {
        expect(JSON.parse(config.data)).toEqual({ title: '改名后' })
        return respond(config, { session_id: 's-1', title: '改名后', preview: '运输中', updated_at: '2026-12-04T08:01:00Z' })
      }
      if (config.url === '/chat/sessions/s-1' && config.method === 'delete') {
        return respond(config, '', 204)
      }
      if (config.url === '/chat/history/s-1' && config.method === 'get') {
        expect(config.params).toEqual({ before_id: 50, limit: 20 })
        return respond(config, { messages: [], confirmations: [], has_more: false, next_before_id: null })
      }
      throw new Error(`unexpected ${config.method} ${config.url}`)
    }
    const items = await supportApi.sessions(30)
    expect(items[0].session_id).toBe('s-1')
    const renamed = await supportApi.renameSession('s-1', '改名后')
    expect(renamed.title).toBe('改名后')
    await supportApi.deleteSession('s-1')
    const page = await supportApi.history('s-1', undefined, { beforeId: 50, limit: 20 })
    expect(page.has_more).toBe(false)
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
  it('注册接口不携带旧令牌并按 JSON 提交', async () => {
    useAuthStore.getState().setSession('old-token', user)
    http.defaults.adapter = async (config) => {
      expect(config.url).toBe('/auth/register')
      expect(config.headers.get('Authorization')).toBeUndefined()
      expect(JSON.parse(config.data)).toEqual({ username: 'new_buyer', password: 'password123' })
      return respond(config, { message: '注册成功', username: 'new_buyer', user_id: 9 }, 201)
    }
    expect((await authApi.register('new_buyer', 'password123')).user_id).toBe(9)
  })
  it('运营监控与队列接口携带认证并正确编码 Trace ID', async () => {
    useAuthStore.getState().setSession('admin-jwt', { username: 'ops', role: 'admin' })
    const visited: string[] = []
    http.defaults.adapter = async (config) => {
      expect(config.headers.get('Authorization')).toBe('Bearer admin-jwt')
      visited.push(config.url ?? '')
      if (config.url === '/ops/queue-metrics') return respond(config, { provider_jobs: [], order_cancellations: [] })
      return respond(config, { process_totals: {}, recent_stages: {}, events: [] })
    }
    await opsApi.observability()
    await opsApi.trace('trace_abc-1')
    await opsApi.queueMetrics()
    expect(visited).toEqual(['/ops/observability', '/ops/observability/traces/trace_abc-1', '/ops/queue-metrics'])
  })
  it('买家反馈与运营 Badcase 复盘导出接口契约一致', async () => {
    useAuthStore.getState().setSession('jwt-token', user)
    const calls: string[] = []
    http.defaults.adapter = async (config) => {
      calls.push(`${config.method?.toUpperCase()} ${config.url}`)
      if (config.url === '/chat/messages/42/feedback' && config.method === 'put') {
        expect(JSON.parse(config.data)).toEqual({ rating: 'down', reason_tag: '答非所问', comment: '未回答运费' })
        return respond(config, { message_id: 42, rating: 'down', reason_tag: '答非所问', comment: '未回答运费', updated_at: '2026-12-04T10:00:00Z' })
      }
      if (config.url === '/chat/messages/42/feedback' && config.method === 'delete') {
        return respond(config, '', 204)
      }
      if (config.url === '/ops/feedback' && config.method === 'get') {
        expect(config.params).toEqual({ rating: 'down', review_status: 'open', limit: 50 })
        return respond(config, { items: [] })
      }
      if (config.url === '/ops/feedback/7' && config.method === 'patch') {
        expect(JSON.parse(config.data)).toEqual({ review_status: 'resolved', reviewer_note: '已补充规则' })
        return respond(config, { id: 7, message_id: 42, review_status: 'resolved', reviewer_note: '已补充规则' })
      }
      if (config.url === '/ops/feedback/export' && config.method === 'get') {
        expect(config.params).toEqual({ review_status: 'open' })
        return respond(config, [{ question: '退货运费谁出', observed_intent: 'knowledge', reason_tag: '答非所问' }])
      }
      throw new Error(`unexpected ${config.method} ${config.url}`)
    }
    const receipt = await supportApi.setFeedback(42, { rating: 'down', reason_tag: '答非所问', comment: '未回答运费' })
    expect(receipt.message_id).toBe(42)
    await supportApi.clearFeedback(42)
    expect(await opsApi.feedback({ rating: 'down', review_status: 'open', limit: 50 })).toEqual([])
    const reviewed = await opsApi.reviewFeedback(7, { review_status: 'resolved', reviewer_note: '已补充规则' })
    expect(reviewed.review_status).toBe('resolved')
    const exported = await opsApi.exportFeedback('open')
    expect(exported[0].observed_intent).toBe('knowledge')
    expect(calls).toEqual([
      'PUT /chat/messages/42/feedback',
      'DELETE /chat/messages/42/feedback',
      'GET /ops/feedback',
      'PATCH /ops/feedback/7',
      'GET /ops/feedback/export',
    ])
  })
  it('知识库检索、切块预览、发布与版本回滚契约一致', async () => {
    useAuthStore.getState().setSession('admin-jwt', { username: 'ops', role: 'admin' })
    const calls: string[] = []
    const sampleChunk = {
      id: 'doc-1', category: '退换货', title: '七天无理由', keywords: ['退换货'],
      answer: '支持七天无理由退货', source: 'shop.md', merchant: '', channel: '',
      sku: '', effective_from: '', effective_until: '', policy_version: 'v1',
      document_id: 'd1', source_location: 'L1-L3',
    }
    http.defaults.adapter = async (config) => {
      calls.push(`${config.method?.toUpperCase()} ${config.url}`)
      if (config.url === '/ops/knowledge/articles' && config.method === 'get') {
        expect(config.params).toEqual({ q: '退货', category: '退换货', page: 1, page_size: 20 })
        return respond(config, { version: '0123456789abcdef', mode: 'lexical', total: 1, items: [sampleChunk], categories: ['退换货'] })
      }
      if (config.url === '/ops/knowledge/preview-chunks' && config.method === 'post') {
        expect(JSON.parse(config.data)).toMatchObject({ filename: 'shop.md', category: '退换货' })
        return respond(config, { chunks: [sampleChunk], count: 1, warnings: [] })
      }
      if (config.url === '/ops/knowledge/publish' && config.method === 'post') {
        expect(JSON.parse(config.data)).toEqual({ articles: [sampleChunk], mode: 'merge' })
        return respond(config, { version: 'fedcba9876543210', articles: 635, duplicates_removed: 0, mode: 'lexical', reloaded: true })
      }
      if (config.url === '/ops/knowledge/versions' && config.method === 'get') {
        return respond(config, {
          current_version: 'fedcba9876543210',
          items: [{ version: 'fedcba9876543210', articles: 635, mode: 'lexical', collection: null, active: true }],
        })
      }
      if (config.url === '/ops/knowledge/versions/0123456789abcdef/activate' && config.method === 'post') {
        return respond(config, { version: '0123456789abcdef', articles: 634, duplicates_removed: 0, mode: 'lexical', reloaded: true })
      }
      throw new Error(`unexpected ${config.method} ${config.url}`)
    }
    const list = await opsApi.knowledgeArticles({ q: '退货', category: '退换货', page: 1, page_size: 20 })
    expect(list.total).toBe(1)
    const preview = await opsApi.previewKnowledgeChunks({ filename: 'shop.md', content: '# 退货\n内容', category: '退换货' })
    expect(preview.count).toBe(1)
    const published = await opsApi.publishKnowledge(preview.chunks, 'merge')
    expect(published.reloaded).toBe(true)
    const versions = await opsApi.knowledgeVersions()
    expect(versions.current_version).toBe('fedcba9876543210')
    const activated = await opsApi.activateKnowledgeVersion('0123456789abcdef')
    expect(activated.version).toBe('0123456789abcdef')
    expect(calls).toEqual([
      'GET /ops/knowledge/articles',
      'POST /ops/knowledge/preview-chunks',
      'POST /ops/knowledge/publish',
      'GET /ops/knowledge/versions',
      'POST /ops/knowledge/versions/0123456789abcdef/activate',
    ])
  })
  it('售后凭证上传、鉴权读取、确认携带、补交与视觉初审契约一致', async () => {
    const validFile = new File([new Uint8Array([0xff, 0xd8, 0xff])], 'damage.jpg', { type: 'image/jpeg' })
    const badExt = new File([new Uint8Array([1, 2, 3])], 'note.pdf', { type: 'application/pdf' })
    expect(validateAttachmentFile(validFile)).toBeNull()
    expect(validateAttachmentFile(badExt)).toContain('JPG')

    useAuthStore.getState().setSession('jwt-token', user)
    const attId = 'a'.repeat(32)
    const calls: string[] = []
    http.defaults.adapter = async (config) => {
      expect(config.headers.get('Authorization')).toBe('Bearer jwt-token')
      calls.push(`${config.method?.toUpperCase()} ${config.url}`)
      if (config.url === '/support/attachments' && config.method === 'post') {
        expect(config.data).toBeInstanceOf(FormData)
        expect(Array.from((config.data as FormData).keys())).toEqual(['file'])
        return respond(config, { id: attId, mime_type: 'image/jpeg', size_bytes: 3, created_at: '2026-12-04T12:00:00Z' }, 201)
      }
      if (config.url === `/support/attachments/${attId}` && config.method === 'get') {
        expect(config.responseType).toBe('blob')
        return respond(config, new Blob(['img'], { type: 'image/jpeg' }))
      }
      if (config.url === `/chat/confirmations/${attId}` && config.method === 'post') {
        expect(JSON.parse(config.data)).toEqual({ confirmed: true, attachment_ids: [attId] })
        return respond(config, { id: attId, kind: 'after_sales', summary: '退货', status: 'completed', result: { id: 'AS-1001' } })
      }
      if (config.url === '/support/cases/AS-1001/attachments' && config.method === 'post') {
        expect(JSON.parse(config.data)).toEqual({ attachment_ids: [attId] })
        return respond(config, { id: 'AS-1001', attachment_ids: [attId] })
      }
      if (config.url === '/ops/cases/AS-1001/vision-review' && config.method === 'post') {
        return respond(config, { summary: '可见外包装挤压痕迹，建议人工核验。', confidence: 'medium', advisory_only: true })
      }
      throw new Error(`unexpected ${config.method} ${config.url}`)
    }

    const uploaded = await supportApi.uploadAttachment(validFile)
    expect(uploaded.id).toBe(attId)
    const blob = await supportApi.fetchAttachmentBlob(attId)
    expect(blob).toBeInstanceOf(Blob)
    const confirmed = await supportApi.confirm(attId, true, [attId])
    expect(confirmed.status).toBe('completed')
    const attached = await supportApi.attachCase('AS-1001', [attId])
    expect(attached.attachment_ids).toEqual([attId])
    const advice = await opsApi.visionReview('AS-1001')
    expect(advice.advisory_only).toBe(true)
    expect(calls).toEqual([
      'POST /support/attachments',
      `GET /support/attachments/${attId}`,
      `POST /chat/confirmations/${attId}`,
      'POST /support/cases/AS-1001/attachments',
      'POST /ops/cases/AS-1001/vision-review',
    ])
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
