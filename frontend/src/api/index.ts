import { http } from './client'
import type { HealthResponse, IdentityResponse, LoginResponse, RegisterResponse } from '../types/api'

export const authApi = {
  async login(username: string, password: string) {
    const form = new URLSearchParams({ username, password })
    return (await http.post<LoginResponse>('/auth/login', form, { skipAuth: true, silent: true })).data
  },
  async register(username: string, password: string) {
    return (await http.post<RegisterResponse>('/auth/register', { username, password }, { skipAuth: true, silent: true })).data
  },
  async me(signal?: AbortSignal) {
    return (await http.get<IdentityResponse>('/auth/me', { signal, silent: true })).data
  },
}
export const healthApi = {
  async ready(signal?: AbortSignal) {
    return (await http.get<HealthResponse>('/health/ready', { signal, skipAuth: true, silent: true, timeout: 5000 })).data
  },
}
