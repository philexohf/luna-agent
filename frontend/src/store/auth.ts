import { create } from 'zustand'
import { getToken, setToken } from '../api/client'

/** 认证状态（v2.16）：token / 用户 / 登录遮罩。 */
interface AuthState {
  token: string
  username: string
  isAdmin: boolean
  showLogin: boolean
  loginErr: string
  setSession: (token: string, username: string) => void
  setShowLogin: (show: boolean) => void
  setLoginErr: (err: string) => void
  logout: () => void
}

export const useAuthStore = create<AuthState>((set) => ({
  token: getToken(),
  username: '',
  isAdmin: false,
  showLogin: false,
  loginErr: '',
  setSession: (token, username) => {
    setToken(token)
    set({ token, username, showLogin: false, loginErr: '' })
  },
  setShowLogin: (showLogin) => set({ showLogin, loginErr: '' }),
  setLoginErr: (loginErr) => set({ loginErr }),
  logout: () => {
    setToken('')
    set({ token: '', username: '', isAdmin: false })
  },
}))
