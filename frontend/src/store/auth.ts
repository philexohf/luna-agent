import { create } from 'zustand'
import { getToken, setToken } from '../api/client'

/** 认证状态（v2.16）：token / 用户 / 登录遮罩。v2.26：avatarUrl（用户头像，可设置）。 */
interface AuthState {
  token: string
  username: string
  isAdmin: boolean
  showLogin: boolean
  loginErr: string
  avatarUrl: string | null
  setSession: (token: string, username: string) => void
  setShowLogin: (show: boolean) => void
  setLoginErr: (err: string) => void
  setAvatarUrl: (url: string | null) => void
  logout: () => void
}

export const useAuthStore = create<AuthState>((set) => ({
  token: getToken(),
  username: '',
  isAdmin: false,
  showLogin: false,
  loginErr: '',
  avatarUrl: null,
  setSession: (token, username) => {
    setToken(token)
    set({ token, username, showLogin: false, loginErr: '', avatarUrl: null })
  },
  setShowLogin: (showLogin) => set({ showLogin, loginErr: '' }),
  setLoginErr: (loginErr) => set({ loginErr }),
  setAvatarUrl: (avatarUrl) => set({ avatarUrl }),
  logout: () => {
    setToken('')
    set({ token: '', username: '', isAdmin: false, avatarUrl: null })
  },
}))
