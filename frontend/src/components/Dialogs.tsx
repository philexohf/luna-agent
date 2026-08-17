import { useEffect, useRef, useState } from 'react'
import { Button, Card, Checkbox, Input } from 'antd'

const DECIDE_SECONDS = 120 // 对齐后端 approve_timeout / ask 超时（config.yaml）

/** 决策倒计时（对齐旧版 askTimer）：≤30s 黄、≤15s 红，归零自动按默认策略处理。
 *  副作用（onExpire）放在 useEffect 而非 setState updater 内——updater 需纯函数，
 *  StrictMode 开发模式下会被调用两次，导致 confirm/answer 连发。 */
function CountdownText({ onExpire, label }: { onExpire: () => void; label: string }) {
  const [sec, setSec] = useState(DECIDE_SECONDS)
  const expireRef = useRef(onExpire)
  expireRef.current = onExpire
  useEffect(() => {
    const t = setInterval(() => {
      setSec((s) => (s <= 1 ? 0 : s - 1))
    }, 1000)
    return () => clearInterval(t)
  }, [])
  useEffect(() => {
    if (sec === 0) expireRef.current()
  }, [sec])
  const cls = sec <= 15 ? 'font-bold text-red-400' : sec <= 30 ? 'text-amber-400' : 'text-dim'
  return (
    <span className={`text-xs ${cls}`}>
      ⏱ {sec}s 后自动{label}
    </span>
  )
}

/** 审批弹窗（run 命令确认，v2.16）。 */
export function ConfirmModal({
  detail,
  onResolve,
}: {
  detail: string
  onResolve: (allow: boolean) => void
}) {
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
      <Card className="w-[420px]" title="⚠️ 命令审批">
        <div className="mb-3 break-all rounded-md border border-border bg-panel p-2 font-mono text-xs text-text">{detail}</div>
        <div className="mb-3 text-xs text-dim">
          该命令不在只读白名单内，需你确认后执行。批准后 60 秒内同类命令不再询问。
        </div>
        <div className="mb-3">
          <CountdownText label="拒绝" onExpire={() => onResolve(false)} />
        </div>
        <div className="flex justify-end gap-2">
          <Button onClick={() => onResolve(false)}>拒绝</Button>
          <Button type="primary" onClick={() => onResolve(true)}>
            允许执行
          </Button>
        </div>
      </Card>
    </div>
  )
}

/** 交互提问弹窗（ask_user，v2.16）。 */
export function AskModal({
  question,
  options,
  multi,
  allowSkip,
  onResolve,
}: {
  question: string
  options: string[]
  multi: boolean
  allowSkip: boolean
  onResolve: (answer: string | null, skipped: boolean) => void
}) {
  const [picked, setPicked] = useState<string[]>([])
  const [text, setText] = useState('')

  const toggle = (opt: string) => {
    if (multi) {
      setPicked((p) => (p.includes(opt) ? p.filter((x) => x !== opt) : [...p, opt]))
    } else {
      setPicked([opt])
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60">
      <Card className="w-[440px]" title="💬 导师提问" styles={{ body: { textAlign: 'left' } }}>
        <div className="mb-3 text-sm text-text">{question}</div>
        {options.length > 0 ? (
          <div className="mb-3 flex flex-col gap-1.5">
            {options.map((opt, i) =>
              multi ? (
                <Checkbox key={i} checked={picked.includes(opt)} onChange={() => toggle(opt)}>
                  {opt}
                </Checkbox>
              ) : (
                <Button
                  key={i}
                  block
                  size="small"
                  type={picked.includes(opt) ? 'primary' : 'default'}
                  onClick={() => toggle(opt)}
                  style={{ textAlign: 'left', justifyContent: 'flex-start' }}
                >
                  {String.fromCharCode(65 + i)}. {opt}
                </Button>
              ),
            )}
          </div>
        ) : (
          <Input.TextArea rows={2} value={text} onChange={(e) => setText(e.target.value)} className="mb-3" />
        )}
        <div className="mb-3 flex items-center justify-between">
          <span className="text-xs text-dim">超时未答复将自动跳过</span>
          <CountdownText label="跳过" onExpire={() => onResolve(null, true)} />
        </div>
        <div className="flex justify-end gap-2">
          {allowSkip && (
            <Button onClick={() => onResolve(null, true)}>跳过</Button>
          )}
          <Button
            type="primary"
            disabled={options.length > 0 ? picked.length === 0 : !text.trim()}
            onClick={() => onResolve(options.length > 0 ? picked.join(',') : text.trim(), false)}
          >
            提交
          </Button>
        </div>
      </Card>
    </div>
  )
}
