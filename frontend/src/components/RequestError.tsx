import { Alert, Button, Typography } from 'antd'
import type { ApiError } from '../api/errors'

export function ErrorDetail({ error }: { error?: ApiError }) {
  if (!error) return null
  return <>
    <div>{error.message}</div>
    {error.retryAfter && <div>请在 {error.retryAfter} 秒后重试。</div>}
    {error.requestId && <div className="request-id">请求编号 <Typography.Text copyable>{error.requestId}</Typography.Text></div>}
  </>
}

export function RequestError({ error, title, retry }: { error?: ApiError; title: string; retry?: () => void }) {
  if (!error) return null
  return <Alert type="error" showIcon title={title} description={<ErrorDetail error={error} />}
    action={retry && <Button size="small" onClick={retry}>重试</Button>} />
}
