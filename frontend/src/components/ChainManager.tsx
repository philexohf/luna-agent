import { useRef, useState } from 'react'
import { Alert, Button, Card, Collapse, Input, Popconfirm, Space, Table, Tag, Typography, message } from 'antd'
import { CheckOutlined, CopyOutlined, DeleteOutlined, FileAddOutlined } from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { endpoints } from '../api/endpoints'
import type { ChainPreview, ChainTemplateRow } from '../api/endpoints'

/** 教学链路管理（v2.16，/admin）：模板库（内置+用户）+ YAML 导入（校验 → 强制完整预览 → 确认落盘）。 */
export function ChainManager() {
  const qc = useQueryClient()
  const { data: settings } = useQuery({ queryKey: ['settings'], queryFn: endpoints.settings })
  const { data } = useQuery({ queryKey: ['chainTemplates'], queryFn: endpoints.chainTemplates })
  const isAdmin = settings?.auth.privileged ?? settings?.auth.is_admin ?? false

  const [name, setName] = useState('')
  const [yaml, setYaml] = useState('')
  const [preview, setPreview] = useState<ChainPreview | null>(null)
  const [meta, setMeta] = useState<{ exists: boolean; conflict_builtin: boolean } | null>(null)
  const [error, setError] = useState('')
  const fileRef = useRef<HTMLInputElement>(null)

  const resetPreview = () => {
    setPreview(null)
    setMeta(null)
    setError('')
  }

  const doPreview = async () => {
    resetPreview()
    if (!name.trim() || !yaml.trim()) {
      setError('请填写模板名与链路表 YAML')
      return
    }
    try {
      const r = await endpoints.chainImportPreview(name.trim(), yaml)
      if (r.ok && r.preview) {
        setPreview(r.preview)
        setMeta({ exists: r.exists ?? false, conflict_builtin: r.conflict_builtin ?? false })
      } else {
        setError(r.error ?? '校验失败')
      }
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const doConfirm = async () => {
    try {
      const r = await endpoints.chainImportConfirm(name.trim(), yaml)
      if (r.ok) {
        message.success(`链路「${r.name}」已导入`)
        resetPreview()
        qc.invalidateQueries({ queryKey: ['chainTemplates'] })
      } else {
        message.error(r.error ?? '导入失败')
      }
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const copyTemplate = async (n: string) => {
    try {
      const r = await endpoints.chainTemplateRaw(n)
      if (r.ok) {
        setName(n)
        setYaml(r.yaml)
        resetPreview()
        message.info('模板已填入导入区，可修改名称/内容后确认导入')
      } else {
        message.error(r.error ?? '读取失败')
      }
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const pickFile = () => {
    const f = fileRef.current?.files?.[0]
    if (!f) return
    const reader = new FileReader()
    reader.onload = () => {
      setYaml(String(reader.result ?? ''))
      if (!name.trim()) setName(f.name.replace(/\.ya?ml$/i, '').replace(/[^a-zA-Z0-9_-]/g, '-'))
      resetPreview()
    }
    reader.readAsText(f)
    if (fileRef.current) fileRef.current.value = ''
  }

  const rows = data?.templates ?? []

  return (
    <Card title="教学链路管理" size="small">
      <Table<ChainTemplateRow>
        size="small"
        rowKey="name"
        dataSource={rows}
        pagination={false}
        columns={[
          {
            title: '模板',
            dataIndex: 'name',
            ellipsis: true,
            render: (v: string, r) => (
              <Space size={4}>
                <Typography.Text strong type={r.error ? 'danger' : undefined}>
                  {v}
                </Typography.Text>
                <Tag color={r.source === 'builtin' ? 'geekblue' : 'purple'}>
                  {r.source === 'builtin' ? '内置' : '用户'}
                </Tag>
                {!!r.issues?.length && (
                  <Tag color="red" title={r.issues.join('\n')}>
                    规则 ×{r.issues.length}
                  </Tag>
                )}
              </Space>
            ),
          },
          { title: 'id', dataIndex: 'id', width: 130, ellipsis: true, render: (v) => v ?? '—' },
          { title: '科目', dataIndex: 'subject', width: 90, ellipsis: true, render: (v) => v ?? '—' },
          { title: '步数', dataIndex: 'steps', width: 60, render: (v, r) => (r.error ? '—' : v) },
          {
            title: '操作',
            width: 180,
            render: (_v, r) => (
              <Space size={4}>
                <Button
                  size="small"
                  icon={<CopyOutlined />}
                  disabled={!!r.error}
                  onClick={() => void copyTemplate(r.name)}
                >
                  复制 YAML
                </Button>
                {isAdmin && r.source === 'user' && (
                  <Popconfirm
                    title={`删除用户链路「${r.name}」？`}
                    onConfirm={() =>
                      void (async () => {
                        await endpoints.chainDelete(r.name)
                        qc.invalidateQueries({ queryKey: ['chainTemplates'] })
                      })()
                    }
                  >
                    <Button size="small" danger icon={<DeleteOutlined />} aria-label={`删除 ${r.name}`} />
                  </Popconfirm>
                )}
              </Space>
            ),
          },
        ]}
      />
      {rows.some((t) => t.error || t.issues?.length) && (
        <Alert
          className="mt-2"
          type="warning"
          showIcon
          message="标记说明：红色名字 = 解析失败（不会被激活）；「规则 ×n」= 违反教学规则 R1~R4（鼠标悬停看详情）——导入同内容会被拒绝，存量需改 YAML 后重新导入。"
        />
      )}

      <div className="mt-4 border-t border-border pt-3">
        <Typography.Text strong>导入新链路（粘贴 YAML 或选择文件）</Typography.Text>
        {!isAdmin && (
          <Alert className="mt-2" type="info" showIcon message="当前账号无导入/删除权限：可查看与复制模板。" />
        )}
        <div className="mt-2">
          <Input
            value={name}
            onChange={(e) => {
              setName(e.target.value)
              resetPreview()
            }}
            placeholder="模板名（字母/数字/_/-，与 id 一致）"
            disabled={!isAdmin}
          />
        </div>
        <Input.TextArea
          className="mt-2 font-mono text-xs"
          value={yaml}
          onChange={(e) => {
            setYaml(e.target.value)
            resetPreview()
          }}
          rows={8}
          disabled={!isAdmin}
          placeholder={'id: my-lesson\nname: 我的课\nsubject: 通用\nentry: s1\nsteps:\n  - id: s1\n    step: explain\n    tools: [read]\n    prompt: |-\n      讲解本节。\n    exit: true'}
        />
        <Space className="mt-2">
          <Button icon={<FileAddOutlined />} onClick={pickFile} disabled={!isAdmin}>
            选择 YAML 文件
          </Button>
          <input ref={fileRef} type="file" accept=".yaml,.yml" className="hidden" onChange={pickFile} />
          <Button type="primary" icon={<CheckOutlined />} onClick={() => void doPreview()} disabled={!isAdmin}>
            校验并预览
          </Button>
        </Space>
      </div>

      {error && <Alert className="mt-2" type="error" showIcon message={error} />}

      {preview && meta && (
        <div className="mt-3">
          {meta.conflict_builtin && (
            <Alert className="mb-2" type="error" showIcon message={`与内置模板同名「${name.trim()}」，内置只读——请换一个名称。`} />
          )}
          {!meta.conflict_builtin && meta.exists && (
            <Alert className="mb-2" type="warning" showIcon message={`用户链路「${name.trim()}」已存在，确认导入将覆盖。`} />
          )}
          {preview.missing_tools.length > 0 && (
            <Alert
              className="mb-2"
              type="warning"
              showIcon
              message={`声明了未注册工具: ${preview.missing_tools.join('、')}——这些步骤将拿不到对应工具。`}
            />
          )}
          {preview.issues.length > 0 && (
            <Alert
              className="mb-2"
              type="error"
              showIcon
              message="违反教学规则，确认导入会被拒绝（改完 YAML 再导入）："
              description={
                <ul className="m-0 pl-4">
                  {preview.issues.map((i) => (
                    <li key={i}>{i}</li>
                  ))}
                </ul>
              }
            />
          )}
          {preview.warnings.length > 0 && (
            <Alert className="mb-2" type="info" showIcon message={preview.warnings.join('；')} />
          )}
          <Typography.Text type="secondary" className="text-xs">
            生效预览：{preview.name}（{preview.subject ?? '通用'}）· 入口 {preview.entry} · 共 {preview.steps.length} 步
          </Typography.Text>
          <Collapse
            className="mt-2"
            size="small"
            items={preview.steps.map((s) => ({
              key: s.id,
              label: (
                <Space size={4}>
                  <Typography.Text strong>{s.id}</Typography.Text>
                  <Tag>{s.step}</Tag>
                  {s.complete_on && <Tag color="blue">完成: {s.complete_on}</Tag>}
                  {s.timeout_s != null && <Tag color="orange">超时: {s.timeout_s}s</Tag>}
                  {s.delay_s != null && <Tag color="purple">停顿: {s.delay_s}s</Tag>}
                  {s.loop > 1 && <Tag color="cyan">循环 ×{s.loop}</Tag>}
                  {s.exit && <Tag color="green">exit</Tag>}
                </Space>
              ),
              children: (
                <div className="space-y-1 text-xs">
                  {s.tools && s.tools.length > 0 && <div>工具白名单: {s.tools.join('、')}</div>}
                  {s.prompt && <pre className="whitespace-pre-wrap">{s.prompt}</pre>}
                  {s.on_outcome && (
                    <div>
                      on_outcome: {Object.entries(s.on_outcome).map(([k, v]) => `${k}→${v}`).join(' · ')}
                    </div>
                  )}
                  <div className="text-dim">
                    next: {s.next ?? '—'} · on_fail: {s.on_fail ?? '—'} · on_timeout: {s.on_timeout ?? '—'}
                  </div>
                </div>
              ),
            }))}
          />
          <Button
            className="mt-2"
            type="primary"
            onClick={() => void doConfirm()}
            disabled={meta.conflict_builtin || preview.issues.length > 0}
          >
            {meta.exists ? '确认导入（覆盖）' : '确认导入'}
          </Button>
        </div>
      )}
    </Card>
  )
}
