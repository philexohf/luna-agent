import { useRef } from 'react'
import { Button, Tooltip, message } from 'antd'
import { PlusOutlined } from '@ant-design/icons'
import { uploadFile } from '../api/endpoints'

export const ATTACH_MAX = 3

export interface AttachmentChip {
  file_id: string
  name: string
  file?: File
}

export const IMAGE_EXT_RE = /\.(png|jpe?g|webp|gif)$/i

export function isImageChip(chip: AttachmentChip): boolean {
  return IMAGE_EXT_RE.test(chip.name)
}

/** 附件上传（v2.16 阶段 2）：多选/上限 3/随消息发送注入。
 *  + 按钮只负责打开文件选择；已选附件在输入栏上方的小条展示（LearnPage 渲染）。 */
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
          setChips([...chips, { file_id: d.file_id, name: d.name || file.name, file }])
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
    <Tooltip title={`上传附件（最多${ATTACH_MAX}个）`}>
      <span className="inline-flex">
        <Button icon={<PlusOutlined />} onClick={() => inputRef.current?.click()} aria-label="上传附件" />
        <input
          ref={inputRef}
          type="file"
          multiple
          hidden
          accept=".pdf,.md,.py,.txt,.json,.yaml,.yml,.csv,.log,.png,.jpg,.jpeg,.webp,.gif"
          onChange={(e) => void onPick(e.target.files)}
        />
      </span>
    </Tooltip>
  )
}
