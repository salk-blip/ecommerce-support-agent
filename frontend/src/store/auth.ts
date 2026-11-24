import { create } from 'zustand'
import type { User } from '../types/api'

const STORAGE_KEY = 'ecommerce-support.jwt'
function readToken(): string | null {
  try { return sessionStorage.getItem(STORAGE_KEY) } catch { return null }
}
function saveToken(token: string | null) {
  try {
    if (token) sessionStorage.setItem(STORAGE_KEY, token)
    else sessionStorage.removeItem(STORAGE_KEY)
  } catch { /* 存储不可用时仍可在当前页面保持内存会话。 */ }
}
const initialToken = readToken()
interface AuthState {
  token: string | null
  user: User | null
  status: 'anonymous' | 'checking' | 'authenticated' | 'unavailable'
  setSession: (token: string, user: User) => void
  verified: (user: User) => void
  unavailable: () => void
  retry: () => void
  clearSession: () => void
}
export const useAuthStore = create<AuthState>((set) => ({
  token: initialToken, user: null, status: initialToken ? 'checking' : 'anonymous',
  setSession: (token, user) => { saveToken(token); set({ token, user, status: 'authenticated' }) },
  verified: (user) => set({ user, status: 'authenticated' }),
  unavailable: () => set({ status: 'unavailable' }),
  retry: () => set({ status: 'checking' }),
  clearSession: () => { saveToken(null); set({ token: null, user: null, status: 'anonymous' }) },
}))
