import { afterEach, describe, expect, it, vi } from 'vitest'
import { askStream } from './chatStream'

afterEach(() => vi.unstubAllGlobals())

function respond(body: string) {
  const bytes = new TextEncoder().encode(body)
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const byte of bytes) controller.enqueue(Uint8Array.of(byte))
      controller.close()
    },
  })
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(stream, {
    headers: { 'Content-Type': 'text/event-stream', 'X-Request-ID': 'test-request' },
  })))
}

describe('chat stream', () => {
  it('decodes split UTF-8 deltas, skips heartbeats and returns authoritative completion', async () => {
    respond(': keep-alive\n\nevent: delta\ndata: {"text":"网络"}\n\n' +
      'event: done\ndata: {"answer":"网络检查","knowledge_found":true}\n\n')
    const delta = vi.fn()
    const result = await askStream('问题', 's', undefined, delta)
    expect(delta).toHaveBeenCalledExactlyOnceWith('网络')
    expect(result.answer).toBe('网络检查')
  })

  it('rejects a disconnected reply with no completion event', async () => {
    respond('event: delta\ndata: {"text":"半截"}\n\n')
    await expect(askStream('问题', 's', undefined, vi.fn())).rejects.toMatchObject({
      requestId: 'test-request',
    })
  })
})
