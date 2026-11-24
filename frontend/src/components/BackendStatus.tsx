import { Button, Space, Tag, Tooltip } from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { useEffect, useState } from 'react'
import { healthApi } from '../api'
import { normalizeError } from '../api/errors'

export function BackendStatus() {
  const [state, setState] = useState<'checking' | 'ready' | 'offline'>('checking')
  const [detail, setDetail] = useState('正在检查后端就绪状态')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    healthApi.ready(controller.signal).then(() => {
      if (!controller.signal.aborted) { setState('ready'); setDetail('后端已就绪，数据库连接和必要表检查通过') }
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) {
        const normalized = normalizeError(error)
        setState('offline')
        setDetail(normalized.message + (normalized.requestId ? ` 请求编号：${normalized.requestId}` : ''))
      }
    })
    return () => controller.abort()
  }, [attempt])
  return <Space size={2}>
    <Tooltip title={detail}><Tag color={state === 'ready' ? 'success' : state === 'offline' ? 'warning' : 'default'}>
      {state === 'ready' ? '后端已连接' : state === 'offline' ? '后端未就绪' : '检查连接中'}
    </Tag></Tooltip>
    <Button type="text" size="small" aria-label="重新检查后端连接" icon={<ReloadOutlined />} onClick={() => { setState('checking'); setAttempt((v) => v + 1) }} />
  </Space>
}
