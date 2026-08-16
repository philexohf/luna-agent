/** fetch 封装（v2.16）：token 注入 + 401 联动登录遮罩 + 错误抛出。 */

const TOKEN_KEY = 'luna_token'

export function getToken(): string {
  try {
    return localStorage.getItem(TOKEN_KEY) || ''
  } catch {
    return ''
  }
}

export function setToken(token: string) {
  try {
    if (token) localStorage.setItem(TOKEN_KEY, token)
    else localStorage.removeItem(TOKEN_KEY)
  } catch {
    /* 隐私模式忽略 */
  }
}

/** 401 回调：由 store/auth.ts 注入（弹出登录遮罩）。 */
let onUnauthorized: (() => void) | null = null
export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn
}

/** 手动触发 401 联动（SSE 等绕过 api() 的裸 fetch 通道使用）。 */
export function notifyUnauthorized() {
  onUnauthorized?.()
}

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers)
  const token = getToken()
  if (token && path.startsWith('/api/')) {
    headers.set('Authorization', `Bearer ${token}`)
  }
  if (init.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const resp = await fetch(path, { ...init, headers })
  if (resp.status === 401) {
    onUnauthorized?.()
  }
  if (!resp.ok) {
    let message = `HTTP ${resp.status}`
    try {
      const data = await resp.json()
      message = data.error || data.detail || message
    } catch {
      /* 非 JSON 响应 */
    }
    throw new ApiError(resp.status, message)
  }
  return (await resp.json()) as T
}

export function apiPost<T>(path: string, body: unknown): Promise<T> {
  return api<T>(path, { method: 'POST', body: JSON.stringify(body) })
}
