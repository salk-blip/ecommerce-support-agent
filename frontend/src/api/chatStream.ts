import { useAuthStore } from '../store/auth'
import type { SupportAnswer } from './commerce'
import { ApiError } from './errors'

export async function askStream(question: string, session_id: string, signal: AbortSignal | undefined,
  onDelta: (text: string) => void): Promise<SupportAnswer> {
  const token = useAuthStore.getState().token
  const response = await fetch('/api/chat/stream', {
    method: 'POST', signal,
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream',
      ...(token ? { Authorization: `Bearer ${token}` } : {}) },
    body: JSON.stringify({ question, session_id }),
  })
  const requestId = response.headers.get('x-request-id') ?? undefined
  if (response.status === 401 && token && useAuthStore.getState().token === token) {
    useAuthStore.getState().clearSession()
  }
  if (!response.ok || !response.body || !response.headers.get('content-type')?.startsWith('text/event-stream')) {
    throw new ApiError('无法启动流式问答。', { status: response.status, requestId })
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) throw new ApiError('连接已中断，请刷新会话确认回答是否已保存。', { requestId })
      buffer += decoder.decode(value, { stream: true })
      let boundary = buffer.indexOf('\n\n')
      while (boundary >= 0) {
        const lines = buffer.slice(0, boundary).split('\n')
        buffer = buffer.slice(boundary + 2)
        const event = lines.find((line) => line.startsWith('event: '))?.slice(7)
        const data = lines.find((line) => line.startsWith('data: '))?.slice(6)
        if (data && event) {
          const payload = JSON.parse(data)
          if (event === 'done') return payload as SupportAnswer
          if (event === 'delta' && typeof payload.text === 'string') onDelta(payload.text)
          if (event === 'error') throw new ApiError(payload.message, {
            code: payload.code, status: payload.status, requestId: payload.request_id ?? requestId,
          })
        }
        boundary = buffer.indexOf('\n\n')
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}
