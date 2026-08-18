import { useEffect, useState } from 'react'
import { Popover, Tag } from 'antd'
import { LinkOutlined } from '@ant-design/icons'
import { useChatStore } from '../store/chat'
import type { ChainStepLog } from '../api/types'

const STEP_ZH: Record<string, string> = {
  explain: '讲解',
  quiz: '考察',
  review: '总结',
  decompose: '分解',
  run: '实跑',
}

const stepLabel = (s: string) => STEP_ZH[s] ?? s

/** 停顿倒计时（delay_s）：链路完成信号满足后停顿 N 秒再迁移——显示剩余秒数。 */
function useDelayCountdown(delayUntil: number | undefined | null) {
  const [left, setLeft] = useState(() =>
    delayUntil ? Math.max(0, Math.ceil(delayUntil * 1000 - Date.now()) / 1000) : 0,
  )
  useEffect(() => {
    if (!delayUntil) {
      setLeft(0)
      return
    }
    let timer: number | undefined
    const tick = () => {
      const v = Math.max(0, Math.ceil(delayUntil * 1000 - Date.now()) / 1000)
      setLeft(v)
      if (v <= 0 && timer !== undefined) {
        clearInterval(timer)  // 到 0 即停表（评审修复：此前 200ms 空转直到 delayUntil 变化）
        timer = undefined
      }
    }
    tick()
    timer = window.setInterval(tick, 200)
    return () => {
      if (timer !== undefined) clearInterval(timer)
    }
  }, [delayUntil])
  return left
}

/** 链路状态徽章（v2.16 状态可感知）：聊天区顶部显示当前教学链路与环节；
 *  delay 停顿期显示倒计时；点击展开每步执行日志。链路结束（store.chain=null）直接消失。 */
export function ChainStatusBadge() {
  const chain = useChatStore((s) => s.chain)
  const delayLeft = useDelayCountdown(chain?.delay_until)
  if (!chain) return null

  const content = (
    <div className="w-[360px]">
      <div className="mb-2 text-xs text-dim">
        {chain.name} · 入口已完成 {chain.log.filter((l) => l.completed_at).length}/{chain.log.length} 步
      </div>
      <div className="flex max-h-[280px] flex-col gap-1.5 overflow-y-auto">
        {chain.log.map((l: ChainStepLog, i) => (
          <div key={i} className="rounded-md border border-border bg-panel px-2 py-1.5 text-xs">
            <div className="flex items-center gap-1.5">
              <span className="font-bold text-text">
                {l.id}
                <span className="ml-1 font-normal text-dim">({stepLabel(l.step)})</span>
              </span>
              {l.outcome && <Tag color={l.outcome === 'correct' ? 'green' : l.outcome === 'wrong' ? 'red' : 'default'} className="!mr-0">{l.outcome}</Tag>}
              {l.timed_out && <Tag color="orange" className="!mr-0">超时</Tag>}
              <div className="flex-1" />
              {l.duration_s != null && <span className="text-dim">{l.duration_s}s</span>}
            </div>
            {l.reason && <div className="mt-0.5 text-dim">→ {l.reason}</div>}
          </div>
        ))}
      </div>
    </div>
  )

  return (
    <Popover trigger="click" content={content} title="教学链路执行日志">
      <span
        className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-[color:var(--plan)] bg-panel px-2.5 py-1 text-xs text-text hover:border-accent"
        title="点击查看链路执行日志"
      >
        <LinkOutlined className="text-[color:var(--plan)]" />
        链路模式 · {chain.name}
        {chain.current && (
          <span className="text-dim">
            {chain.current}（{stepLabel(chain.step ?? '')}）
          </span>
        )}
        {delayLeft > 0 && <span className="text-[color:var(--plan)]">⏳ {delayLeft}s 后进入下一环节</span>}
      </span>
    </Popover>
  )
}
