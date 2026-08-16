import { useState } from 'react'
import { Button, Drawer, Input, List, Space, Typography, message } from 'antd'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { downloadSessionExport, endpoints } from '../api/endpoints'
import type { SessionSummary } from '../api/endpoints'
import { useChatStore } from '../store/chat'
import { useUIStore } from '../store/ui'

/** 会话面板（v2.16 阶段 2）：保存/加载/删除/导出。 */
export function SessionsPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient()
  const { data } = useQuery({ queryKey: ['sessions'], queryFn: endpoints.sessions, enabled: open })
  const [title, setTitle] = useState('')
  const resetChat = useChatStore((s) => s.reset)
  const setStyle = useUIStore((s) => s.setStyle)
  const setPhase = useUIStore((s) => s.setPhase)

  const save = async () => {
    try {
      await endpoints.saveSession(title)
      message.success('会话已保存')
      setTitle('')
      qc.invalidateQueries({ queryKey: ['sessions'] })
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const load = async (sid: string) => {
    try {
      const d = await endpoints.loadSession(sid)
      if (!d.ok) throw new Error('加载失败')
      resetChat()
      setStyle(d.style)
      setPhase(d.phase === 'execute' ? 'execute' : 'plan')
      // 重新拉历史渲染
      qc.invalidateQueries({ queryKey: ['history'] })
      onClose()
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const remove = async (sid: string) => {
    try {
      await endpoints.deleteSession(sid)
      qc.invalidateQueries({ queryKey: ['sessions'] })
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const exportOne = async (sid: string) => {
    try {
      await downloadSessionExport(sid)
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const sessions: SessionSummary[] = data?.sessions ?? []

  return (
    <Drawer title="会话记录" width={420} open={open} onClose={onClose}>
      <Space.Compact className="w-full">
        <Input
          placeholder="会话标题（可选，留空自动取首条消息）"
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          onPressEnter={() => void save()}
        />
        <Button type="primary" onClick={() => void save()}>
          保存当前会话
        </Button>
      </Space.Compact>
      <List
        className="mt-3"
        dataSource={sessions}
        locale={{ emptyText: '暂无会话' }}
        renderItem={(s) => (
          <List.Item
            actions={[
              <Button key="l" type="link" size="small" onClick={() => void load(s.id)}>
                加载
              </Button>,
              <Button key="e" type="link" size="small" onClick={() => void exportOne(s.id)}>
                导出
              </Button>,
              <Button key="d" type="link" size="small" danger onClick={() => void remove(s.id)}>
                删除
              </Button>,
            ]}
          >
            <div className="flex flex-col">
              <Typography.Text ellipsis className="max-w-[220px]">
                {s.title || '未命名会话'}
              </Typography.Text>
              <Typography.Text type="secondary" className="text-[11px]">
                {s.style} · {s.created_at?.slice(0, 16).replace('T', ' ')} · {s.message_count} 条
              </Typography.Text>
            </div>
          </List.Item>
        )}
      />
    </Drawer>
  )
}
