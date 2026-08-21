import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Button, Tooltip } from 'antd'
import { CloseOutlined, FolderOpenOutlined, LinkOutlined, SafetyOutlined, TeamOutlined, UploadOutlined } from '@ant-design/icons'
import { AuditView, ProjectSwitcher } from '../components/AuditView'
import { ChainManager } from '../components/ChainManager'
import { UploadManager } from '../components/UploadManager'
import { PersonaManager } from '../components/PersonaManager'

const SECTIONS = [
  { key: 'project', label: '项目切换', icon: <FolderOpenOutlined /> },
  { key: 'chain', label: '教学链路', icon: <LinkOutlined /> },
  { key: 'uploads', label: '上传附件', icon: <UploadOutlined /> },
  { key: 'personas', label: '导师模板', icon: <TeamOutlined /> },
  { key: 'audit', label: '安全审计', icon: <SafetyOutlined /> },
]

/** 管理后台（v2.16 阶段 2；v2.24 布局重构——左侧分项导航，对齐教学工具箱）：
 *  项目切换 + 教学链路 + 附件管理 + 导师模板（v2.24 自设置面板迁入）+ 审计轨迹。
 *  各区块常驻挂载 + hidden 切换：切换时状态保留（同工具箱模式）。
 *  右上角 ✕ 关闭并返回学习页。 */
export function AdminPage() {
  const navigate = useNavigate()
  const [active, setActive] = useState('project')
  return (
    <div className="flex h-full flex-col">
      <header className="flex items-center gap-3 border-b border-border bg-panel px-4 py-2.5">
        <h1 className="text-base font-extrabold text-text">⚙️ 管理后台</h1>
        <div className="flex-1" />
        <Tooltip title="返回">
          <Button
            type="text"
            icon={<CloseOutlined />}
            aria-label="返回"
            onClick={() => navigate('/learn')}
            className="text-dim hover:text-text"
          />
        </Tooltip>
      </header>
      <main className="flex flex-1 overflow-hidden">
        <nav className="w-44 shrink-0 space-y-1 overflow-y-auto border-r border-border bg-panel p-3">
          {SECTIONS.map((s) => (
            <button
              key={s.key}
              onClick={() => setActive(s.key)}
              className={`flex w-full items-center gap-2 rounded-md px-2.5 py-2 text-left text-sm transition-colors ${
                active === s.key ? 'bg-accent/10 font-bold text-accent' : 'text-text hover:bg-panel'
              }`}
            >
              {s.icon}
              <span>{s.label}</span>
            </button>
          ))}
        </nav>
        <div className="flex-1 overflow-y-auto p-5">
          <div className="mx-auto max-w-5xl space-y-4">
            <div className={active === 'project' ? '' : 'hidden'}><ProjectSwitcher /></div>
            <div className={active === 'chain' ? '' : 'hidden'}><ChainManager /></div>
            <div className={active === 'uploads' ? '' : 'hidden'}><UploadManager /></div>
            <div className={active === 'personas' ? '' : 'hidden'}><PersonaManager /></div>
            <div className={active === 'audit' ? '' : 'hidden'}><AuditView /></div>
          </div>
        </div>
      </main>
    </div>
  )
}
