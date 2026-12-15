import { App as AntApp, ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { AuthBootstrap } from './components/AuthBootstrap'
import { ErrorNotifier } from './components/ErrorNotifier'
import { WorkspaceRoutes } from './router'

export default function App() {
  return <ConfigProvider locale={zhCN} theme={{
    token: {
      colorPrimary: '#167b73',
      colorInfo: '#167b73',
      borderRadius: 10,
      borderRadiusLG: 14,
      controlHeight: 36,
      colorText: '#1c2d3d',
      colorTextSecondary: '#54697a',
      colorBorderSecondary: '#e5ecf1',
      colorBgLayout: '#f4f7f9',
      boxShadowSecondary: '0 8px 24px rgba(18, 35, 52, 0.08)',
      fontFamily: '"Inter", "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif',
    },
    components: {
      Card: { bodyPadding: 20, headerHeight: 52 },
      Table: { headerBg: '#f6f9fb', rowHoverBg: '#f1f8f6', borderColor: '#ebf0f4' },
      Tabs: { horizontalMargin: '0 0 18px 0' },
      Tag: { borderRadiusSM: 6 },
    },
  }}>
    <AntApp><AuthBootstrap /><ErrorNotifier /><WorkspaceRoutes /></AntApp>
  </ConfigProvider>
}
