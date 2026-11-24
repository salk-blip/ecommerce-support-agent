import axios from 'axios'
import { useAuthStore } from '../store/auth'
import { emitError, normalizeError } from './errors'

declare module 'axios' {
  interface AxiosRequestConfig { skipAuth?: boolean; silent?: boolean }
}
export const http = axios.create({ baseURL: '/api', timeout: 120_000 })
http.interceptors.request.use((config) => {
  const token = useAuthStore.getState().token
  if (token && !config.skipAuth) config.headers.set('Authorization', `Bearer ${token}`)
  return config
})
http.interceptors.response.use((response) => response, (error: unknown) => {
  if (axios.isCancel(error)) return Promise.reject(error)
  const normalized = normalizeError(error)
  if (axios.isAxiosError(error)) {
    const sentToken = error.config?.headers.get('Authorization')
    const currentToken = useAuthStore.getState().token
    // 迟到的旧请求不能清除新登录会话，403 也不代表令牌失效。
    if (normalized.status === 401 && currentToken && sentToken === `Bearer ${currentToken}`) {
      useAuthStore.getState().clearSession()
    }
    if (!error.config?.silent) emitError(normalized)
  } else emitError(normalized)
  return Promise.reject(normalized)
})
