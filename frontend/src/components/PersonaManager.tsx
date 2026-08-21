import { useState } from 'react'
import { Button, List, Typography, message } from 'antd'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { endpoints } from '../api/endpoints'
import type { Persona } from '../api/types'

/** 导师模板管理（v2.24 从设置面板移至管理后台）：自定义模板导入 + 全部导师导出。
 *  导入仅管理员（后端门控）；列表展示全部导师（官方 + 导入的自定义）。 */
export function PersonaManager() {
  const qc = useQueryClient()
  const [importText, setImportText] = useState('')
  const { data } = useQuery({ queryKey: ['personas'], queryFn: endpoints.personas })

  const doImport = async () => {
    const text = importText.trim()
    if (!text) {
      message.warning('请粘贴 JSON 模板或 persona md 全文')
      return
    }
    try {
      const d = await endpoints.personasImport(text.startsWith('{') ? { json_template: text } : { markdown: text })
      if (!d.ok) throw new Error(d.error || '导入失败')
      message.success(`已导入「${d.name}」（${d.subject || '通用'}）`)
      setImportText('')
      qc.invalidateQueries({ queryKey: ['personas'] })
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const doExport = async (pid: string) => {
    try {
      const d = await endpoints.personaExport(pid)
      if (!d.ok || !d.markdown) throw new Error(d.error || '导出失败')
      const blob = new Blob([d.markdown], { type: 'text/markdown' })
      const a = document.createElement('a')
      a.href = URL.createObjectURL(blob)
      a.download = `${pid}.md`
      a.click()
      URL.revokeObjectURL(a.href)
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  return (
    <section className="space-y-3">
      <Typography.Title level={5}>导师模板（自定义导师）</Typography.Title>
      <InputTextAreaValue value={importText} onChange={setImportText} />
      <Button type="primary" onClick={() => void doImport()}>
        导入导师
      </Button>
      <List
        size="small"
        dataSource={data?.personas ?? []}
        locale={{ emptyText: '暂无导师模板' }}
        renderItem={(p: Persona) => (
          <List.Item
            actions={[
              <Button key="e" type="link" size="small" onClick={() => void doExport(p.id)}>
                导出
              </Button>,
            ]}
          >
            {p.name}【{p.subject} · {p.role}】
          </List.Item>
        )}
      />
    </section>
  )
}

/** 独立 TextArea 组件：避免在 JSX 中直接内联（保持与 SettingsPanel 一致的实现细节）。 */
function InputTextAreaValue({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return (
    <textarea
      rows={5}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      placeholder='JSON 示例：{"id":"historian","name":"史官","role":"导师","tagline":"通晓古今","subject":"历史","skills":[],"tools":[],"body":"人格正文..."}'
      className="w-full rounded-md border border-border bg-panel p-3 font-mono text-xs text-text"
      aria-label="导师模板内容"
    />
  )
}
