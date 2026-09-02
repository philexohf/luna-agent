import { useEffect, useState } from 'react'
import { Button, Popover, Select, message } from 'antd'
import { DownOutlined } from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { endpoints } from '../api/endpoints'
import { providerDisplayName } from '../lib/providers'

/** 模型快速切换（v2.16 阶段 2）：provider 目录 + 多模型 provider 子模型。 */
export function ModelMenu() {
  const qc = useQueryClient()
  const { data: settings } = useQuery({ queryKey: ['settings'], queryFn: endpoints.settings })
  const { data: info } = useQuery({ queryKey: ['info'], queryFn: endpoints.info })
  const [open, setOpen] = useState(false)
  const [provider, setProvider] = useState('')
  const [model, setModel] = useState<string | undefined>(undefined)

  useEffect(() => {
    if (settings) {
      setProvider(settings.llm.provider)
      setModel(settings.llm.model || undefined)
    }
  }, [settings])

  const providers = settings?.llm.providers ?? []
  const current = providers.find((p) => p.id === provider)

  const apply = async () => {
    try {
      const d = await endpoints.setModel({ provider: provider || undefined, model: model || undefined })
      message.success(`已切换: ${d.provider} / ${d.model}`)
      setOpen(false)
      qc.invalidateQueries({ queryKey: ['info'] })
      qc.invalidateQueries({ queryKey: ['settings'] })
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  return (
    <Popover
      open={open}
      onOpenChange={setOpen}
      trigger="click"
      content={
        <div className="flex w-[260px] flex-col gap-2">
          <Select
            size="small"
            value={provider}
            onChange={(v) => {
              setProvider(v)
              const p = providers.find((x) => x.id === v)
              setModel(p?.models.length === 1 ? p.models[0].id : undefined)
            }}
            options={providers.map((p) => ({
              value: p.id,
              label: `${providerDisplayName(p.id)}${p.has_api_key ? '' : '（无 Key）'}`,
            }))}
          />
          {/* 模型二级下拉：多模型 provider（deepseek/volcengine/ollama 动态枚举）可选子模型；
              单模型也显示（v2.28 ollama 本地模型：让用户看到当前生效的模型名，而非只剩 provider） */}
          {current && current.models.length >= 1 && (
            <Select
              size="small"
              value={model ?? (current.models.length === 1 ? current.models[0].id : undefined)}
              onChange={setModel}
              options={current.models.map((m) => ({ value: m.id, label: m.label }))}
            />
          )}
          <Button size="small" type="primary" onClick={() => void apply()}>
            应用（保留对话）
          </Button>
        </div>
      }
    >
      <span
        className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-border bg-control px-2.5 py-1 text-xs text-text hover:border-accent"
        title={`点击切换模型（当前 ${settings?.llm.provider ?? ''} / ${info?.model ?? ''}）；API Key 在设置面板`}
      >
        <span className={`h-1.5 w-1.5 rounded-full ${info?.has_api_key ? 'bg-emerald-400' : 'bg-[#c06a9f]'}`} />
        模型: {providerDisplayName(settings?.llm.provider ?? '')} <DownOutlined className="text-[10px]" />
      </span>
    </Popover>
  )
}
