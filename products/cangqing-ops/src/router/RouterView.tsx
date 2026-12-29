import { useEffect } from 'react'
import { Spin } from 'antd'
import { useAuth } from '../auth/AuthContext'
import AppShell from '../layout/AppShell'
import AgentDetailPage from '../pages/agents/AgentDetailPage'
import AgentsPage from '../pages/agents/AgentsPage'
import AuditCenterPage from '../pages/audit/AuditCenterPage'
import DashboardPage from '../pages/DashboardPage'
import ForbiddenPage from '../pages/ForbiddenPage'
import ForcePasswordChangePage from '../pages/ForcePasswordChangePage'
import LoginPage from '../pages/LoginPage'
import ModuleSkeletonPage from '../pages/ModuleSkeletonPage'
import NotFoundPage from '../pages/NotFoundPage'
import OpsAccountsPage from '../pages/ops-accounts/OpsAccountsPage'
import SettingsPage from '../pages/SettingsPage'
import { navigate, useHashLocation } from './hash'
import { matchRoute } from './routes'

type Props = {
  themeMode: 'light' | 'dark'
  onToggleTheme: () => void
}

export default function RouterView({ themeMode, onToggleTheme }: Props) {
  const { loading, authenticated, hasAnyPerm, user } = useAuth()
  const location = useHashLocation()
  const onLoginPath = location.path === '/login'

  useEffect(() => {
    if (loading) return
    if (!authenticated && !onLoginPath) {
      const fullPath = `${location.path}${location.query.toString() ? `?${location.query.toString()}` : ''}`
      navigate(`/login?redirect=${encodeURIComponent(fullPath)}`, { replace: true })
      return
    }
    if (authenticated && onLoginPath) {
      const redirect = location.query.get('redirect') ?? '/'
      const target = redirect.startsWith('/') && !redirect.startsWith('/login') ? redirect : '/'
      navigate(target, { replace: true })
    }
  }, [authenticated, loading, location.path, location.query, onLoginPath])

  if (loading) {
    return (
      <div className="cq-ops-full-spin">
        <Spin size="large" description="正在校验运营登录状态…" />
      </div>
    )
  }

  if (!authenticated) {
    const redirect = location.query.get('redirect') ?? '/'
    return <LoginPage redirect={redirect} />
  }

  if (onLoginPath) {
    return (
      <div className="cq-ops-full-spin">
        <Spin size="large" description="正在进入运营后台…" />
      </div>
    )
  }

  if (user?.must_change_password) {
    return <ForcePasswordChangePage />
  }

  const matched = matchRoute(location.path)
  const handleRefresh = () => window.location.reload()

  if (!matched) {
    return (
      <AppShell
        route={null}
        themeMode={themeMode}
        onToggleTheme={onToggleTheme}
        onRefresh={handleRefresh}
      >
        <NotFoundPage />
      </AppShell>
    )
  }

  const { route, params } = matched
  const allowed = hasAnyPerm(route.permission)

  let content
  if (!allowed) {
    content = <ForbiddenPage permissions={route.permission ?? []} />
  } else if (route.kind === 'dashboard') {
    content = <DashboardPage />
  } else if (route.kind === 'settings') {
    content = <SettingsPage />
  } else if (route.kind === 'agents') {
    content = <AgentsPage />
  } else if (route.kind === 'agent-detail') {
    content = <AgentDetailPage employeeId={params.employeeId ?? ''} />
  } else if (route.kind === 'audit') {
    content = <AuditCenterPage />
  } else if (route.kind === 'ops-accounts') {
    content = <OpsAccountsPage />
  } else {
    content = <ModuleSkeletonPage route={route} />
  }

  return (
    <AppShell
      route={route}
      themeMode={themeMode}
      onToggleTheme={onToggleTheme}
      onRefresh={handleRefresh}
    >
      {content}
    </AppShell>
  )
}
