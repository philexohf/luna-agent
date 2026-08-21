import { useState } from 'react'
import { Button, Checkbox, List, Popconfirm, Typography, message } from 'antd'
import { DeleteOutlined } from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { endpoints, type UploadRow } from '../api/endpoints'

/** 附件管理（v2.18 从设置面板移至管理后台；v2.24 批量删除）：
 *  附件清单 + 单个删除 + 勾选批量删除（附件多了逐个删不完）。 */
export function UploadManager() {
  const qc = useQueryClient()
  const [selected, setSelected] = useState<string[]>([])
  const { data } = useQuery({ queryKey: ['uploads'], queryFn: endpoints.uploads })
  const rows = data?.uploads ?? []
  const allChecked = rows.length > 0 && selected.length === rows.length

  const refresh = () => qc.invalidateQueries({ queryKey: ['uploads'] })

  const removeOne = (file_id: string) => {
    void endpoints.deleteUpload(file_id).then(() => {
      setSelected((s) => s.filter((id) => id !== file_id))
      refresh()
    })
  }

  const removeMany = () => {
    if (!selected.length) return
    void endpoints.batchDeleteUploads(selected).then((r) => {
      if (r.ok) {
        const failed = r.failed?.length ?? 0
        message.success(`已删除 ${r.deleted ?? 0} 个附件${failed ? `（${failed} 个失败）` : ''}`)
        setSelected([])
      } else {
        message.error((r as { error?: string }).error || '批量删除失败')
      }
      refresh()
    })
  }

  const toggleAll = (checked: boolean) => setSelected(checked ? rows.map((u) => u.file_id) : [])

  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between">
        <Typography.Title level={5} className="!mb-0">
          上传附件
        </Typography.Title>
        <div className="flex items-center gap-2">
          <Checkbox checked={allChecked} indeterminate={selected.length > 0 && !allChecked} onChange={(e) => toggleAll(e.target.checked)}>
            全选
          </Checkbox>
          <Popconfirm
            title={`删除选中的 ${selected.length} 个附件？`}
            disabled={!selected.length}
            onConfirm={removeMany}
          >
            <Button size="small" danger icon={<DeleteOutlined />} disabled={!selected.length}>
              批量删除{selected.length ? `（${selected.length}）` : ''}
            </Button>
          </Popconfirm>
        </div>
      </div>
      <List
        size="small"
        dataSource={rows}
        locale={{ emptyText: '暂无附件' }}
        renderItem={(u: UploadRow) => (
          <List.Item
            actions={[
              <Popconfirm
                key="d"
                title="删除此附件？"
                onConfirm={() => removeOne(u.file_id)}
              >
                <Button type="link" size="small" danger>
                  删除
                </Button>
              </Popconfirm>,
            ]}
          >
            <div className="flex min-w-0 items-center gap-2">
              <Checkbox
                checked={selected.includes(u.file_id)}
                onChange={(e) =>
                  setSelected((s) => (e.target.checked ? [...s, u.file_id] : s.filter((id) => id !== u.file_id)))
                }
              />
              <span className="truncate">{u.name}（{Math.round((u.size || 0) / 1024)}KB）</span>
            </div>
          </List.Item>
        )}
      />
    </section>
  )
}
