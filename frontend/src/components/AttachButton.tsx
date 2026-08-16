import { useRef } from 'react'
import { Button, Popover, Tag, Tooltip, message } from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import { uploadFile } from '../api/endpoints'

const ATTACH_MAX = 3

export interface AttachmentChip {
  file_id: string
  name: string
}

/** 附件上传（v2.16 阶段 2）：多选/上限 3/随消息发送注入。 */
export function AttachButton({
  chips,
  setChips,
}: {
  chips: AttachmentChip[]
  setChips: (c: AttachmentChip[]) => void
}) {
  const inputRef = useRef<HTMLInputElement>(null)

  const onPick = async (files: FileList | null) => {
    if (!files || !files.length) return
    if (chips.length + files.length > ATTACH_MAX) {
      message.warning(`单条消息最多 ${ATTACH_MAX} 个附件`)
      return
    }
    for (const file of Array.from(files)) {
      try {
        const d = await uploadFile(file)
        if (d.ok && d.file_id) {
          setChips([...chips, { file_id: d.file_id, name: d.name || file.name }])
        } else {
          message.error(`${file.name} 上传失败: ${d.error || '未知错误'}`)
        }
      } catch (e) {
        message.error(`${file.name} 上传失败: ${(e as Error).message}`)
      }
    }
    if (inputRef.current) inputRef.current.value = ''
  }

  return (
    <Popover
      content={
        <div className="flex max-w-[260px] flex-wrap gap-1">
          {chips.map((c) => (
            <Tag
              key={c.file_id}
              closable
              onClose={() => setChips(chips.filter((x) => x.file_id !== c.file_id))}
            >
              📎 {c.name}
            </Tag>
          ))}
          {!chips.length && <span className="text-xs text-dim">尚未选择附件</span>}
        </div>
      }
      title="附件（随下条消息注入，最多 3 个）"
    >
      <Tooltip title="上传附件（PDF/MD/PY/TXT 等）">
        <Button
          icon={<PlusOutlined />}
          onClick={() => inputRef.current?.click()}
          aria-label="上传附件"
        />
      </Tooltip>
      <input
        ref={inputRef}
        type="file"
        multiple
        hidden
        accept=".pdf,.md,.py,.txt,.json,.yaml,.yml,.csv,.log"
        onChange={(e) => void onPick(e.target.files)}
      />
    </Popover>
  )
}
