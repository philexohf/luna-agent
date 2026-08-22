import { create } from 'zustand'
import type { ChainStatus, TodoItem } from '../api/types'

export interface UiChatMessage {
  role: 'user' | 'assistant'
  content: string
  images?: string[] // 用户发送的图片预览 URL（对象 URL / data URL），仅回显用
  reasoning?: string // 模型思考过程（v2.26）：流式累积，折叠展示
}

export interface ToolEntry {
  id: string
  name: string
  args: string
  status: 'pending' | 'success' | 'failed' | 'interrupted'
}

export interface SystemNote {
  id: string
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
  addUser: (text: string, images?: string[]) => void
  addAssistant: (text: string) => void
  appendReasoning: (text: string) => void
  toolStart: (id: string, name: string, args: string) => void
  toolDone: (id: string, status: ToolEntry['status']) => void
  setTodos: (items: TodoItem[]) => void
  addNote: (text: string, kind?: SystemNote['kind']) => void
  removeNote: (id: string) => void
  removeNotes: (kind?: SystemNote['kind']) => void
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
// 自动消失（v2.21）：info/error 为临时提示，8s 后按 id 移除；queue 为持续状态提示
// （排队中的唯一指示），不自动消失，由队列清空时 removeNotes('queue') 收敛。
const NOTE_AUTO_DISMISS_MS = 8000
let _noteSeq = 0
const _noteTimers = new Map<string, ReturnType<typeof setTimeout>>()

export const useChatStore = create<ChatState>((set) => ({
  messages: [],
  tools: [],
  todos: [],
  notes: [],
  busy: false,
  queueLength: 0,
  chain: null,
  setMessages: (messages) => set({ messages }),
  addUser: (text, images) => set((s) => ({ messages: [...s.messages, { role: 'user', content: text, images }] })),
  addAssistant: (text) => set((s) => ({ messages: [...s.messages, { role: 'assistant', content: text }] })),
  appendReasoning: (text) =>
    set((s) => {
      // 思考分片累积到最后一条 assistant 消息（流式期间该气泡已由 addAssistant('') 创建）
      const msgs = s.messages
      const last = msgs[msgs.length - 1]
      if (!last || last.role !== 'assistant') {
        return { messages: [...msgs, { role: 'assistant', content: '', reasoning: text }] }
      }
      return {
        messages: [...msgs.slice(0, -1), { ...last, reasoning: (last.reasoning || '') + text }],
      }
    }),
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
    const id = `n${++_noteSeq}`
    set((s) => ({ notes: [...s.notes.slice(-20), { id, text, kind }] }))
    if (kind !== 'queue') {
      _noteTimers.set(
        id,
        setTimeout(() => {
          _noteTimers.delete(id)
          useChatStore.getState().removeNote(id)
        }, NOTE_AUTO_DISMISS_MS),
      )
    }
  },
  removeNote: (id) => set((s) => ({ notes: s.notes.filter((n) => n.id !== id) })),
  removeNotes: (kind) =>
    set((s) => (kind ? { notes: s.notes.filter((n) => n.kind !== kind) } : { notes: [] })),
  clearNotes: () => set({ notes: [] }),
  setBusy: (busy) => set({ busy }),
  setQueueLength: (queueLength) => set({ queueLength }),
  setChain: (chain) => set({ chain }),
  interruptPendingTools: () =>
    set((s) => ({
      tools: s.tools.map((t) => (t.status === 'pending' ? { ...t, status: 'interrupted' as const } : t)),
    })),
  reset: () => {
    // 清掉未到期的自动消失定时器，避免 reset 后空转 removeNote
    _noteTimers.forEach((t) => clearTimeout(t))
    _noteTimers.clear()
    set({ messages: [], tools: [], todos: [], notes: [], chain: null })
  },
}))
