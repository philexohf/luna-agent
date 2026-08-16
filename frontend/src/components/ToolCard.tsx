import { Tooltip } from 'antd'
import { CheckCircleOutlined, CloseCircleOutlined, LoadingOutlined, PauseCircleOutlined } from '@ant-design/icons'
import type { ToolEntry } from '../store/chat'

/** 工具调用卡片（v2.16）：pending 呼吸态 → 终态图标，点击展开参数。 */
export function ToolCard({ entry }: { entry: ToolEntry }) {
  const icon =
    entry.status === 'pending' ? (
      <LoadingOutlined spin className="text-[#ffb454]" />
    ) : entry.status === 'success' ? (
      <CheckCircleOutlined className="text-accent" />
    ) : entry.status === 'interrupted' ? (
      <PauseCircleOutlined className="text-dim" />
    ) : (
      <CloseCircleOutlined className="text-red-400" />
    )
  let argsSummary = entry.args
  try {
    argsSummary = Object.entries(JSON.parse(entry.args))
      .map(([k, v]) => `${k}=${String(v).slice(0, 40)}`)
      .join(', ')
  } catch {
    /* 参数非 JSON：原样显示 */
  }
  return (
    <div className="flex items-center gap-2 rounded-lg border border-dashed border-border bg-panel px-3 py-1.5 font-mono text-xs text-dim">
      {icon}
      <span className="font-bold text-accent">{entry.name}</span>
      <Tooltip title={entry.args}>
        <span className="truncate">{argsSummary}</span>
      </Tooltip>
    </div>
  )
}
