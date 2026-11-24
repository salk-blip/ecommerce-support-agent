import { useEffect } from 'react'
import axios from 'axios'
import { authApi } from '../api'
import { useAuthStore } from '../store/auth'

export function AuthBootstrap() {
  const token = useAuthStore((s) => s.token)
  const status = useAuthStore((s) => s.status)
  useEffect(() => {
    if (!token || status !== 'checking') return
    const controller = new AbortController()
    authApi.me(controller.signal).then(({ user }) => {
      if (useAuthStore.getState().token === token) useAuthStore.getState().verified(user)
    }).catch((error: unknown) => {
      if (!axios.isCancel(error) && !controller.signal.aborted && useAuthStore.getState().token === token) {
        useAuthStore.getState().unavailable()
      }
    })
    return () => controller.abort()
  }, [token, status])
  return null
}
