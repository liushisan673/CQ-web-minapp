import { useEffect, useState, type ReactNode } from 'react'
import { Alert } from 'antd'
import { useAuth } from '../auth/AuthContext'
import type { RouteMeta } from '../router/routes'
import Sidebar from './Sidebar'
import Topbar from './Topbar'

const SIDEBAR_KEY = 'cq_ops_sidebar_collapsed'

type Props = {
  route: RouteMeta | null
  themeMode: 'light' | 'dark'
  onToggleTheme: () => void
  onRefresh: () => void
  children: ReactNode
}

export default function AppShell({
  route,
  themeMode,
  onToggleTheme,
  onRefresh,
  children,
}: Props) {
  const { devMode } = useAuth()
  const [collapsed, setCollapsed] = useState<boolean>(() => {
    const stored = localStorage.getItem(SIDEBAR_KEY)
    if (stored === '1') return true
    if (stored === '0') return false
    return typeof window !== 'undefined' && window.innerWidth < 1440
  })

  useEffect(() => {
    localStorage.setItem(SIDEBAR_KEY, collapsed ? '1' : '0')
  }, [collapsed])

  return (
    <div className="cq-ops-shell">
      <Sidebar
        route={route}
        collapsed={collapsed}
        onToggleCollapsed={() => setCollapsed((value) => !value)}
      />
      <div className="cq-ops-main">
        <Topbar
          route={route}
          themeMode={themeMode}
          onToggleTheme={onToggleTheme}
          onRefresh={onRefresh}
        />
        <div className="cq-ops-scroll">
          <div className="cq-ops-inner">
            {devMode && (
              <Alert
                className="cq-ops-dev-banner"
                type="warning"
                showIcon
                title="本地开发身份 · 只读壳"
                description="当前通过 CQ_OPS_DEV_MODE=1 免密预览运营端布局与页面结构：未连接运营后端（/api/ops/*），不展示任何业务数据，不代表功能已上线。"
              />
            )}
            {children}
          </div>
        </div>
      </div>
    </div>
  )
}
