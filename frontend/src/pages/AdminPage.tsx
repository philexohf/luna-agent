import { useNavigate } from 'react-router-dom'
import { Button, Tooltip } from 'antd'
import { CloseOutlined } from '@ant-design/icons'
import { AuditView, ProjectSwitcher } from '../components/AuditView'
import { ChainManager } from '../components/ChainManager'
import { UploadManager } from '../components/UploadManager'

/** 管理后台（v2.16 阶段 2）：项目切换 + 教学链路 + 附件管理 + 审计轨迹（学员管理在设置面板）。
 *  右上角 ✕ 关闭并返回学习页（v2.16 布局优化）。 */
export function AdminPage() {
  const navigate = useNavigate()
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
      <main className="flex-1 space-y-4 overflow-y-auto p-5">
        <div className="mx-auto max-w-4xl space-y-4">
          <ProjectSwitcher />
          <ChainManager />
          <UploadManager />
          <AuditView />
        </div>
      </main>
    </div>
  )
}
