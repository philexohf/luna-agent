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
  _ev?: 'reason' | 'tool_start' | 'tool' | 'image' | 'confirm' | 'todo' | 'ask' | 'error'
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
}

export interface TodoItem {
  id: string
  title: string
  status: 'pending' | 'doing' | 'done' | 'skipped'
}
