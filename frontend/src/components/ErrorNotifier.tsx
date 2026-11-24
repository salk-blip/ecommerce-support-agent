import { App, Typography } from 'antd'
import { useEffect } from 'react'
import { subscribeErrors } from '../api/errors'

export function ErrorNotifier() {
  const { notification } = App.useApp()
  useEffect(() => subscribeErrors((error) => {
    notification.error({
      title: error.status === 429 ? '请求过于频繁' : '请求未完成',
      description: <div>{error.message}
        {error.retryAfter && <div>请在 {error.retryAfter} 秒后重试。</div>}
        {error.requestId && <div className="request-id">请求编号：<Typography.Text copyable>{error.requestId}</Typography.Text></div>}
      </div>,
      duration: error.requestId ? 8 : 5,
    })
  }), [notification])
  return null
}
