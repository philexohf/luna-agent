import { useState } from 'react'
import { Button, Card, Input } from 'antd'
import { endpoints } from '../api/endpoints'
import { setToken } from '../api/client'
import { useAuthStore } from '../store/auth'

/** 登录/注册遮罩（v2.16 多学员）：登录 → 存 token → 关遮罩；无管理员时注册入口。
 *  显示与否由 auth store 的 showLogin 控制（401 联动 / 初始探测）。 */
export function LoginOverlay() {
  const { showLogin, setShowLogin, setSession, loginErr, setLoginErr } = useAuthStore()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [registering, setRegistering] = useState(false)
  const [allowRegister, setAllowRegister] = useState(false)

  const doLogin = async () => {
    setLoginErr('')
    try {
      const d = await endpoints.login(username, password)
      if (d.ok && d.token) {
        setSession(d.token, d.username || username)
        window.location.reload()
      } else {
        setLoginErr((d as { error?: string }).error || '用户名或密码错误')
      }
    } catch (e) {
      setLoginErr((e as Error).message)
    }
  }

  const doRegister = async () => {
    setLoginErr('')
    try {
      const d = await endpoints.register(username, password)
      if (d.ok) {
        await doLogin()
      } else {
        setLoginErr((d as { error?: string }).error || '注册失败')
      }
    } catch (e) {
      setLoginErr((e as Error).message)
    }
  }

  // 探测是否有管理员（决定显示注册入口）
  const checkAdmin = async () => {
    try {
      const r = await fetch('/api/users')
      // v2.16 修复：200 且 admin 为空 = 尚无管理员可注册；
      // 401（已有管理员+未带 token）/403（非管理员）都不可注册
      if (r.status === 200) {
        const d = (await r.json()) as { admin: string }
        setAllowRegister(!d.admin)
      } else {
        setAllowRegister(false)
      }
    } catch {
      setAllowRegister(false)
    }
  }

  if (!showLogin) return null

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 backdrop-blur-sm">
      <Card className="w-80" title="🌙 露娜智能体">
        <div className="flex flex-col gap-3">
          <Input
            placeholder="用户名"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            onPressEnter={doLogin}
            autoFocus
          />
          <Input.Password
            placeholder="密码"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            onPressEnter={doLogin}
          />
          {loginErr && <div className="text-xs text-red-400">{loginErr}</div>}
          <div className="flex gap-2">
            <Button type="primary" block onClick={doLogin}>
              登录
            </Button>
            {registering ? (
              <Button block onClick={doRegister}>
                注册
              </Button>
            ) : (
              <Button
                block
                onClick={() => {
                  void checkAdmin().then(() => setRegistering(true))
                }}
              >
                创建管理员
              </Button>
            )}
          </div>
          {registering && allowRegister && (
            <div className="text-xs text-dim">首个注册用户将成为管理员（启用多学员）。</div>
          )}
          <Button type="link" size="small" onClick={() => { setToken(''); setShowLogin(false) }}>
            暂不登录
          </Button>
        </div>
      </Card>
    </div>
  )
}
