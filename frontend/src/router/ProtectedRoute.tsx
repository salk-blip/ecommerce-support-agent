import { Button, Result, Spin } from 'antd'
import { Navigate, Outlet, useLocation } from 'react-router-dom'
import { useAuthStore } from '../store/auth'

export function ProtectedRoute() {
  const status = useAuthStore((s) => s.status)
  const location = useLocation()
  if (status === 'checking') return <div className="page-loader"><Spin description="正在验证登录状态…" /></div>
  if (status === 'unavailable') return <Result status="warning" title="暂时无法验证登录状态" subTitle="请确认后端已启动，再重试连接。" extra={[
    <Button key="retry" type="primary" onClick={() => useAuthStore.getState().retry()}>重试</Button>,
    <Button key="login" onClick={() => useAuthStore.getState().clearSession()}>重新登录</Button>,
  ]} />
  if (status !== 'authenticated') return <Navigate to="/login" replace state={{ from: location.pathname }} />
  return <Outlet />
}
