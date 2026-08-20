import { Button, List, Popconfirm, Typography } from 'antd'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { endpoints, type UploadRow } from '../api/endpoints'

/** 附件管理（v2.18 从设置面板移至管理后台）：上传的附件清单 + 删除。 */
export function UploadManager() {
  const qc = useQueryClient()
  const { data } = useQuery({ queryKey: ['uploads'], queryFn: endpoints.uploads })
  return (
    <section className="space-y-2">
      <Typography.Title level={5}>上传附件</Typography.Title>
      <List
        size="small"
        dataSource={data?.uploads ?? []}
        locale={{ emptyText: '暂无附件' }}
        renderItem={(u: UploadRow) => (
          <List.Item
            actions={[
              <Popconfirm
                key="d"
                title="删除此附件？"
                onConfirm={() => {
                  void endpoints.deleteUpload(u.file_id).then(() => qc.invalidateQueries({ queryKey: ['uploads'] }))
                }}
              >
                <Button type="link" size="small" danger>
                  删除
                </Button>
              </Popconfirm>,
            ]}
          >
            {u.name}（{Math.round((u.size || 0) / 1024)}KB）
          </List.Item>
        )}
      />
    </section>
  )
}
