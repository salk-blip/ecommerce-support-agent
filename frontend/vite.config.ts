import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv } from 'vite'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const target = process.env.API_PROXY_TARGET || env.API_PROXY_TARGET || 'http://127.0.0.1:18181'
  return {
    plugins: [react()],
    server: {
      host: '127.0.0.1', port: 18180, strictPort: true,
      proxy: { '/api': { target, changeOrigin: true, rewrite: (path) => path.replace(/^\/api/, '') } },
    },
    preview: { host: '127.0.0.1', port: 4173, strictPort: true },
    build: {
      rolldownOptions: {
        output: {
          codeSplitting: {
            groups: [
              { name: 'react-vendor', test: /node_modules[\\/](react|react-dom|react-router|react-router-dom|zustand|axios)[\\/]/, priority: 30 },
              { name: 'markdown-vendor', test: /node_modules[\\/](react-markdown|remark-|rehype-|unified|mdast-|micromark|hast-|unist-)/, priority: 25 },
              { name: 'rc-vendor', test: /node_modules[\\/](@rc-component[\\/]|rc-)/, priority: 22 },
              { name: 'antd-icons', test: /node_modules[\\/]@ant-design[\\/]icons/, priority: 20 },
              { name: 'antd-data', test: /node_modules[\\/]antd[\\/]es[\\/](table|form|select|input|input-number|pagination|descriptions|timeline)[\\/]/, priority: 18 },
              { name: 'antd-core', test: /node_modules[\\/](antd|@ant-design)[\\/]/, priority: 10 },
            ],
          },
        },
      },
    },
  }
})
