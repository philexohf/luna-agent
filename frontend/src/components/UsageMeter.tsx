import { useEffect, useState } from 'react'
import { Tooltip } from 'antd'
import { endpoints } from '../api/endpoints'

/** 上下文/token 计量条（v2.16）：80% 竖线 = 压缩触发点。 */
export function UsageMeter() {
  const [pct, setPct] = useState<number | null>(null)
  const [tokens, setTokens] = useState(0)

  useEffect(() => {
    let alive = true
    const refresh = () => {
      endpoints
        .info()
        .then((d) => {
          if (!alive) return
          setPct(d.context?.percent ?? null)
        })
        .catch(() => {})
      endpoints
        .usageToday()
        .then((d) => {
          if (alive) setTokens(d.total_tokens)
        })
        .catch(() => {})
    }
    refresh()
    const timer = setInterval(refresh, 30_000)
    return () => {
      alive = false
      clearInterval(timer)
    }
  }, [])

  const cls = (pct ?? 0) >= 90 ? 'r' : (pct ?? 0) >= 70 ? 'o' : (pct ?? 0) >= 50 ? 'y' : 'g'
  const grad = {
    g: 'bg-gradient-to-r from-emerald-500 to-emerald-700',
    y: 'bg-gradient-to-r from-yellow-500 to-amber-600',
    o: 'bg-gradient-to-r from-orange-400 to-orange-600',
    r: 'bg-gradient-to-r from-red-500 to-red-700',
  }[cls]

  return (
    <Tooltip title="上下文占用（80% 处竖线 = 压缩触发点）/ 今日 token 总量">
      <div className="flex flex-col items-end gap-0.5 text-[11px] text-dim">
        <div className="flex items-center gap-1.5">
          <span className="relative h-3 w-[82px] overflow-visible rounded-md border border-border bg-panel">
            <i className={`absolute bottom-0 left-0 top-0 rounded-l-md ${grad} transition-all`}
               style={{ width: `${Math.min(pct ?? 0, 100)}%` }} />
            <i className="absolute -bottom-[3px] -top-[3px] right-[20%] w-0.5 bg-[#6b7280]" />
          </span>
          <b className="font-semibold text-text">{pct === null ? '…' : `${pct}%`}</b>
        </div>
        <div>今日Token：<b className="text-text">{tokens >= 1_000_000 ? `${(tokens / 1_000_000).toFixed(2)}M` : tokens.toLocaleString()}</b></div>
      </div>
    </Tooltip>
  )
}
