import { LockOutlined, SafetyCertificateOutlined, ShoppingOutlined, UserOutlined } from '@ant-design/icons'
import { Alert, Button, Form, Input, Typography } from 'antd'
import { useRef, useState } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { authApi } from '../api'
import { normalizeError, type ApiError } from '../api/errors'
import { RequestError } from '../components/RequestError'
import { BackendStatus } from '../components/BackendStatus'
import { useAuthStore } from '../store/auth'

export function LoginPage() {
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<ApiError>()
  const inFlight = useRef(false)
  const status = useAuthStore((s) => s.status)
  const location = useLocation()
  const navigate = useNavigate()
  const from = (location.state as { from?: string } | null)?.from
  const destination = from && ['/chat', '/orders', '/aftersales', '/ops'].includes(from) ? from : '/chat'
  if (status === 'authenticated') return <Navigate to={destination} replace />
  const login = async (values: { username: string; password: string }) => {
    if (inFlight.current) return
    inFlight.current = true
    setError(undefined)
    setLoading(true)
    try {
      const data = await authApi.login(values.username, values.password)
      useAuthStore.getState().setSession(data.access_token, data.user)
      navigate(destination, { replace: true })
    } catch (failure) { setError(normalizeError(failure)) }
    finally { inFlight.current = false; setLoading(false) }
  }
  return <main className="login-page">
    <section className="login-story">
      <div className="brand"><span className="brand-icon"><ShoppingOutlined /></span><span>电商客服工作台</span></div>
      <div className="login-story-content"><h1>电商客服<br />与运营后台</h1><p>查看订单、物流和售后进度，或登录运营账号处理申请。</p></div>
    </section>
    <section className="login-form-area">
      <div className="login-connection"><BackendStatus /></div>
      <div className="login-form-card"><Typography.Title level={2}>登录工作台</Typography.Title><Typography.Paragraph type="secondary">使用买家或运营账号登录。</Typography.Paragraph>
        {status === 'unavailable' && <Alert type="warning" title="暂时无法验证已有会话，可重试登录。" className="login-alert" />}
        <Form layout="vertical" onFinish={login} requiredMark={false} size="large" autoComplete="on" disabled={loading}>
          <Form.Item name="username" label="用户名" rules={[{ required: true, whitespace: true, message: '请输入用户名' }]}><Input prefix={<UserOutlined />} placeholder="请输入用户名" autoComplete="username" maxLength={50} /></Form.Item>
          <Form.Item name="password" label="密码" rules={[{ required: true, message: '请输入密码' }]}><Input.Password prefix={<LockOutlined />} placeholder="请输入密码" autoComplete="current-password" maxLength={128} /></Form.Item>
          <Button type="primary" htmlType="submit" block loading={loading}>登录工作台</Button>
        </Form>
        {error && <div className="login-alert"><RequestError title="登录失败" error={error} /></div>}
        <div className="login-tip"><SafetyCertificateOutlined /> 登录凭证仅保留在当前浏览器会话中</div><Typography.Paragraph type="secondary" className="account-note">尚无账户？请联系项目管理员，或通过后端注册接口创建账户。</Typography.Paragraph>
      </div>
    </section>
  </main>
}
