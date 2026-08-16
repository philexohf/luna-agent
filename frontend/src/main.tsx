import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'
import { useChatStore } from './store/chat'
import { useAuthStore } from './store/auth'
import { useUIStore } from './store/ui'

// dev 测试钩子：Playwright 冒烟测试经此注入消息/状态
if (import.meta.env.DEV) {
  ;(window as unknown as Record<string, unknown>).__stores = {
    chat: useChatStore,
    auth: useAuthStore,
    ui: useUIStore,
  }
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
)
