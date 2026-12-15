import {
  CheckCircleOutlined, LockOutlined, SafetyCertificateOutlined,
  ShoppingOutlined, UserAddOutlined, UserOutlined,
} from '@ant-design/icons'
import { Alert, App, Button, Form, Input, Segmented, Typography } from 'antd'
import { useRef, useState } from 'react'
import { Navigate, useLocation, useNavigate } from 'react-router-dom'
import { authApi } from '../api'
import { normalizeError, type ApiError } from '../api/errors'
import { BackendStatus } from '../components/BackendStatus'
import { RequestError } from '../components/RequestError'
import { useAuthStore } from '../store/auth'

type AuthMode = 'login' | 'register'

const USERNAME_PATTERN = /^[A-Za-z0-9_.-]{2,50}$/

export function LoginPage() {
  const [mode, setMode] = useState<AuthMode>('login')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<ApiError>()
  const inFlight = useRef(false)
  const status = useAuthStore((s) => s.status)
  const location = useLocation()
  const navigate = useNavigate()
  const [loginForm] = Form.useForm<{ username: string; password: string }>()
  const [registerForm] = Form.useForm<{ username: string; password: string; confirmPassword: string }>()
  const { message } = App.useApp()

  const from = (location.state as { from?: string } | null)?.from
  const destination = from && ['/chat', '/orders', '/aftersales', '/ops'].includes(from) ? from : '/chat'
  if (status === 'authenticated') return <Navigate to={destination} replace />

  const switchMode = (next: AuthMode) => {
    if (loading) return
    setMode(next)
    setError(undefined)
  }

  const handleLogin = async (values: { username: string; password: string }) => {
    if (inFlight.current) return
    inFlight.current = true
    setError(undefined)
    setLoading(true)
    try {
      const data = await authApi.login(values.username.trim(), values.password)
      useAuthStore.getState().setSession(data.access_token, data.user)
      navigate(destination, { replace: true })
    } catch (failure) {
      setError(normalizeError(failure))
    } finally {
      inFlight.current = false
      setLoading(false)
    }
  }

  const handleRegister = async (values: { username: string; password: string }) => {
    if (inFlight.current) return
    inFlight.current = true
    setError(undefined)
    setLoading(true)
    const username = values.username.trim()
    try {
      await authApi.register(username, values.password)
      try {
        const data = await authApi.login(username, values.password)
        useAuthStore.getState().setSession(data.access_token, data.user)
        void message.success('注册成功，已自动登录工作台')
        navigate('/chat', { replace: true })
      } catch {
        registerForm.resetFields()
        loginForm.setFieldsValue({ username, password: '' })
        setMode('login')
        void message.success('注册成功，请使用新账号登录')
      }
    } catch (failure) {
      setError(normalizeError(failure))
    } finally {
      inFlight.current = false
      setLoading(false)
    }
  }

  return (
    <main className="login-page">
      <section className="login-story">
        <div className="brand">
          <span className="brand-icon"><ShoppingOutlined /></span>
          <span>电商客服工作台</span>
        </div>
        <div className="login-story-content">
          <div className="login-badge">AI Support &amp; Commerce Ops</div>
          <h1>智能客服对话<br />与电商售后协同</h1>
          <p>融合政策知识检索、订单与物流实时查询、安全确认卡与人工兜底，兼顾买家体验与业务资金安全。</p>
          <ul className="login-highlights">
            <li><CheckCircleOutlined /> 政策问答附带来源与版本追溯，口径清晰</li>
            <li><CheckCircleOutlined /> 改址、改规格、取消与售后均经二次确认与幂等校验</li>
            <li><CheckCircleOutlined /> 运营后台一站式覆盖商品、库存、售后复核与系统监控</li>
          </ul>
        </div>
        <div className="login-story-foot">独立双库架构 · 受控执行边界</div>
      </section>

      <section className="login-form-area">
        <div className="login-connection"><BackendStatus /></div>
        <div className="login-form-card">
          <Typography.Title level={2}>{mode === 'login' ? '欢迎回来' : '创建买家账号'}</Typography.Title>
          <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
            {mode === 'login' ? '使用买家或运营账号登录工作台。' : '注册后即可自助查询订单、咨询政策与办理售后。'}
          </Typography.Paragraph>

          <div className="login-mode-tabs">
            <Segmented<AuthMode>
              block
              size="large"
              value={mode}
              onChange={switchMode}
              options={[
                { label: '账号登录', value: 'login', icon: <UserOutlined /> },
                { label: '买家注册', value: 'register', icon: <UserAddOutlined /> },
              ]}
            />
          </div>

          {status === 'unavailable' && (
            <Alert type="warning" title="暂时无法验证已有会话，可重试登录。" className="login-alert" style={{ marginBottom: 16 }} />
          )}

          {mode === 'login' ? (
            <Form form={loginForm} layout="vertical" onFinish={handleLogin} requiredMark={false} size="large" autoComplete="on" disabled={loading}>
              <Form.Item
                name="username"
                label="用户名"
                rules={[{ required: true, whitespace: true, message: '请输入用户名' }]}
              >
                <Input prefix={<UserOutlined />} placeholder="请输入用户名" autoComplete="username" maxLength={50} />
              </Form.Item>
              <Form.Item
                name="password"
                label="密码"
                rules={[{ required: true, message: '请输入密码' }]}
              >
                <Input.Password prefix={<LockOutlined />} placeholder="请输入密码" autoComplete="current-password" maxLength={128} />
              </Form.Item>
              <Button type="primary" htmlType="submit" block loading={loading}>登录工作台</Button>
            </Form>
          ) : (
            <Form form={registerForm} layout="vertical" onFinish={handleRegister} requiredMark={false} size="large" autoComplete="off" disabled={loading}>
              <Form.Item
                name="username"
                label="用户名"
                rules={[
                  { required: true, whitespace: true, message: '请输入用户名' },
                  { pattern: USERNAME_PATTERN, message: '仅支持 2-50 位字母、数字及 _ . -' },
                ]}
              >
                <Input prefix={<UserOutlined />} placeholder="2-50 位字母、数字或 _ . -" maxLength={50} />
              </Form.Item>
              <Form.Item
                name="password"
                label="设置密码"
                rules={[
                  { required: true, message: '请设置密码' },
                  { min: 8, max: 128, message: '密码长度需为 8-128 个字符' },
                ]}
              >
                <Input.Password prefix={<LockOutlined />} placeholder="至少 8 个字符" autoComplete="new-password" maxLength={128} />
              </Form.Item>
              <Form.Item
                name="confirmPassword"
                label="确认密码"
                dependencies={['password']}
                rules={[
                  { required: true, message: '请再次输入密码' },
                  ({ getFieldValue }) => ({
                    validator(_, value) {
                      if (!value || getFieldValue('password') === value) return Promise.resolve()
                      return Promise.reject(new Error('两次输入的密码不一致'))
                    },
                  }),
                ]}
              >
                <Input.Password prefix={<LockOutlined />} placeholder="请再次输入密码" autoComplete="new-password" maxLength={128} />
              </Form.Item>
              <Button type="primary" htmlType="submit" block loading={loading}>注册并登录</Button>
            </Form>
          )}

          {error && (
            <div className="login-alert">
              <RequestError title={mode === 'login' ? '登录失败' : '注册失败'} error={error} />
            </div>
          )}

          <div className="login-tip">
            <SafetyCertificateOutlined /> 登录凭证仅保存在当前浏览器会话中
          </div>
        </div>
      </section>
    </main>
  )
}
