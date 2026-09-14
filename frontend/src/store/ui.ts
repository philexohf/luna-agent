import { create } from 'zustand'
import { loadTheme, applyTheme, loadBg, applyBg, saveBg, type ThemeName, type BgOverride } from '../lib/theme'

/** 全局 UI 状态（v2.16）：当前导师 / 阶段 / 会话模式 / busy / 主题 / 背景定制。 */
interface UIState {
  style: string
  phase: 'plan' | 'execute'
  /** 会话模式（2026-09-14）：teaching=写学习库；casual=纯聊天，不写学习库且隐藏教学工具。 */
  mode: 'teaching' | 'casual'
  busy: boolean
  theme: ThemeName
  bg: BgOverride
  setStyle: (s: string) => void
  setPhase: (p: 'plan' | 'execute') => void
  setMode: (m: 'teaching' | 'casual') => void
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

/** 应用主题并还原外观：清除自定义背景颜色覆盖（--bg 回落到新主题默认）；
 *  背景图案/透明度属内容定制，不随主题重置。 */
function themeWithResetColor(target: ThemeName, state: UIState): Partial<UIState> {
  applyTheme(target)
  const next: Partial<UIState> = { theme: target }
  if (state.bg.color) {
    const nextBg = { ...state.bg, color: undefined }
    saveBg(nextBg)
    next.bg = nextBg
  }
  return next
}

export const useUIStore = create<UIState>((set) => ({
  style: 'luna',
  phase: 'plan',
  mode: 'teaching', // 默认学习模式：与后端默认一致（零行为变化）
  busy: false,
  theme: initialTheme,
  bg: initialBg,
  setStyle: (style) => set({ style }),
  setPhase: (phase) => set({ phase }),
  setMode: (mode) => set({ mode }),
  setBusy: (busy) => set({ busy }),
  setTheme: (theme) => {
    set((state) => {
      if (theme === state.theme) return state
      return themeWithResetColor(theme, state) as UIState
    })
  },
  setBg: (bg) => {
    saveBg(bg)
    set({ bg })
  },
}))
