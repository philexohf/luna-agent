import { useState } from 'react'
import { Button, Card, Input, Popover, Space, Table, Tag, Typography, message } from 'antd'
import { FolderOpenOutlined } from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { endpoints } from '../api/endpoints'
import type { AuditItem } from '../api/endpoints'

/** 审计视图（v2.16 阶段 2，/admin）：工具/veto/审批/错误轨迹。
 *  v2.24 修复字段映射（created_at/summary）+ outcome 标记 + detail 详情查看。 */

const outcomeColor = (o?: string) => {
  if (o === 'veto') return 'orange'
  if (o === 'failed') return 'red'
  return 'green'
}

export function AuditView() {
  const qc = useQueryClient()
  const [days, setDays] = useState(7)
  const { data } = useQuery({ queryKey: ['audit', days], queryFn: () => endpoints.audit(days) })

  return (
    <Card title="安全审计轨迹" extra={
      <Space>
        <Input
          size="small"
          style={{ width: 110 }}
          type="number"
          value={days}
          onChange={(e) => setDays(Math.max(1, Math.min(90, Number(e.target.value) || 7)))}
          addonAfter="天"
        />
        <Button size="small" onClick={() => qc.invalidateQueries({ queryKey: ['audit'] })}>
          刷新
        </Button>
      </Space>
    }>
      <Table<AuditItem>
        size="small"
        rowKey={(_r, i) => `${i}`}
        dataSource={data?.items ?? []}
        pagination={{ pageSize: 15 }}
        columns={[
          { title: '时间', dataIndex: 'created_at', width: 170, render: (v) => (v || '').toString().slice(0, 19) },
          { title: '类型', dataIndex: 'event_type', width: 130, render: (v) => <Tag>{v}</Tag> },
          {
            title: '摘要',
            dataIndex: 'summary',
            ellipsis: true,
            render: (v: string, r: AuditItem) => (
              <Space size={4}>
                <span>{v || '—'}</span>
                {r.outcome && <Tag color={outcomeColor(r.outcome)} className="!mr-0">{r.outcome}</Tag>}
                {r.detail && Object.keys(r.detail).length > 0 && (
                  <Popover
                    title="审计详情"
                    content={
                      <pre className="max-w-md whitespace-pre-wrap font-mono text-xs">{JSON.stringify(r.detail, null, 1)}</pre>
                    }
                  >
                    <Button size="small" type="link" className="!p-0">
                      详情
                    </Button>
                  </Popover>
                )}
              </Space>
            ),
          },
        ]}
      />
    </Card>
  )
}

/** 项目切换（v2.16 阶段 2）：路径 + 原生文件夹选择器。 */
export function ProjectSwitcher() {
  const qc = useQueryClient()
  const { data: info } = useQuery({ queryKey: ['info'], queryFn: endpoints.info })
  const [path, setPath] = useState('')

  const browse = async () => {
    try {
      const d = await endpoints.browseFolder()
      if (d.ok && d.path) setPath(d.path)
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const apply = async () => {
    if (!path.trim()) {
      message.warning('请输入项目路径')
      return
    }
    try {
      await endpoints.setProject(path.trim())
      message.success('项目已切换')
      setPath('')
      qc.invalidateQueries({ queryKey: ['info'] })
      qc.invalidateQueries({ queryKey: ['history'] })
      qc.invalidateQueries({ queryKey: ['sessions'] })
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  return (
    <Card title="教学项目" size="small">
      <Typography.Text type="secondary" className="text-xs">
        当前: {info?.project_root}
      </Typography.Text>
      <Space.Compact className="mt-2 w-full">
        <Input value={path} onChange={(e) => setPath(e.target.value)} placeholder="项目路径" />
        <Button icon={<FolderOpenOutlined />} onClick={() => void browse()} />
        <Button type="primary" onClick={() => void apply()}>
          切换
        </Button>
      </Space.Compact>
    </Card>
  )
}
