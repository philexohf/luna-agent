import { create } from 'zustand'
import { loadTheme, applyTheme, loadBg, saveBg, type ThemeName, type BgOverride } from '../lib/theme'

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

export const useUIStore = create<UIState>((set) => ({
  style: 'luna',
  phase: 'plan',
  busy: false,
  theme: loadTheme(),
  bg: loadBg(),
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
