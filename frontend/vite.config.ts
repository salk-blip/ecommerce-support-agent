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
  }
})
