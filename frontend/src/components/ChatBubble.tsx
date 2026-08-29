import type { ReactNode } from 'react'

/** 聊天气泡（Tailwind 自由区原语，v2.16）——业务代码不直接裸写样式，
 *  气泡内 markdown/公式/图像由阶段 1 的 MessageContent 组件渲染。 */
export function ChatBubble({
  role,
  children,
  avatar,
  mentorName,
  phase = 'plan',
  style = 'luna',
  userAvatar,
}: {
  role: 'user' | 'bot' | 'tool'
  children: ReactNode
  avatar?: string
  mentorName?: string
  phase?: 'plan' | 'execute'
  style?: string
  userAvatar?: string // 用户头像（v2.26：可设置；未设置回退默认）
}) {
  if (role === 'user') {
    return (
      <div className="flex justify-end gap-2.5">
        <div className="bubble-user-bg bubble-user-text max-w-[80%] rounded-2xl rounded-br-md border border-accent/40 px-3.5 py-2.5 whitespace-pre-wrap">
          {children}
        </div>
        <img
          src={userAvatar || '/resources/avatars/user3.png?v=2'}
          alt="用户"
          className="mt-0.5 h-10 w-10 shrink-0 rounded-full object-cover ring-2 ring-border"
        />
      </div>
    )
  }
  if (role === 'tool') {
    return (
      <div className="flex gap-2">
        <div className="max-w-[80%] rounded-lg border border-dashed border-border bg-panel px-3 py-1.5 font-mono text-xs text-dim">
          {children}
        </div>
      </div>
    )
  }
  return (
    <div className="flex gap-2.5">
      {avatar && (
        <img
          src={avatar}
          alt={mentorName || '导师'}
          className="mt-0.5 h-10 w-10 shrink-0 rounded-full object-cover ring-2 ring-border"
        />
      )}
      <div
        className={`max-w-[85%] rounded-2xl rounded-tl-sm border border-border bg-bubble px-3.5 py-2.5 leading-7 ${
          phase === 'plan' ? 'border-l-4 border-l-[color:var(--plan)]' : 'border-l-4 border-l-[color:var(--execute)]'
        } style-${style}`}
      >
        {children}
      </div>
    </div>
  )
}
