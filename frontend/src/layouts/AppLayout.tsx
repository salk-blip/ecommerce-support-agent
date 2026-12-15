import {
  AppstoreOutlined, CommentOutlined, CustomerServiceOutlined, LogoutOutlined,
  MenuFoldOutlined, MenuUnfoldOutlined, ShoppingOutlined, UserOutlined,
} from '@ant-design/icons'
import { Avatar, Badge, Button, Layout, Menu, Space, Spin, Tag, Typography } from 'antd'
import { Suspense, useEffect, useState } from 'react'
import { Link, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { opsApi } from '../api/commerce'
import { BackendStatus } from '../components/BackendStatus'
import { useAuthStore } from '../store/auth'

const buyerNav = [
  { key: '/chat', icon: <CommentOutlined />, label: '客服对话' },
  { key: '/orders', icon: <ShoppingOutlined />, label: '我的订单' },
  { key: '/aftersales', icon: <CustomerServiceOutlined />, label: '售后与人工' },
]

const titles: Record<string, string> = {
  '/chat': '客服对话',
  '/orders': '我的订单',
  '/aftersales': '售后与人工',
  '/ops': '运营后台',
}

export function AppLayout() {
  const [collapsed, setCollapsed] = useState(false)
  const [pendingOps, setPendingOps] = useState(0)
  const user = useAuthStore((s) => s.user)
  const location = useLocation()
  const navigate = useNavigate()
  const isAdmin = user?.role === 'admin'

  useEffect(() => {
    if (!isAdmin) return
    let active = true
    const loadCounts = () => {
      void Promise.allSettled([opsApi.cases(), opsApi.handoffs()]).then(([casesRes, handoffsRes]) => {
        if (!active) return
        const reviewCases = casesRes.status === 'fulfilled'
          ? casesRes.value.filter((item) => item.exception_reason || (!item.automation_stage && item.status === 'submitted')).length
          : 0
        const openHandoffs = handoffsRes.status === 'fulfilled'
          ? handoffsRes.value.filter((item) => item.status !== '已解决').length
          : 0
        setPendingOps(reviewCases + openHandoffs)
      })
    }
    loadCounts()
    window.addEventListener('ops-data-changed', loadCounts)
    return () => {
      active = false
      window.removeEventListener('ops-data-changed', loadCounts)
    }
  }, [isAdmin, location.pathname])

  const items = isAdmin
    ? [
        ...buyerNav,
        {
          key: '/ops',
          icon: <AppstoreOutlined />,
          label: (
            <span className="nav-item-label">
              <span>运营后台</span>
              {pendingOps > 0 && <Badge count={pendingOps} size="small" color="#faad14" />}
            </span>
          ),
        },
      ]
    : buyerNav

  const title = titles[location.pathname] ?? '客服对话'

  return (
    <Layout className="workspace">
      <Layout.Sider width={236} collapsed={collapsed} collapsedWidth={72} breakpoint="lg" onBreakpoint={setCollapsed} className="sidebar">
        <Link to="/chat" className={`brand sidebar-brand ${collapsed ? 'compact' : ''}`}>
          <span className="brand-icon"><ShoppingOutlined /></span>
          {!collapsed && <span>电商客服工作台</span>}
        </Link>
        {!collapsed && <div className="sidebar-section-label">工作区导航</div>}
        <Menu theme="dark" mode="inline" selectedKeys={[location.pathname]} items={items} onClick={({ key }) => navigate(key)} />
      </Layout.Sider>
      <Layout className="main-layout">
        <Layout.Header className="workspace-header">
          <Space>
            <Button
              type="text"
              aria-label={collapsed ? '展开导航' : '收起导航'}
              icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
              onClick={() => setCollapsed(!collapsed)}
            />
            <span className="header-breadcrumb">工作台 <span>/</span> <strong>{title}</strong></span>
          </Space>
          <Space size="middle">
            <span className="header-health"><BackendStatus /></span>
            <span className="header-user-pill">
              <Avatar size={24} icon={<UserOutlined />} style={{ backgroundColor: '#167b73' }} />
              <Typography.Text className="header-user">{user?.username}</Typography.Text>
              <Tag color={isAdmin ? 'teal' : 'default'} style={{ marginInlineEnd: 0 }}>
                {isAdmin ? '运营' : '买家'}
              </Tag>
            </span>
            <Button type="text" icon={<LogoutOutlined />} onClick={() => useAuthStore.getState().clearSession()}>退出</Button>
          </Space>
        </Layout.Header>
        <Layout.Content className="workspace-content">
          <Suspense fallback={<div className="route-loader" role="status"><Spin description="正在加载页面…" /></div>}>
            <Outlet key={user?.username} />
          </Suspense>
        </Layout.Content>
      </Layout>
    </Layout>
  )
}
