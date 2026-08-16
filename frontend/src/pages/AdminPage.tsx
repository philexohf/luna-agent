import { Link } from 'react-router-dom'
import { Button } from 'antd'
import { AuditView, ProjectSwitcher } from '../components/AuditView'

/** 管理后台（v2.16 阶段 2）：项目切换 + 审计轨迹（学员管理在设置面板）。 */
export function AdminPage() {
  return (
    <div className="flex h-full flex-col">
      <header className="flex items-center gap-3 border-b border-border bg-panel px-4 py-2.5">
        <h1 className="text-base font-extrabold text-text">⚙️ 管理后台</h1>
        <div className="flex-1" />
        <Link to="/learn">
          <Button size="small" type="link">
            返回学习
          </Button>
        </Link>
      </header>
      <main className="flex-1 space-y-4 overflow-y-auto p-5">
        <div className="mx-auto max-w-4xl space-y-4">
          <ProjectSwitcher />
          <AuditView />
        </div>
      </main>
    </div>
  )
}
