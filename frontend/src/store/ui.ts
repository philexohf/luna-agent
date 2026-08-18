import { create } from 'zustand'
import { loadTheme, applyTheme, loadBg, applyBg, saveBg, type ThemeName, type BgOverride } from '../lib/theme'

/** 全局 UI 状态（v2.16）：当前导师 / 阶段 / busy / 主题 / 背景定制。 */
interface UIState {
  style: string
  phase: 'plan' | 'execute'
  busy: boolean
  theme: ThemeName
  bg: BgOverride
  setStyle: (s: string) => void
  setPhase: (p: 'plan' | 'execute') => void
  setBusy: (b: boolean) => void
  setTheme: (t: ThemeName) => void
  setBg: (bg: BgOverride) => void
}

// 首帧竞态修复（2026-08-18）：主题/背景定制必须在 React 首次渲染**之前**写入 DOM——
// antdTokens() 在渲染期读 getComputedStyle，若 data-theme 未就位则 CSS 变量为空、
// 落入暗色 fallback → 亮色主题下输入框变黑（此前只在 setTheme 切换时 applyTheme，
// 刷新后首帧裸奔，须切两次主题才恢复）。
const initialTheme = loadTheme()
applyTheme(initialTheme)
const initialBg = loadBg()
applyBg(initialBg)

export const useUIStore = create<UIState>((set) => ({
  style: 'luna',
  phase: 'plan',
  busy: false,
  theme: initialTheme,
  bg: initialBg,
  setStyle: (style) => set({ style }),
  setPhase: (phase) => set({ phase }),
  setBusy: (busy) => set({ busy }),
  setTheme: (theme) => {
    applyTheme(theme)
    set({ theme })
  },
  setBg: (bg) => {
    saveBg(bg)
    set({ bg })
  },
}))
