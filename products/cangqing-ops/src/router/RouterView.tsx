import { useEffect } from 'react'
import { Spin } from 'antd'
import { useAuth } from '../auth/AuthContext'
import AppShell from '../layout/AppShell'
import AgentDetailPage from '../pages/agents/AgentDetailPage'
import AgentsPage from '../pages/agents/AgentsPage'
import McpProfilesPage from '../pages/agents/McpProfilesPage'
import RoutingPoliciesPage from '../pages/agents/RoutingPoliciesPage'
import KnowledgeSceneDetailPage from '../pages/knowledge/KnowledgeSceneDetailPage'
import KnowledgeScenesPage from '../pages/knowledge/KnowledgeScenesPage'
import KnowledgeOverviewPage from '../pages/knowledge/KnowledgeOverviewPage'
import AuditCenterPage from '../pages/audit/AuditCenterPage'
import AnnouncementsPage from '../pages/content/AnnouncementsPage'
import BackgroundJobsPage from '../pages/content/BackgroundJobsPage'
import EndConfigPage from '../pages/content/EndConfigPage'
import NotificationsPage from '../pages/content/NotificationsPage'
import PrivacyPage from '../pages/content/PrivacyPage'
import WechatChannelsPage from '../pages/content/WechatChannelsPage'
import FileOverviewPage from '../pages/files/FileOverviewPage'
import FilePoliciesPage from '../pages/files/FilePoliciesPage'
import WatermarkPage from '../pages/files/WatermarkPage'
import BillingAccountDetailPage from '../pages/billing/BillingAccountDetailPage'
import BillingAccountsPage from '../pages/billing/BillingAccountsPage'
import BillingAnalyticsPage from '../pages/billing/BillingAnalyticsPage'
import BillingAuditPage from '../pages/billing/BillingAuditPage'
import BillingChannelsPage from '../pages/billing/BillingChannelsPage'
import BillingOrdersPage, { BillingOrderDetailPage } from '../pages/billing/BillingOrdersPage'
import BillingPackageDetailPage from '../pages/billing/BillingPackageDetailPage'
import BillingPackagesPage from '../pages/billing/BillingPackagesPage'
import BillingReconciliationPage, { BillingReconciliationDetailPage } from '../pages/billing/BillingReconciliationPage'
import BillingRefundsPage, { BillingRefundDetailPage } from '../pages/billing/BillingRefundsPage'
import BillingDeadLettersPage from '../pages/billing/BillingDeadLettersPage'
import BillingPricingPage from '../pages/billing/BillingPricingPage'
import BillingRulesPage from '../pages/billing/BillingRulesPage'
import BillingSimulatorPage from '../pages/billing/BillingSimulatorPage'
import DashboardPage from '../pages/DashboardPage'
import ForbiddenPage from '../pages/ForbiddenPage'
import ForcePasswordChangePage from '../pages/ForcePasswordChangePage'
import LoginPage from '../pages/LoginPage'
import ModuleSkeletonPage from '../pages/ModuleSkeletonPage'
import NotFoundPage from '../pages/NotFoundPage'
import ModelsPage from '../pages/models/ModelsPage'
import OpsAccountsPage from '../pages/ops-accounts/OpsAccountsPage'
import FeedbackPage from '../pages/users/FeedbackPage'
import MinorModePage from '../pages/users/MinorModePage'
import UserDetailPage from '../pages/users/UserDetailPage'
import UsersPage from '../pages/users/UsersPage'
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
  } else if (route.kind === 'knowledge-overview') {
    content = <KnowledgeOverviewPage />
  } else if (route.kind === 'knowledge-scenes') {
    content = <KnowledgeScenesPage />
  } else if (route.kind === 'settings') {
    content = <SettingsPage />
  } else if (route.kind === 'agents') {
    content = <AgentsPage />
  } else if (route.kind === 'agent-detail') {
    content = <AgentDetailPage employeeId={params.employeeId ?? ''} />
  } else if (route.kind === 'route-policies') {
    content = <RoutingPoliciesPage />
  } else if (route.kind === 'mcp-profiles') {
    content = <McpProfilesPage />
  } else if (route.kind === 'wechat-channels') {
    content = <WechatChannelsPage />
  } else if (route.kind === 'files-overview') {
    content = <FileOverviewPage />
  } else if (route.kind === 'files-watermark') {
    content = <WatermarkPage />
  } else if (route.kind === 'files-policies') {
    content = <FilePoliciesPage />
  } else if (route.kind === 'audit') {
    content = <AuditCenterPage />
  } else if (route.kind === 'ops-accounts') {
    content = <OpsAccountsPage />
  } else if (route.kind === 'announcements') {
    content = <AnnouncementsPage />
  } else if (route.kind === 'notifications') {
    content = <NotificationsPage />
  } else if (route.kind === 'end-config') {
    content = <EndConfigPage />
  } else if (route.kind === 'privacy') {
    content = <PrivacyPage />
  } else if (route.kind === 'background-jobs') {
    content = <BackgroundJobsPage />
  } else if (route.kind === 'models') {
    content = <ModelsPage />
  } else if (route.kind === 'billing-packages') {
    content = <BillingPackagesPage />
  } else if (route.kind === 'billing-package-detail') {
    content = <BillingPackageDetailPage packageId={params.packageId ?? ''} />
  } else if (route.kind === 'billing-reports') {
    content = <BillingAnalyticsPage />
  } else if (route.kind === 'billing-rules') {
    content = <BillingRulesPage />
  } else if (route.kind === 'billing-pricing') {
    content = <BillingPricingPage />
  } else if (route.kind === 'billing-channels') {
    content = <BillingChannelsPage />
  } else if (route.kind === 'billing-simulator') {
    content = <BillingSimulatorPage />
  } else if (route.kind === 'billing-accounts') {
    content = <BillingAccountsPage />
  } else if (route.kind === 'billing-account-detail') {
    content = <BillingAccountDetailPage accountId={params.accountId ?? ''} />
  } else if (route.kind === 'billing-audit') {
    content = <BillingAuditPage />
  } else if (route.kind === 'billing-orders') {
    content = <BillingOrdersPage />
  } else if (route.kind === 'billing-order-detail') {
    content = <BillingOrderDetailPage orderId={params.orderId ?? ''} />
  } else if (route.kind === 'billing-refunds') {
    content = <BillingRefundsPage />
  } else if (route.kind === 'billing-refund-detail') {
    content = <BillingRefundDetailPage refundId={params.refundId ?? ''} />
  } else if (route.kind === 'billing-dead-letters') {
    content = <BillingDeadLettersPage />
  } else if (route.kind === 'billing-reconciliation') {
    content = <BillingReconciliationPage />
  } else if (route.kind === 'billing-reconciliation-detail') {
    content = <BillingReconciliationDetailPage reconciliationId={params.reconciliationId ?? ''} />
  } else if (route.kind === 'users') {
    content = <UsersPage />
  } else if (route.kind === 'user-detail') {
    content = <UserDetailPage userId={params.userId ?? ''} />
  } else if (route.kind === 'feedback') {
    content = <FeedbackPage />
  } else if (route.kind === 'minor-mode') {
    content = <MinorModePage />
  } else if (route.kind === 'knowledge-scene-detail') {
    const segments = location.path.split('?')[0].split('/').filter(Boolean)
    content = (
      <KnowledgeSceneDetailPage
        sceneId={params.sceneId ?? ''}
        baseId={params.baseId}
        section={segments[2] || 'overview'}
      />
    )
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
