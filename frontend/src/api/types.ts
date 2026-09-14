/** 露娜后端 API 类型与客户端（v2.16 阶段 1）。 */

export interface Persona {
  id: string
  name: string
  role: string
  tagline: string
  subject: string
}

export interface InfoResponse {
  project_root: string
  model: string
  has_api_key: boolean
  auth_enabled: boolean
  tools: string[]
  phase: 'plan' | 'execute'
  /** 会话模式（2026-09-14）：teaching 写学习库 / casual 纯聊天不写。
   *  可选 —— 旧后端无此字段时前端按 teaching 处理，不会白屏。 */
  mode?: 'teaching' | 'casual'
  style: string
  state: string
  tools_enabled: boolean
  rag_enabled: boolean
  rag_warm: boolean
  context?: { percent: number }
}

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
}

export interface UsageResponse {
  total_tokens: number
  day: string
}

/** SSE 事件（/api/chat 流） */
export interface StreamEvent {
  content?: string
  _ev?: 'reason' | 'tool_start' | 'tool' | 'image' | 'confirm' | 'todo' | 'ask' | 'chain' | 'error'
  id?: string
  name?: string
  args?: string
  status?: 'success' | 'failed' | 'interrupted'
  urls?: string[]
  detail?: string
  items?: TodoItem[]
  question?: string
  options?: string[]
  multi?: boolean
  allow_skip?: boolean
  info?: string
  message?: string
  chain?: ChainStatus | null
}

export interface ChainStepLog {
  id: string
  step: string
  started_at?: string
  completed_at?: string | null
  reason?: string | null
  outcome?: string | null
  timed_out?: boolean
  duration_s?: number | null
}

export interface ChainStatus {
  id: string
  name: string
  active: boolean
  current: string | null
  step: string | null
  delay_until?: number | null
  log: ChainStepLog[]
}

export interface TodoItem {
  id?: string
  title?: string
  content?: string // 后端 TodoList 原始字段（v2.26：与 title 同值，兼容旧数据）
  status: 'pending' | 'doing' | 'done' | 'skipped'
}
