import { Drawer, Table, Tag, Typography } from 'antd'
import { useQuery } from '@tanstack/react-query'
import { endpoints } from '../api/endpoints'

/** 状态色板（v2.16）：沿用项目既有配色——规划黄 / 执行绿 / 待确认橙 / 空闲灰。
 *  /api/state 返回小写枚举（planning/executing/idle/pending_confirm），查表前归一。 */
const STATE_COLORS: Record<string, string> = {
  idle: '#8b93a7',
  planning: '#ffb454',
  executing: '#2ecc71',
  pending_confirm: '#f39c12',
}

export function stateColor(s: string): string {
  return STATE_COLORS[(s || '').toLowerCase()] || '#8b93a7'
}

function StateTag({ state }: { state: string }) {
  return (
    <Tag
      className="font-mono"
      style={{ color: stateColor(state), borderColor: `${stateColor(state)}55`, background: `${stateColor(state)}14` }}
    >
      {state}
    </Tag>
  )
}

/** 状态机流转面板（v2.16 阶段 2）：当前状态 + 流转历史，每状态独立配色。 */
export function StatePanel({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { data } = useQuery({
    queryKey: ['state'],
    queryFn: endpoints.state,
    enabled: open,
    refetchOnMount: 'always',
    staleTime: 0,
  })

  return (
    <Drawer title="状态机流转" width={480} open={open} onClose={onClose}>
      <Typography.Text>
        当前状态:{' '}
        {data?.current ? (
          <StateTag state={data.current} />
        ) : (
          <Typography.Text type="secondary">…</Typography.Text>
        )}
      </Typography.Text>
      <Table
        className="mt-3"
        size="small"
        rowKey={(_r, i) => `${i}`}
        dataSource={data?.history ?? []}
        pagination={{ pageSize: 20 }}
        columns={[
          {
            title: '从',
            dataIndex: 'from',
            width: 150,
            render: (v: string) => <StateTag state={v} />,
          },
          {
            title: '到',
            dataIndex: 'to',
            width: 150,
            render: (v: string) => <StateTag state={v} />,
          },
          { title: '原因', dataIndex: 'reason', ellipsis: true },
        ]}
      />
    </Drawer>
  )
}
