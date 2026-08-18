import { create } from 'zustand'
import type { ChainStatus, TodoItem } from '../api/types'

export interface UiChatMessage {
  role: 'user' | 'assistant'
  content: string
}

export interface ToolEntry {
  id: string
  name: string
  args: string
  status: 'pending' | 'success' | 'failed' | 'interrupted'
}

export interface SystemNote {
  text: string
  kind: 'info' | 'error' | 'queue'
}

/** 聊天状态（v2.16）：消息历史 / 工具记录 / todo / 系统提示 / busy / 链路状态。 */
interface ChatState {
  messages: UiChatMessage[]
  tools: ToolEntry[]
  todos: TodoItem[]
  notes: SystemNote[]
  busy: boolean
  queueLength: number
  chain: ChainStatus | null
  setMessages: (m: UiChatMessage[]) => void
  addUser: (text: string) => void
  addAssistant: (text: string) => void
  toolStart: (id: string, name: string, args: string) => void
  toolDone: (id: string, status: ToolEntry['status']) => void
  setTodos: (items: TodoItem[]) => void
  addNote: (text: string, kind?: SystemNote['kind']) => void
  clearNotes: () => void
  setBusy: (b: boolean) => void
  setQueueLength: (n: number) => void
  setChain: (c: ChainStatus | null) => void
  interruptPendingTools: () => void
  reset: () => void
}

// addNote 去重（v2.17）：并发请求同一错误（如 429 限流）会各自 addNote 刷屏，
// 5s 窗口内相同文本+类型只显示一次。
const NOTE_DEDUP_MS = 5000
let _lastNote: { text: string; kind: SystemNote['kind']; at: number } | null = null

export const useChatStore = create<ChatState>((set) => ({
  messages: [],
  tools: [],
  todos: [],
  notes: [],
  busy: false,
  queueLength: 0,
  chain: null,
  setMessages: (messages) => set({ messages }),
  addUser: (text) => set((s) => ({ messages: [...s.messages, { role: 'user', content: text }] })),
  addAssistant: (text) => set((s) => ({ messages: [...s.messages, { role: 'assistant', content: text }] })),
  toolStart: (id, name, args) =>
    set((s) => ({ tools: [...s.tools, { id, name, args, status: 'pending' as const }] })),
  toolDone: (id, status) =>
    set((s) => ({
      tools: s.tools.some((t) => t.id === id)
        ? s.tools.map((t) => (t.id === id ? { ...t, status } : t))
        : [...s.tools, { id, name: '工具', args: '{}', status }],
    })),
  setTodos: (todos) => set({ todos }),
  addNote: (text, kind = 'info') => {
    const now = Date.now()
    if (_lastNote && _lastNote.text === text && _lastNote.kind === kind && now - _lastNote.at < NOTE_DEDUP_MS) {
      return
    }
    _lastNote = { text, kind, at: now }
    set((s) => ({ notes: [...s.notes.slice(-20), { text, kind }] }))
  },
  clearNotes: () => set({ notes: [] }),
  setBusy: (busy) => set({ busy }),
  setQueueLength: (queueLength) => set({ queueLength }),
  setChain: (chain) => set({ chain }),
  interruptPendingTools: () =>
    set((s) => ({
      tools: s.tools.map((t) => (t.status === 'pending' ? { ...t, status: 'interrupted' as const } : t)),
    })),
  reset: () => set({ messages: [], tools: [], todos: [], notes: [], chain: null }),
}))
