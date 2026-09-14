import { api, apiPost, getToken } from './client'
import type { ChainStatus, ChatMessage, InfoResponse, Persona, TodoItem, UsageResponse } from './types'

export interface SettingsResponse {
  llm: {
    provider: string
    model: string
    base_url: string
    context_tokens: number
    ollama_enabled: boolean
    providers: Array<{
      id: string
      model: string
      context_tokens: number
      has_api_key: boolean
      models: Array<{ id: string; label: string }>
    }>
  }
  has_api_key: boolean
  auth: {
    enabled: boolean
    has_password: boolean
    has_admin: boolean
    username: string
    is_admin: boolean
    privileged?: boolean
  }
}

export interface SessionSummary {
  id: string
  title: string
  style: string
  phase: string
  created_at: string
  message_count: number
}

export interface UserRow {
  username: string
  role: 'admin' | 'learner'
  created: string
}

export interface UploadRow {
  file_id: string
  name: string
  size: number
  created: string
}

export interface AuditItem {
  ts?: string
  created_at?: string
  event_type?: string
  summary?: string
  target?: string
  outcome?: string
  detail?: string | object
}

export interface ChainTemplateRow {
  name: string
  id: string | null
  subject: string | null
  steps: number
  source: 'builtin' | 'user'
  error?: string
  /** 教学规则（R1~R4）违规说明；空/缺省 = 通过。存量违规链路只靠它才看得见。 */
  issues?: string[]
}

export interface ChainStepPreview {
  id: string
  step: string
  tools: string[] | null
  prompt: string | null
  complete_on: string | null
  on_outcome: Record<string, string> | null
  timeout_s: number | null
  on_timeout: string | null
  next: string | null
  on_fail: string | null
  exit: boolean
  delay_s: number | null
  loop: number
}

export interface ChainPreview {
  name: string
  subject: string | null
  entry: string
  warnings: string[]
  missing_tools: string[]
  /** 教学规则（R1~R4）违规说明 —— 非空则确认导入会被后端拒绝。 */
  issues: string[]
  steps: ChainStepPreview[]
}

export const endpoints = {
  info: () => api<InfoResponse>('/api/info'),
  personas: () => api<{ personas: Persona[]; current: string }>('/api/personas'),
  history: () => api<{ messages: ChatMessage[]; style: string; phase: string }>('/api/history'),
  usageToday: () => api<UsageResponse>('/api/usage?today=1'),
  state: () => api<{ current: string; history: Array<{ from: string; to: string; reason: string }> }>('/api/state'),
  settings: () => api<SettingsResponse>('/api/settings'),
  avatar: () => api<{ ok: boolean; url: string | null }>('/api/avatar'),  audit: (days = 7) => api<{ total: number; items: AuditItem[] }>(`/api/audit?days=${days}`),

  setStyle: (style: string) => apiPost<{ ok: boolean }>('/api/style', { style }),
  setPhase: (phase: string) => apiPost<{ ok: boolean }>('/api/phase', { phase }),
  /** 会话模式（2026-09-14）：teaching 写学习库 / casual 纯聊天不写。
   *  chain_cleared：切到 casual 会自动退出教学链路（环节白名单可能只含被剔除的工具），
   *  由后端回传事实，前端据此明说一句，不让它成为静默副作用。 */
  setMode: (mode: 'teaching' | 'casual') =>
    apiPost<{
      ok: boolean
      error?: string
      mode: 'teaching' | 'casual'
      active_tools?: string[]
      chain_cleared?: boolean
    }>('/api/mode', { mode }),
  setTools: (enabled: boolean) => apiPost<{ ok: boolean; tools_enabled: boolean }>('/api/tools', { enabled }),
  setRag: (enabled: boolean) =>
    apiPost<{ ok: boolean; rag_enabled?: boolean; rag_warm?: boolean }>('/api/rag', { enabled }),
  reset: () => apiPost<{ ok: boolean }>('/api/reset', {}),
  setModel: (overrides: { provider?: string; model?: string; base_url?: string; context_tokens?: number }) =>
    apiPost<{ ok: boolean; error?: string; provider: string; model: string; base_url: string }>('/api/model', overrides),
  setOllama: (enabled: boolean) =>
    apiPost<{ ok: boolean; error?: string; ollama_enabled: boolean }>('/api/ollama', { enabled }),
  setKey: (api_key: string) =>
    apiPost<{ ok: boolean; error?: string; has_api_key?: boolean; model?: string; provider?: string }>(
      '/api/key',
      { api_key },
    ),
  setProject: (path: string) => apiPost<{ ok: boolean; error?: string; project_root: string }>('/api/project', { path }),
  browseFolder: () => apiPost<{ ok: boolean; path: string | null }>('/api/browse-folder', {}),

  login: (username: string, password: string) =>
    apiPost<{ ok: boolean; token: string | null; username?: string; error?: string }>('/api/login', {
      username,
      password,
    }),
  register: (username: string, password: string) =>
    apiPost<{ ok: boolean; error?: string }>('/api/register', { username, password }),
  confirm: (id: string, allow: boolean) => apiPost<{ ok: boolean }>('/api/confirm', { id, allow }),
  answer: (id: string, answer: string | null, skipped: boolean) =>
    apiPost<{ ok: boolean }>('/api/answer', { id, answer, skipped }),

  users: () => api<{ users: UserRow[]; admin: string; is_admin: boolean }>('/api/users'),
  createUser: (username: string, password: string) =>
    apiPost<{ ok: boolean; username: string; error?: string }>('/api/users', { username, password }),
  resetUserPassword: (username: string, new_password: string) =>
    apiPost<{ ok: boolean; error?: string }>(`/api/users/${encodeURIComponent(username)}/password`, { new_password }),
  deleteUser: (username: string, purge: boolean) =>
    api<{ ok: boolean; error?: string; purged_files?: { removed: number } }>(
      `/api/users/${encodeURIComponent(username)}${purge ? '?purge=1' : ''}`,
      { method: 'DELETE' },
    ),

  personasImport: (payload: { json_template?: string; markdown?: string }) =>
    apiPost<{ ok: boolean; error?: string; id?: string; name?: string; subject?: string }>(
      '/api/personas/import',
      payload,
    ),
  personaExport: (pid: string) => api<{ ok: boolean; error?: string; markdown?: string }>(`/api/personas/export/${pid}`),

  uploads: () => api<{ uploads: UploadRow[] }>('/api/uploads'),
  deleteUpload: (file_id: string) =>
    api<{ ok: boolean }>(`/api/uploads/${encodeURIComponent(file_id)}`, { method: 'DELETE' }),
  batchDeleteUploads: (file_ids: string[]) =>
    apiPost<{ ok: boolean; error?: string; deleted?: number; failed?: string[] }>('/api/uploads/batch-delete', { file_ids }),

  chainTemplates: () => api<{ ok: boolean; templates: ChainTemplateRow[] }>('/api/chain/templates'),
  chainStatus: () => api<{ ok: boolean; chain: ChainStatus | null }>('/api/chain'),
  activateChain: (name: string) =>
    apiPost<{ ok: boolean; error?: string; chain: ChainStatus | null; active_tools?: string[] }>('/api/chain', {
      name,
    }),
  deactivateChain: () => api<{ ok: boolean; chain: null }>('/api/chain', { method: 'DELETE' }),
  chainTemplateRaw: (name: string) =>
    api<{ ok: boolean; error?: string; name: string; yaml: string; source: string }>(
      `/api/chain/templates/${encodeURIComponent(name)}`,
    ),
  chainImportPreview: (name: string, yaml: string) =>
    apiPost<{
      ok: boolean
      error?: string
      exists?: boolean
      conflict_builtin?: boolean
      preview?: ChainPreview
    }>('/api/chain/import', { name, yaml }),
  chainImportConfirm: (name: string, yaml: string) =>
    apiPost<{ ok: boolean; error?: string; name?: string; issues?: string[] }>('/api/chain/import/confirm', { name, yaml }),
  chainDelete: (name: string) =>
    api<{ ok: boolean; error?: string }>(`/api/chain/templates/${encodeURIComponent(name)}`, { method: 'DELETE' }),

  sessions: () => api<{ sessions: SessionSummary[]; current_style: string }>('/api/sessions'),
  saveSession: (title: string) => apiPost<{ ok: boolean; session_id: string }>('/api/sessions', { title }),
  loadSession: (session_id: string) =>
    apiPost<{ ok: boolean; phase: string; style: string }>(`/api/sessions/${encodeURIComponent(session_id)}/load`, {}),
  deleteSession: (session_id: string) =>
    api<{ ok: boolean }>(`/api/sessions/${encodeURIComponent(session_id)}`, { method: 'DELETE' }),
  exportSessionUrl: (session_id: string) => `/api/sessions/${encodeURIComponent(session_id)}/export`,
}

/** 附件上传（multipart）。 */
export async function uploadAvatar(file: File): Promise<{ ok: boolean; error?: string; url?: string }> {
  const form = new FormData()
  form.append('file', file)
  const headers = new Headers()
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const resp = await fetch('/api/avatar', { method: 'POST', headers, body: form })
  if (!resp.ok) {
    let err = `HTTP ${resp.status}`
    try {
      const d = await resp.json()
      err = d.error || err
    } catch {
      /* 非 JSON */
    }
    return { ok: false, error: err }
  }
  return (await resp.json()) as { ok: boolean; error?: string; url?: string }
}

export async function uploadFile(file: File): Promise<{ ok: boolean; error?: string; file_id?: string; name?: string }> {
  const form = new FormData()
  form.append('file', file)
  const headers = new Headers()
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const resp = await fetch('/api/upload', { method: 'POST', headers, body: form })
  if (!resp.ok) {
    let message = `HTTP ${resp.status}`
    try {
      const d = await resp.json()
      message = d.error || message
    } catch {
      /* ignore */
    }
    return { ok: false, error: message }
  }
  return (await resp.json()) as { ok: boolean; file_id: string; name: string }
}

// ── 教学工具箱（v2.18） ────────────────────────────────────────────────

export interface GradeAnalysisStats {
  n: number
  avg: number
  max: number
  min: number
  passed: number
  pass_rate: number
  buckets: Record<string, number>
  classes?: Array<{ class: string; n: number; avg: number; pass_rate: number }>
}

export interface AnalyzeGradesResult {
  ok: boolean
  error?: string
  stats?: GradeAnalysisStats
  chart_url?: string
  conclusion?: string
  report_url?: string
}

/** 学情分析：上传成绩表 csv → 统计 + 图表 + 结论（multipart）。 */
export async function analyzeGrades(file: File): Promise<AnalyzeGradesResult> {
  const form = new FormData()
  form.append('file', file)
  const headers = new Headers()
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const resp = await fetch('/api/toolbox/analyze-grades', { method: 'POST', headers, body: form })
  if (!resp.ok) {
    let message = `HTTP ${resp.status}`
    try {
      const d = await resp.json()
      message = d.error || message
    } catch {
      /* ignore */
    }
    return { ok: false, error: message }
  }
  return (await resp.json()) as AnalyzeGradesResult
}

export const toolboxLessonPlan = (body: { subject: string; stage: string; topic: string }) =>
  apiPost<{ ok: boolean; error?: string; plan?: string }>('/api/toolbox/lesson-plan', body)

/** 试卷批改专用上传（豁免限流，一次可传几十份）。 */
export async function uploadSheet(file: File): Promise<{ ok: boolean; error?: string; file_id?: string; name?: string }> {
  const form = new FormData()
  form.append('file', file)
  const headers = new Headers()
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const resp = await fetch('/api/toolbox/upload-sheet', { method: 'POST', headers, body: form })
  if (!resp.ok) {
    let message = `HTTP ${resp.status}`
    try {
      const d = await resp.json()
      message = d.error || message
    } catch {
      /* ignore */
    }
    return { ok: false, error: message }
  }
  return (await resp.json()) as { ok: boolean; file_id: string; name: string }
}

export const toolboxExam = (body: { subject: string; count: number; kind: string }) =>
  apiPost<{ ok: boolean; error?: string; exam?: string; answer?: string }>('/api/toolbox/exam', body)

export interface ExamTemplateSection {
  title: string
  type: string
  sample_count?: number
  score_per?: number | null
  score_total?: number | null
  count?: number
}

export interface ExamTemplatePreview {
  title: string
  mode: 'sample' | 'blank'
  sections: ExamTemplateSection[]
  question_count: number
}

export const examTemplateAnalyze = (body: { template_file_id: string }) =>
  apiPost<{ ok: boolean; error?: string; preview?: ExamTemplatePreview }>(
    '/api/toolbox/exam-template/analyze',
    body,
  )

export const examTemplateGenerate = (body: { template_file_id: string; material_file_ids: string[] }) =>
  apiPost<{
    ok: boolean
    error?: string
    exam_url?: string
    answer_url?: string
    total_score?: number
    sections?: ExamTemplateSection[]
  }>('/api/toolbox/exam-template/generate', body)

export interface PlanSectionInfo {
  title: string
  has_table?: boolean
}

export interface PlanTemplatePreview {
  title: string
  mode: 'template' | 'free'
  sections: PlanSectionInfo[]
}

export const lessonPlanTemplateAnalyze = (body: { template_file_id: string }) =>
  apiPost<{ ok: boolean; error?: string; preview?: PlanTemplatePreview }>(
    '/api/toolbox/lesson-plan-template/analyze',
    body,
  )

export const lessonPlanTemplateGenerate = (body: {
  template_file_id: string
  course_name: string
  material_file_ids: string[]
}) =>
  apiPost<{ ok: boolean; error?: string; plan_url?: string; sections?: PlanSectionInfo[] }>(
    '/api/toolbox/lesson-plan-template/generate',
    body,
  )

export interface GradeStats {
  n: number
  avg_score: number
  max_score: number
  full_marks: number
  pass_rate: number
  top_wrong: Array<{ no: number; wrong: number; type: string }>
  manual_count?: number
  subjective_count?: number
}

export interface GradeCell {
  score: number
  graded: boolean
  reason?: string
}

export interface GradeRow {
  name: string
  answers: Record<string, GradeCell>
  score: number
  max: number
}

export const toolboxGrade = (body: {
  answer: string
  answer_file_id?: string
  files: Array<{ file_id: string; name: string }>
}) =>
  apiPost<{
    ok: boolean
    error?: string
    stats?: GradeStats
    rows?: GradeRow[]
    qmap?: Record<string, string>
    score_url?: string
    report_url?: string
  }>('/api/toolbox/grade', body)

/** 会话导出（带 token 下载）。 */
export async function downloadSessionExport(session_id: string) {
  const headers = new Headers()
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const resp = await fetch(endpoints.exportSessionUrl(session_id), { headers })
  if (!resp.ok) throw new Error(`导出失败（${resp.status}）`)
  const blob = await resp.blob()
  const a = document.createElement('a')
  a.href = URL.createObjectURL(blob)
  a.download = `luna_chat_${session_id}.md`
  a.click()
  URL.revokeObjectURL(a.href)
}

/** 聊天 SSE：直接返回 fetch 的 Response，由 useChatStream 解析。 */
export function chatStream(message: string, attachments: string[] = [], signal?: AbortSignal) {
  const headers = new Headers({ 'Content-Type': 'application/json' })
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  return fetch('/api/chat', {
    method: 'POST',
    headers,
    body: JSON.stringify({ message, attachments }),
    signal,
  })
}

/** Steer 注入（v2.23）：turn 活跃时把消息注入当前轮（非流式 JSON），旧流继续输出。 */
export async function steerChat(message: string, attachments: string[] = []): Promise<{
  ok: boolean
  steered: boolean
  reason?: string
}> {
  const headers = new Headers({ 'Content-Type': 'application/json' })
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const resp = await fetch('/api/steer', {
    method: 'POST',
    headers,
    body: JSON.stringify({ message, attachments }),
  })
  if (!resp.ok) {
    return { ok: false, steered: false, reason: `HTTP ${resp.status}` }
  }
  return (await resp.json()) as { ok: boolean; steered: boolean; reason?: string }
}

export type { TodoItem }
