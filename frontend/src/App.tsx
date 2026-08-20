import { useEffect } from 'react'
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom'
import { ConfigProvider, theme as antdTheme } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useUIStore } from './store/ui'
import { antdTokens, applyBg } from './lib/theme'
import { LearnPage } from './pages/LearnPage'
import { AdminPage } from './pages/AdminPage'
import { ToolboxPage } from './pages/ToolboxPage'
import { LoginOverlay } from './components/LoginOverlay'

const queryClient = new QueryClient({ defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } } })

function ThemedApp() {
  const theme = useUIStore((s) => s.theme)

  useEffect(() => {
    document.documentElement.dataset.theme = theme
  }, [theme])

  // 背景定制恢复（首次挂载时注入 CSS 变量覆盖层，之后由 setBg 实时维护）
  useEffect(() => {
    applyBg(useUIStore.getState().bg)
  }, [])

  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        ...antdTokens(),
        algorithm: ['dawn', 'plain'].includes(theme)
          ? antdTheme.defaultAlgorithm
          : antdTheme.darkAlgorithm,
      }}
    >
      <Routes>
        <Route path="/" element={<Navigate to="/learn" replace />} />
        <Route path="/learn" element={<LearnPage />} />
        <Route path="/toolbox" element={<ToolboxPage />} />
        <Route path="/admin" element={<AdminPage />} />
      </Routes>
      <LoginOverlay />
    </ConfigProvider>
  )
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <ThemedApp />
      </BrowserRouter>
    </QueryClientProvider>
  )
}
