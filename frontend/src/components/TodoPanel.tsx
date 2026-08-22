import { Empty } from 'antd'
import { useChatStore } from '../store/chat'

/** 任务清单面板（todo_write 工具实时同步）。 */
export function TodoPanel() {
  const todos = useChatStore((s) => s.todos)
  if (!todos.length) return null
  const icon = (st: string) =>
    st === 'doing' ? '🔄' : st === 'done' ? '✅' : st === 'skipped' ? '⏭️' : '⬜'
  return (
    <div className="max-w-md rounded-xl border border-border bg-panel p-3">
      <div className="mb-1 text-xs font-bold text-dim">任务清单</div>
      {todos.map((t) => (
        <div key={t.id ?? t.title ?? t.content} className="flex items-center gap-2 py-0.5 text-sm text-text">
          <span>{icon(t.status)}</span>
          <span className={t.status === 'done' ? 'line-through opacity-50' : ''}>{t.title ?? t.content ?? ''}</span>
        </div>
      ))}
      {!todos.length && <Empty description="无任务" image={Empty.PRESENTED_IMAGE_SIMPLE} />}
    </div>
  )
}
