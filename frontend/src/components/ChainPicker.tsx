import { useState } from 'react'
import { Button, Popover, Tag } from 'antd'
import { CheckOutlined, DownOutlined, LinkOutlined } from '@ant-design/icons'
import { useQuery } from '@tanstack/react-query'
import { endpoints, type ChainTemplateRow } from '../api/endpoints'
import type { ChainStatus } from '../api/types'

/** 教学链路选择器（v2.20 软链路入口）：卡片式列表 + 当前使用中高亮 + 激活/退出。
 *  语义：链路是软环节——对话上下文保留，随时可「退出链路」回自由模式。 */
export function ChainPicker({
  chain,
  onActivate,
  onDeactivate,
}: {
  chain: ChainStatus | null
  onActivate: (name: string) => void
  onDeactivate: () => void
}) {
  const [open, setOpen] = useState(false)
  const { data } = useQuery({ queryKey: ['chainTemplates'], queryFn: endpoints.chainTemplates })
  const activeName = chain?.id

  const content = (
    <div className="w-72 space-y-1.5">
      {activeName && (
        <div className="mb-1 flex items-center justify-between rounded-md border border-[color:var(--plan)] bg-panel px-2 py-1.5 text-xs">
          <span className="font-bold text-accent">使用中：{chain?.name}</span>
          <Button
            size="small"
            type="link"
            danger
            className="!p-0"
            onClick={() => {
              onDeactivate()
              setOpen(false)
            }}
          >
            退出链路
          </Button>
        </div>
      )}
      <div className="max-h-72 space-y-1 overflow-y-auto">
        {(data?.templates ?? []).map((t: ChainTemplateRow) => (
          <div
            key={t.name}
            className={`rounded-md border p-2 ${activeName === t.name ? 'border-[color:var(--plan)]' : 'border-border'}`}
          >
            <div className="flex items-center gap-1.5">
              <span className="text-sm font-bold text-text">{t.name}</span>
              {t.subject && (
                <Tag className="!mr-0" color="blue">
                  {t.subject}
                </Tag>
              )}
              {t.source === 'user' && <Tag className="!mr-0">用户</Tag>}
              {activeName === t.name && <CheckOutlined className="text-[color:var(--plan)]" />}
              <div className="flex-1" />
              <span className="text-xs text-dim">{t.steps} 步</span>
            </div>
            <div className="mt-1 flex items-center justify-between gap-2">
              {t.error ? (
                <span className="text-xs text-red-500">{t.error}</span>
              ) : (
                <span className="text-xs text-dim">按环节流程引导教学，对话保留，随时可退出</span>
              )}
              {!t.error && activeName !== t.name && (
                <Button
                  size="small"
                  type="primary"
                  ghost
                  className="shrink-0 !text-xs"
                  onClick={() => {
                    onActivate(t.name)
                    setOpen(false)
                  }}
                >
                  使用
                </Button>
              )}
            </div>
          </div>
        ))}
      </div>
      <div className="pt-1 text-[11px] text-dim">
        链路是软环节：对话上下文保留；可回复「退出链路」随时回到自由模式（工具全部可用）
      </div>
    </div>
  )

  return (
    <Popover trigger="click" open={open} onOpenChange={setOpen} content={content} title="教学链路">
      <button
        aria-label="教学链路"
        className={`flex h-7 items-center gap-1 rounded-md border border-border bg-control px-2 text-xs transition-colors hover:border-accent ${
          activeName ? 'text-[color:var(--plan)]' : 'text-dim'
        }`}
      >
        <LinkOutlined />
        <span>{activeName ? (chain?.name ?? '链路') : '链路'}</span>
        <DownOutlined className="text-[10px]" />
      </button>
    </Popover>
  )
}
