import { App as AntApp, ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { AuthBootstrap } from './components/AuthBootstrap'
import { ErrorNotifier } from './components/ErrorNotifier'
import { WorkspaceRoutes } from './router'

export default function App() {
  return <ConfigProvider locale={zhCN} theme={{ token: {
    colorPrimary: '#167b73', borderRadius: 10, borderRadiusLG: 16, controlHeight: 36,
    colorText: '#223548', colorTextSecondary: '#526877', colorBorderSecondary: '#e6edf1',
    colorBgLayout: '#f4f7fa', fontFamily: '"Segoe UI", "Microsoft YaHei", sans-serif',
  }, components: {
    Card: { bodyPadding: 20, headerHeight: 52 },
    Table: { headerBg: '#f3f6f8', rowHoverBg: '#f1f8f6' },
  } }}>
    <AntApp><AuthBootstrap /><ErrorNotifier /><WorkspaceRoutes /></AntApp>
  </ConfigProvider>
}
