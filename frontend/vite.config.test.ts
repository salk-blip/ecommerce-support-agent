import { expect, it, vi } from 'vitest'
import config from './vite.config'

it('前端只监听本机，且开发代理使用启动器设置的端口', async () => {
  vi.stubEnv('API_PROXY_TARGET', 'http://127.0.0.1:19281')
  try {
    if (typeof config !== 'function') throw new Error('配置须按模式解析')
    const web = await config({ mode: 'development', command: 'serve' })
    expect(web.server?.host).toBe('127.0.0.1')
    expect(web.server?.port).toBe(18180)
    expect(web.server?.strictPort).toBe(true)
    const proxy = web.server?.proxy?.['/api']
    expect(typeof proxy).toBe('object')
    if (typeof proxy !== 'object') throw new Error('缺少代理')
    expect(proxy.target).toBe('http://127.0.0.1:19281')
    expect(proxy.rewrite?.('/api/health/ready')).toBe('/health/ready')
  } finally { vi.unstubAllEnvs() }
})
