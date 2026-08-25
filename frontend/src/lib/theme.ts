import type { ThemeConfig } from 'antd'

/** 露娜主题：名称 → CSS 变量族 + AntD token（v2.16）。
 *  CSS 变量是唯一事实源（index.css 定义）；AntD token 从同组变量派生，
 *  保证「换主题只动一处」——Tailwind 自由区与 AntD 组件视觉一致。 */
export const THEMES = ['moon', 'dawn', 'plain', 'artemis', 'ishtar', 'ostara', 'yaoji'] as const
export type ThemeName = (typeof THEMES)[number]

const THEME_LABELS: Record<ThemeName, string> = {
  moon: '月夜',
  dawn: '晨曦',
  plain: '简约',
  artemis: '寒夜',
  ishtar: '星沙',
  ostara: '花信',
  yaoji: '青绿',
}

export function themeLabel(name: ThemeName): string {
  return THEME_LABELS[name]
}

export function antdTokens(): ThemeConfig {
  const css = getComputedStyle(document.documentElement)
  const get = (v: string, fallback: string) => {
    const val = css.getPropertyValue(v).trim()
    return val || fallback
  }
  return {
    token: {
      colorPrimary: get('--accent', '#5b8cff'),
      colorBgBase: get('--panel', '#171a23'),
      colorTextBase: get('--text', '#e6e9f0'),
      colorBorder: get('--border', '#262b3a'),
      borderRadius: 8,
      fontSize: 13,
    },
    components: {
      Layout: {
        bodyBg: get('--bg', '#0f1117'),
        headerBg: get('--panel', '#171a23'),
      },
      Table: {
        headerBg: get('--panel', '#171a23'),
      },
      Modal: {
        contentBg: get('--panel', '#171a23'),
      },
    },
  }
}

export function applyTheme(name: ThemeName) {
  document.documentElement.dataset.theme = name
  try {
    localStorage.setItem('luna_theme', name)
  } catch {
    /* 隐私模式忽略 */
  }
}

export function loadTheme(): ThemeName {
  try {
    const saved = localStorage.getItem('luna_theme') as ThemeName | null
    if (saved && THEMES.includes(saved)) return saved
  } catch {
    /* ignore */
  }
  return 'moon'
}

/* ── 背景定制（对齐旧版 bgColor/bgImg/bgOpacity，v2.16）──
   实现为 CSS 变量覆盖：inline style 注入 documentElement，
   优先级高于任何主题定义。背景颜色在切换主题时被还原为主题默认
   （见 store/ui.ts setTheme），图案/透明度为内容定制不随主题重置。 */
export interface BgOverride {
  color?: string // 背景色（覆盖 --bg）
  img?: string // 背景图案文件名（assets/bg 下，不含扩展名），undefined = 无图案
  opacity?: number // 图案不透明度 0~1（0=不可见）
}

const BG_KEY = 'luna_bg'

// v2.24：背景图迁至 resources/bg/，列表由 GET /api/resources/bg 动态拉取（新增图免改代码）；
// 拉取失败回退内置清单（不阻塞外观渲染）
export const BG_IMAGES_FALLBACK = ['moon', 'back', 'logo', 'luna_title', 'luna_end', 'artemis', 'ishtar', 'ostara', 'yaoji']

let _bgCache: string[] | null = null

export async function fetchBgImages(): Promise<string[]> {
  if (_bgCache) return _bgCache
  try {
    const resp = await fetch('/api/resources/bg', { headers: { Accept: 'application/json' } })
    const d = (await resp.json()) as { ok?: boolean; backgrounds?: string[] }
    if (d.ok && Array.isArray(d.backgrounds) && d.backgrounds.length > 0) {
      _bgCache = d.backgrounds
      return _bgCache
    }
  } catch {
    /* ignore */
  }
  return BG_IMAGES_FALLBACK
}

export function loadBg(): BgOverride {
  try {
    const raw = localStorage.getItem(BG_KEY)
    if (raw) return JSON.parse(raw) as BgOverride
  } catch {
    /* ignore */
  }
  return {}
}

/** 将背景定制写入 DOM（CSS 变量覆盖层），不负责持久化。 */
export function applyBg(ov: BgOverride) {
  const s = document.documentElement.style
  if (ov.color) s.setProperty('--bg', ov.color)
  else s.removeProperty('--bg')
  if (ov.img) s.setProperty('--bg-image', `url(/resources/bg/${ov.img}.png)`)
  else s.removeProperty('--bg-image')
  if (ov.opacity !== undefined) s.setProperty('--bg-opacity', String(ov.opacity))
  else s.removeProperty('--bg-opacity')
}

/** 写入并持久化背景定制。 */
export function saveBg(ov: BgOverride) {
  applyBg(ov)
  try {
    localStorage.setItem(BG_KEY, JSON.stringify(ov))
  } catch {
    /* ignore */
  }
}
