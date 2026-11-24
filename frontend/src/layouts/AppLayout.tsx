import { AppstoreOutlined, CustomerServiceOutlined, CommentOutlined, LogoutOutlined, MenuFoldOutlined, MenuUnfoldOutlined, ShoppingOutlined, UserOutlined } from '@ant-design/icons'
import { Avatar, Button, Layout, Menu, Space, Spin, Tag, Typography } from 'antd'
import { Suspense, useState } from 'react'
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { BackendStatus } from '../components/BackendStatus'
import { useAuthStore } from '../store/auth'

const nav = [
  { key: '/chat', icon: <CommentOutlined />, label: '客服对话' },
  { key: '/orders', icon: <ShoppingOutlined />, label: '我的订单' },
  { key: '/aftersales', icon: <CustomerServiceOutlined />, label: '售后与人工' },
]
const operation = { key: '/ops', icon: <AppstoreOutlined />, label: '运营后台' }
export function AppLayout() {
  const [collapsed, setCollapsed] = useState(false)
  const user = useAuthStore((s) => s.user)
  const location = useLocation()
  const navigate = useNavigate()
  const items = user?.role === 'admin' ? [...nav, operation] : nav
  const title = items.find((item) => item.key === location.pathname)?.label ?? '客服对话'
  return <Layout className="workspace"><Layout.Sider width={236} collapsed={collapsed} collapsedWidth={72} breakpoint="lg" onBreakpoint={setCollapsed} className="sidebar">
    <Link to="/chat" className={`brand sidebar-brand ${collapsed ? 'compact' : ''}`}><span className="brand-icon"><ShoppingOutlined /></span>{!collapsed && <span>电商客服工作台</span>}</Link>
    <Menu theme="dark" mode="inline" selectedKeys={[location.pathname]} items={items} onClick={({ key }) => navigate(key)} />
    </Layout.Sider><Layout className="main-layout"><Layout.Header className="workspace-header">
      <Space><Button type="text" aria-label={collapsed ? '展开导航' : '收起导航'} icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />} onClick={() => setCollapsed(!collapsed)} /><span className="header-breadcrumb">工作台 <span>/</span> <strong>{title}</strong></span></Space>
      <Space size="middle"><span className="header-health"><BackendStatus /></span><Avatar size="small" icon={<UserOutlined />} /><Typography.Text className="header-user">{user?.username}</Typography.Text><Tag>{user?.role === 'admin' ? '运营' : '买家'}</Tag><Button type="text" icon={<LogoutOutlined />} onClick={() => useAuthStore.getState().clearSession()}>退出</Button></Space>
    </Layout.Header><Layout.Content className="workspace-content"><Suspense fallback={<div className="route-loader" role="status"><Spin description="正在加载页面…" /></div>}><Outlet key={user?.username} /></Suspense></Layout.Content></Layout></Layout>
}
