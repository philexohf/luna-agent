import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Button, ColorPicker, Divider, Drawer, Input, List, Select, Slider, Space, Switch, Typography, message } from 'antd'
import { UploadOutlined } from '@ant-design/icons'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { endpoints, uploadAvatar } from '../api/endpoints'
import { useAuthStore } from '../store/auth'
import { useUIStore } from '../store/ui'
import { THEMES, themeLabel, fetchBgImages, BG_IMAGES_FALLBACK } from '../lib/theme'
import { providerDisplayName } from '../lib/providers'

/** 设置面板（v2.16 阶段 2）：模型/API Key/外观/导师模板/账号/关于——AntD 区。
 *  附件管理已移至管理后台（v2.18）。 */
export function SettingsPanel({ open, onClose }: { open: boolean; onClose: () => void }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { username, setSession, avatarUrl, setAvatarUrl } = useAuthStore()
  const theme = useUIStore((s) => s.theme)
  const setTheme = useUIStore((s) => s.setTheme)
  const bg = useUIStore((s) => s.bg)
  const setBg = useUIStore((s) => s.setBg)
  // 用户头像（v2.26）：上传覆盖，仅当前账号生效
  const avatarRef = useRef<HTMLInputElement>(null)
  const [avatarUpdating, setAvatarUpdating] = useState(false)
  const onAvatarPick = async (files: FileList | null) => {
    if (!files || !files.length) return
    setAvatarUpdating(true)
    try {
      const d = await uploadAvatar(files[0])
      if (d.ok && d.url) {
        setAvatarUrl(d.url)
        message.success('头像已更新')
      } else {
        message.error(d.error || '头像上传失败')
      }
    } catch (e) {
      message.error((e as Error).message)
    } finally {
      setAvatarUpdating(false)
      if (avatarRef.current) avatarRef.current.value = ''
    }
  }
  // 背景图案动态清单（v2.24：assets/bg/ 由端点拉取，新增图免改代码；失败回退内置）
  const [bgImages, setBgImages] = useState<string[]>(BG_IMAGES_FALLBACK)
  useEffect(() => {
    void fetchBgImages().then(setBgImages)
  }, [])

  const { data: settings } = useQuery({ queryKey: ['settings'], queryFn: endpoints.settings, enabled: open })
  const { data: usersData } = useQuery({
    queryKey: ['users'],
    queryFn: endpoints.users,
    enabled: open && !!settings?.auth.is_admin,
  })

  // 模型表单（简化 2026-08-18：仅 provider + 模型；base_url/context_tokens 走预设自动生效）
  const [provider, setProvider] = useState('')
  const [model, setModel] = useState('')
  useEffect(() => {
    if (settings) {
      setProvider(settings.llm.provider)
      setModel(settings.llm.model)
    }
  }, [settings])

  // API Key
  const [apiKey, setApiKey] = useState('')

  // 学员管理
  const [newUser, setNewUser] = useState({ username: '', password: '' })
  const [adminSetup, setAdminSetup] = useState({ username: '', password: '' })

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

  /** 模型 + API Key 一起应用（v2.16：设置集中，一次保存）。
   *  顺序纪律（2026-08-18 修复）：先切 provider 再存 Key——Key 绑定"保存时的当前 provider"，
   *  先存后切会把新 Key 绑到旧 provider，切到新 provider 时报"无 Key"。 */
  const saveAll = async () => {
    try {
      const d = await endpoints.setModel({
        provider: provider || undefined,
        model: model || undefined,
      })
      if (apiKey.trim()) {
        const k = await endpoints.setKey(apiKey.trim())
        setApiKey('')
        message.success(
          `已应用: ${providerDisplayName(d.provider)} / ${d.model}；Key 已绑定 ${providerDisplayName(k.provider ?? d.provider)}`,
          4,
        )
      } else {
        message.success(`已应用: ${providerDisplayName(d.provider)} / ${d.model}`, 4)
      }
      qc.invalidateQueries({ queryKey: ['info'] })
      qc.invalidateQueries({ queryKey: ['settings'] })
    } catch (e) {
      message.error((e as Error).message)
    }
  }

  // 本地 Ollama 开关（v2.28）：跑本地模型很占显存/内存，默认关闭，由管理员显式开启
  const [ollamaBusy, setOllamaBusy] = useState(false)
  const toggleOllama = async (enabled: boolean) => {
    setOllamaBusy(true)
    try {
      const d = await endpoints.setOllama(enabled)
      if (!d.ok) throw new Error(d.error || '操作失败')
      message.success(enabled ? '已启用本地 Ollama（注意显存/内存占用）' : '已停用本地 Ollama')
      qc.invalidateQueries({ queryKey: ['settings'] })
      qc.invalidateQueries({ queryKey: ['info'] })
    } catch (e) {
      message.error((e as Error).message)
    } finally {
      setOllamaBusy(false)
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
        <Input.Password value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="API Key（仅云端 provider 需要，将绑定本次选择的 provider）" />
        <Button type="primary" onClick={saveAll}>
          应用设置
        </Button>
      </Space>

      <Divider />
      {/* 本地模型（v2.28）：与云端 API Key 无关的独立分区——ollama 本地推理无需 Key，避免误以为要配 Key */}
      <Typography.Title level={5}>本地模型</Typography.Title>
      <div className="flex items-center justify-between rounded-md bg-control/60 px-3 py-2">
        <div className="flex flex-col">
          <Typography.Text className="text-sm">本地模型 Ollama</Typography.Text>
          <Typography.Text type="secondary" className="text-xs">
            无需 API Key；启用后在模型菜单可选（跑本地模型很占显存/内存）
          </Typography.Text>
        </div>
        <Switch
          size="small"
          checked={!!settings?.llm.ollama_enabled}
          loading={ollamaBusy}
          onChange={(v) => void toggleOllama(v)}
        />
      </div>

      <Divider />
      <Typography.Title level={5}>用户头像</Typography.Title>
      <div className="flex items-center gap-3">
        <img
          src={avatarUrl || '/resources/avatars/user3.png?v=2'}
          alt="用户头像"
          className="h-12 w-12 shrink-0 rounded-full object-cover ring-2 ring-border"
        />
        <Button icon={<UploadOutlined />} loading={avatarUpdating} onClick={() => avatarRef.current?.click()}>
          上传头像
        </Button>
        <input ref={avatarRef} type="file" accept=".png,.jpg,.jpeg,.webp,.gif" hidden onChange={(e) => void onAvatarPick(e.target.files)} />
        <Typography.Text type="secondary" className="text-xs">
          仅对当前账号生效（PNG/JPG/WebP/GIF）
        </Typography.Text>
      </div>

      <Divider />
      <Typography.Title level={5}>外观</Typography.Title>
      <Space direction="vertical" className="w-full" size="small">
        <Select
          className="w-full"
          value={theme}
          onChange={(v) => setTheme(v)}
          options={THEMES.map((t) => ({ value: t, label: themeLabel(t) }))}
        />
        {/* 背景定制（对齐旧版 bgColor/bgImg/bgOpacity）：CSS 变量覆盖层；
            切换主题时背景颜色还原为主题默认，图案/透明度不随主题重置 */}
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
            options={[{ value: 'none', label: '无图案' }, ...bgImages.map((n) => ({ value: n, label: `${n}.png` }))]}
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
        ⚙️ 管理后台
      </Button>
    </Drawer>
  )
}
