import { Button, Result } from 'antd'
import { lazy } from 'react'
import { createBrowserRouter, Link, Navigate, RouterProvider } from 'react-router-dom'
import { AppLayout } from '../layouts/AppLayout'
import { LoginPage } from '../pages/Login'
import { ProtectedRoute } from './ProtectedRoute'

const ChatPage = lazy(() => import('../pages/SupportChat').then(({ SupportChat }) => ({ default: SupportChat })))
const Orders = lazy(() => import('../pages/Records').then(({ MyOrders }) => ({ default: MyOrders })))
const AfterSales = lazy(() => import('../pages/Records').then(({ MyAfterSales }) => ({ default: MyAfterSales })))
const Operations = lazy(() => import('../pages/Operations').then(({ OperationsPage }) => ({ default: OperationsPage })))

const router = createBrowserRouter([
  { path: '/login', element: <LoginPage /> },
  { element: <ProtectedRoute />, children: [
    { element: <AppLayout />, children: [
      { index: true, element: <Navigate to="/chat" replace /> },
      { path: '/chat', element: <ChatPage /> },
      { path: '/orders', element: <Orders /> },
      { path: '/aftersales', element: <AfterSales /> },
      { path: '/ops', element: <Operations /> },
    ] },
  ] },
  { path: '*', element: <Result status="404" title="页面不存在" extra={<Link to="/chat"><Button type="primary">返回工作台</Button></Link>} /> },
])

export function WorkspaceRoutes() {
  return <RouterProvider router={router} />
}
