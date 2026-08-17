import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Button, ColorPicker, Divider, Drawer, Input, InputNumber, List, Popconfirm, Select, Slider, Space, Typography, message } from 'antd'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { endpoints } from '../api/endpoints'
import type { UploadRow } from '../api/endpoints'
import { useAuthStore } from '../store/auth'
import { useUIStore } from '../store/ui'
import { THEMES, themeLabel, BG_IMAGES } from '../lib/theme'
import { providerDisplayName } from '../lib/providers'

/** 设置面板（v2.16 阶段 2）：模型/API Key/外观/导师模板/附件/关于——AntD 区。 */
export function SettingsPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { username, setSession } = useAuthStore()
  const theme = useUIStore((s) => s.theme)
  const setTheme = useUIStore((s) => s.setTheme)
  const bg = useUIStore((s) => s.bg)
  const setBg = useUIStore((s) => s.setBg)

  const { data: settings } = useQuery({ queryKey: ['settings'], queryFn: endpoints.settings, enabled: open })
  const { data: uploads } = useQuery({ queryKey: ['uploads'], queryFn: endpoints.uploads, enabled: open })
  const { data: personas } = useQuery({ queryKey: ['personas'], queryFn: endpoints.personas, enabled: open })
  const { data: usersData } = useQuery({
    queryKey: ['users'],
    queryFn: endpoints.users,
    enabled: open && !!settings?.auth.is_admin,
  })

  // 模型表单
  const [provider, setProvider] = useState('')
  const [model, setModel] = useState('')
  const [baseUrl, setBaseUrl] = useState('')
  const [contextTokens, setContextTokens] = useState<number | null>(null)
  useEffect(() => {
    if (settings) {
      setProvider(settings.llm.provider)
      setModel(settings.llm.model)
      setBaseUrl(settings.llm.base_url)
      setContextTokens(settings.llm.context_tokens)
    }
  }, [settings])

  // API Key
  const [apiKey, setApiKey] = useState('')

  // 导师导入
  const [importText, setImportText] = useState('')

  // 学员管理
  const [newUser, setNewUser] = useState({ username: '', password: '' })
  const [adminSetup, setAdminSetup] = useState({ username: '', password: '' })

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

  const doCreateUser = async () => {
    if (!newUser.username || newUser.password.length < 6) {
      message.warning('用户名必填，密码至少 6 位')
      return
    }
    try {
      const d = await endpoints.createUser(newUser.username, newUser.password)
      message.success(`学员 ${d.username} 已创建`)
      setNewUser({ username: '', password: '' })
      qc.invalidateQueries({ queryKey: ['users'] })
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const doResetPassword = async (u: string) => {
    const pw = prompt(`为学员 ${u} 设置新密码（至少 6 位）:`)
    if (!pw) return
    try {
      await endpoints.resetUserPassword(u, pw)
      message.success(`学员 ${u} 密码已重置`)
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const doDeleteUser = async (u: string) => {
    const keep = confirm(`删除学员 ${u}？\n确定 = 仅删账号（档案保留，同名重建恢复学情）\n取消 = 不删除`)
    if (!keep) return
    const purge = confirm(`是否连同学情档案彻底清除？\n确定 = 账号+档案都删（不可恢复）\n取消 = 仅删账号`)
    try {
      const d = await endpoints.deleteUser(u, purge)
      message.success(`学员 ${u} 已删除${d.purged_files?.removed ? `（清除档案 ${d.purged_files.removed} 个文件）` : ''}`)
      qc.invalidateQueries({ queryKey: ['users'] })
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const doAdminSetup = async () => {
    try {
      const d = await endpoints.register(adminSetup.username, adminSetup.password)
      if (!d.ok) throw new Error((d as { error?: string }).error || '创建失败')
      const login = await endpoints.login(adminSetup.username, adminSetup.password)
      if (login.ok && login.token) {
        setSession(login.token, login.username || adminSetup.username)
        window.location.reload()
      }
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  const providers = settings?.llm.providers ?? []

  /** 模型 + API Key 一起应用（v2.16：设置集中，一次保存） */
  const saveAll = async () => {
    try {
      if (apiKey.trim()) await endpoints.setKey(apiKey.trim())
      const d = await endpoints.setModel({
        provider: provider || undefined,
        model: model || undefined,
        base_url: baseUrl || undefined,
        context_tokens: contextTokens ?? undefined,
      })
      setApiKey('')
      message.success(`已应用: ${providerDisplayName(d.provider)} / ${d.model}`)
      qc.invalidateQueries({ queryKey: ['info'] })
      qc.invalidateQueries({ queryKey: ['settings'] })
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  return (
    <Drawer title="设置" width={480} placement="left" open={open} onClose={onClose}>
      {/* 模型与 API Key（v2.16：合并为同一区，一起设置） */}
      <Typography.Title level={5}>模型与 API Key</Typography.Title>
      <Space direction="vertical" className="w-full" size="small">
        <Select
          className="w-full"
          value={provider}
          onChange={setProvider}
          options={providers.map((p) => ({
            value: p.id,
            label: `${providerDisplayName(p.id)}${p.has_api_key ? '（已配置 Key）' : '（无 Key）'}`,
          }))}
        />
        <Select
          className="w-full"
          value={model}
          onChange={setModel}
          options={(providers.find((p) => p.id === provider)?.models ?? []).map((m) => ({
            value: m.id,
            label: m.label,
          }))}
          placeholder="模型（留空 = provider 预设）"
        />
        <Input value={baseUrl} onChange={(e) => setBaseUrl(e.target.value)} placeholder="base_url（可选）" />
        <InputNumber
          className="w-full"
          value={contextTokens}
          onChange={(v) => setContextTokens(v)}
          placeholder="上下文 token 上限（可选）"
        />
        <Input.Password value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="API Key（绑定当前 provider，可选）" />
        <Button type="primary" onClick={saveAll}>
          应用设置
        </Button>
      </Space>

      <Divider />
      <Typography.Title level={5}>外观</Typography.Title>
      <Space direction="vertical" className="w-full" size="small">
        <Select
          className="w-full"
          value={theme}
          onChange={(v) => setTheme(v)}
          options={THEMES.map((t) => ({ value: t, label: themeLabel(t) }))}
        />
        {/* 背景定制（对齐旧版 bgColor/bgImg/bgOpacity）：CSS 变量覆盖层，跨主题持久 */}
        <div className="flex items-center gap-2">
          <Typography.Text type="secondary" className="w-16 flex-none text-xs">
            背景颜色
          </Typography.Text>
          <ColorPicker
            className="flex-1"
            value={bg.color}
            allowClear
            onClear={() => setBg({ ...bg, color: undefined })}
            onChangeComplete={(c) => setBg({ ...bg, color: c.toHexString() })}
          />
        </div>
        <div className="flex items-center gap-2">
          <Typography.Text type="secondary" className="w-16 flex-none text-xs">
            背景图案
          </Typography.Text>
          <Select
            className="flex-1"
            value={bg.img ?? 'none'}
            onChange={(v) => setBg({ ...bg, img: v === 'none' ? undefined : v })}
            options={[{ value: 'none', label: '无图案' }, ...BG_IMAGES.map((n) => ({ value: n, label: `${n}.png` }))]}
          />
        </div>
        <div className="flex items-center gap-2">
          <Typography.Text type="secondary" className="w-16 flex-none text-xs">
            图案透明度
          </Typography.Text>
          <Slider
            className="flex-1"
            min={0}
            max={1}
            step={0.05}
            value={bg.opacity ?? 0.7}
            onChange={(v) => setBg({ ...bg, opacity: v })}
          />
        </div>
        <Typography.Text type="secondary" className="text-xs">
          外观设置保存在本浏览器（localStorage），立即生效。
        </Typography.Text>
      </Space>

      <Divider />
      <Typography.Title level={5}>导师模板（自定义导师）</Typography.Title>
      <Input.TextArea
        rows={5}
        value={importText}
        onChange={(e) => setImportText(e.target.value)}
        placeholder='JSON 示例：{"id":"historian","name":"史官","role":"导师","tagline":"通晓古今","subject":"历史","skills":[],"tools":[],"body":"人格正文..."}'
      />
      <Button className="mt-2" type="primary" onClick={doImport}>
        导入导师
      </Button>
      <List
        size="small"
        dataSource={(personas?.personas ?? []).filter((p) => p.id === 'luna')}
        renderItem={(p) => (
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

      <Divider />
      <Typography.Title level={5}>上传附件</Typography.Title>
      <List
        size="small"
        dataSource={uploads?.uploads ?? []}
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

      <Divider />
      <Typography.Title level={5}>账号设置</Typography.Title>
      {settings?.auth.has_admin === false ? (
        <Space direction="vertical" className="w-full" size="small">
          <Typography.Text type="secondary" className="text-xs">
            首次使用：创建管理员账号（启用多学员）。
          </Typography.Text>
          <Input
            placeholder="管理员用户名"
            value={adminSetup.username}
            onChange={(e) => setAdminSetup((s) => ({ ...s, username: e.target.value }))}
          />
          <Input.Password
            placeholder="密码（至少 6 位）"
            value={adminSetup.password}
            onChange={(e) => setAdminSetup((s) => ({ ...s, password: e.target.value }))}
          />
          <Button type="primary" onClick={doAdminSetup}>
            创建管理员
          </Button>
        </Space>
      ) : (
        <Space direction="vertical" className="w-full" size="small">
          <Typography.Text type="secondary" className="text-xs">
            当前用户：{username || 'default'}（{settings?.auth.is_admin ? '管理员' : '学员'}）
          </Typography.Text>
          {settings?.auth.is_admin && (
            <>
              <Space.Compact className="w-full">
                <Input
                  placeholder="学员用户名"
                  value={newUser.username}
                  onChange={(e) => setNewUser((s) => ({ ...s, username: e.target.value }))}
                />
                <Input.Password
                  placeholder="密码（≥6 位）"
                  value={newUser.password}
                  onChange={(e) => setNewUser((s) => ({ ...s, password: e.target.value }))}
                />
                <Button onClick={doCreateUser}>创建</Button>
              </Space.Compact>
              <List
                size="small"
                dataSource={usersData?.users ?? []}
                locale={{ emptyText: '暂无学员' }}
                renderItem={(u) => (
                  <List.Item
                    actions={
                      u.role === 'admin'
                        ? []
                        : [
                            <Button key="r" type="link" size="small" onClick={() => void doResetPassword(u.username)}>
                              重置密码
                            </Button>,
                            <Button key="d" type="link" size="small" danger onClick={() => void doDeleteUser(u.username)}>
                              删除
                            </Button>,
                          ]
                    }
                  >
                    {u.username}（{u.role === 'admin' ? '管理员' : '学员'}）
                  </List.Item>
                )}
              />
            </>
          )}
          {settings && !settings.auth.enabled && (
            <Typography.Text type="warning" className="text-xs">
              ⚠️ 未启用认证：任何人可访问本服务（本地模式）。在此创建管理员后即启用多学员登录。
            </Typography.Text>
          )}
        </Space>
      )}

      <Divider />
      <Typography.Title level={5}>关于本项目</Typography.Title>
      <Space direction="vertical" size={1}>
        <Typography.Link href="https://github.com/philexohf/luna_agent" target="_blank" rel="noopener">
          GitHub: github.com/philexohf/luna_agent
        </Typography.Link>
        <Typography.Text type="secondary" className="text-xs">
          作者: Zhang Fei
        </Typography.Text>
        <Typography.Text type="secondary" className="text-xs">
          开源协议: 代码 Apache 2.0 · 教学内容 CC BY-NC 4.0
        </Typography.Text>
      </Space>

      <Divider />
      <Button block onClick={() => navigate('/admin')}>
        ⚙️ 管理后台（项目切换 / 审计轨迹）
      </Button>
    </Drawer>
  )
}
