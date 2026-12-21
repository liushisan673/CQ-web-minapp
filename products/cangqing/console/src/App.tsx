import { useEffect, useState } from 'react'
import {
  ApiOutlined,
  ApartmentOutlined,
  AppstoreOutlined,
  AuditOutlined,
  BookOutlined,
  CloudServerOutlined,
  ClockCircleOutlined,
  ClusterOutlined,
  DeploymentUnitOutlined,
  DesktopOutlined,
  LogoutOutlined,
  ReloadOutlined,
  SafetyOutlined,
  SlidersOutlined,
  TeamOutlined,
  ExperimentOutlined,
  UserOutlined,
} from '@ant-design/icons'
import { Button, ConfigProvider, Menu, Spin, Tag, Tooltip } from 'antd'
import type { MenuProps } from 'antd'
import { adminTheme, workspaceTheme } from '@cangqing/ui-core'
import { api } from './api'
import type { LicenseStatus, MeResponse, ModelStatus } from './types'
import AuditPage from './pages/AuditPage'
import CapabilitiesPage from './pages/CapabilitiesPage'
import ChannelsPage from './pages/ChannelsPage'
import ChatPage from './pages/ChatPage'
import ConnectorsPage from './pages/ConnectorsPage'
import EmployeesPage from './pages/EmployeesPage'
import KnowledgePage from './pages/KnowledgePage'
import LoginPage from './pages/LoginPage'
import ModelsPage from './pages/ModelsPage'
import SchedulesPage from './pages/SchedulesPage'
import ShelfPage from './pages/ShelfPage'
import UsersPage from './pages/UsersPage'
import TenantsPage from './pages/TenantsPage'
import DepartmentsPage from './pages/DepartmentsPage'
import RobotsAppsPage from './pages/RobotsAppsPage'
import RolesPage from './pages/RolesPage'
import GovernancePage from './pages/GovernancePage'
import SessionsModal from './SessionsModal'

export type PageKey =
  | 'employees'
  | 'robots'
  | 'audit'
  | 'channels'
  | 'connectors'
  | 'models'
  | 'knowledge'
  | 'capabilities'
  | 'schedules'
  | 'shelf'
  | 'users'
  | 'departments'
  | 'roles'
  | 'tenants'
  | 'governance'

const PAGE_TITLES: Record<PageKey, string> = {
  employees: '员工管理',
  robots: '机器人与应用',
  audit: '处理记录',
  channels: '渠道管理',
  connectors: '连接器',
  models: '模型管理',
  knowledge: '知识库',
  capabilities: '能力配置',
  schedules: '定时任务',
  shelf: '版本与能力',
  users: '用户与权限',
  departments: '组织与部门',
  roles: '角色与权限',
  tenants: '租户管理',
  governance: '治理中心',
}

function hashPageKey(): string {
  return window.location.hash.replace(/^#\/?/, '').split('?', 1)[0]
}

function pageFromHash(): PageKey {
  const key = hashPageKey()
  return key in PAGE_TITLES ? (key as PageKey) : 'employees'
}

function isWorkspaceHash(): boolean {
  const key = hashPageKey()
  return !key || key === 'workspace'
}

export default function App() {
  const [page, setPage] = useState<PageKey>(pageFromHash)
  const [usersTab, setUsersTab] = useState<'users' | 'identities'>('users')
  const [mode, setMode] = useState<'workspace' | 'admin'>(() => (isWorkspaceHash() ? 'workspace' : 'admin'))
  const [themeMode, setThemeMode] = useState<'light' | 'dark'>(() => (localStorage.getItem('cq_theme') === 'dark' ? 'dark' : 'light'))
  const [auditSession, setAuditSession] = useState<string | undefined>(undefined)
  const [license, setLicense] = useState<LicenseStatus | null>(null)
  const [model, setModel] = useState<ModelStatus | null>(null)
  const [statusLoading, setStatusLoading] = useState(false)
  const [me, setMe] = useState<MeResponse | null>(null)
  const [authLoading, setAuthLoading] = useState(true)
  const [sessionsOpen, setSessionsOpen] = useState(false)

  const canManage = !me?.auth_enabled || Boolean(me?.user?.can_manage)
  const permissions = me?.user?.permissions ?? []
  const hasPerm = (code: string) => {
    if (!me?.auth_enabled) return true
    if (me?.user?.role === 'admin') return true
    if (!me?.user) return false
    return permissions.includes(code)
  }
  const canViewPage = (key: PageKey): boolean => {
    switch (key) {
      case 'employees':
      case 'capabilities':
      case 'models':
      case 'knowledge':
      case 'connectors':
      case 'schedules':
      case 'tenants':
      case 'shelf':
      case 'governance':
        // P2 已接入细粒度权限码的模块为 用户/角色/组织成员/审计；
        // 其余管理页面后端仍按 system.manage 校验，避免菜单可进但操作 403。
        return hasPerm('system.manage')
      case 'channels':
      case 'robots':
        // 渠道管理/机器人与应用：公司级、部门级渠道管理员均可进入。
        return hasPerm('system.manage')
          || hasPerm('channel.company.manage')
          || hasPerm('channel.department.manage')
      case 'audit':
        return hasPerm('audit.read')
      case 'users':
      case 'roles':
        return hasPerm('user.manage')
      case 'departments':
        return hasPerm('org.manage')
          || hasPerm('org.member.manage')
          || hasPerm('channel.company.manage')
    }
  }
  const firstAllowedPage = (): PageKey => {
    if (canViewPage('employees')) return 'employees'
    const order: PageKey[] = [
      'departments', 'audit', 'schedules', 'models', 'knowledge',
      'capabilities', 'connectors', 'channels', 'robots', 'users', 'roles',
      'tenants', 'shelf', 'governance',
    ]
    return order.find((key) => canViewPage(key)) || 'departments'
  }
  const hasAnyPage = (Object.keys(PAGE_TITLES) as PageKey[]).some(canViewPage)
  const canEnterAdmin = canManage || hasAnyPage
  const displayRole = me?.user
    ? (me.user.role === 'admin'
      ? '管理员'
      : (me.user.roles?.[0]?.name || (me.user.can_manage ? '管理员' : '成员')))
    : ''

  useEffect(() => {
    void (async () => {
      try {
        setMe(await api.authMe())
      } catch {
        setMe({ auth_enabled: true, authenticated: false, user: null })
      } finally {
        setAuthLoading(false)
      }
    })()
    const onUnauthorized = () => {
      setMe((prev) => ({
        auth_enabled: prev?.auth_enabled ?? true,
        authenticated: false,
        user: null,
      }))
    }
    window.addEventListener('cq:unauthorized', onUnauthorized)
    return () => window.removeEventListener('cq:unauthorized', onUnauthorized)
  }, [])

  function navigate(next: PageKey) {
    setMode('admin')
    setPage(next)
    if (window.location.hash !== `#/${next}`) {
      window.location.hash = `/${next}`
    }
  }

  function openWorkspace() {
    setMode('workspace')
    window.location.hash = '/workspace'
  }

  useEffect(() => {
    const onHashChange = () => {
      if (isWorkspaceHash()) {
        setMode('workspace')
        return
      }
      setMode('admin')
      setPage(pageFromHash())
    }
    window.addEventListener('hashchange', onHashChange)
    return () => window.removeEventListener('hashchange', onHashChange)
  }, [])

  async function loadStatus() {
    setStatusLoading(true)
    try {
      const [licenseResult, modelResult] = await Promise.allSettled([
        api.license(),
        api.modelStatus(),
      ])
      if (licenseResult.status === 'fulfilled') setLicense(licenseResult.value)
      if (modelResult.status === 'fulfilled') setModel(modelResult.value)
    } finally {
      setStatusLoading(false)
    }
  }

  useEffect(() => {
    localStorage.setItem('cq_theme', themeMode)
  }, [themeMode])

  useEffect(() => {
    if (me?.authenticated) void loadStatus()
  }, [me?.authenticated])

  function openAudit(sessionId?: string) {
    setAuditSession(sessionId)
    navigate('audit')
  }

  const rawMenuGroups = [
    {
      type: 'group' as const,
      label: '运营',
      children: [
        ...(canViewPage('employees') ? [{ key: 'employees', icon: <TeamOutlined />, label: '员工管理' }] : []),
        ...(canViewPage('audit') ? [{ key: 'audit', icon: <AuditOutlined />, label: '处理记录' }] : []),
        ...(canViewPage('schedules') ? [{ key: 'schedules', icon: <ClockCircleOutlined />, label: '定时任务' }] : []),
      ],
    },
    {
      type: 'group' as const,
      label: '能力',
      children: [
        ...(canViewPage('models') ? [{ key: 'models', icon: <CloudServerOutlined />, label: '模型管理' }] : []),
        ...(canViewPage('knowledge') ? [{ key: 'knowledge', icon: <BookOutlined />, label: '知识库' }] : []),
        ...(canViewPage('capabilities') ? [{ key: 'capabilities', icon: <SlidersOutlined />, label: '能力配置' }] : []),
        ...(canViewPage('connectors') ? [{ key: 'connectors', icon: <DeploymentUnitOutlined />, label: '连接器' }] : []),
        ...(canViewPage('channels') ? [{ key: 'channels', icon: <ApiOutlined />, label: '渠道管理' }] : []),
      ],
    },
    {
      type: 'group' as const,
      label: '系统',
      children: [
        ...(canViewPage('users') ? [{ key: 'users', icon: <UserOutlined />, label: '用户与权限' }] : []),
        ...(canViewPage('departments') ? [{ key: 'departments', icon: <ClusterOutlined />, label: '组织与部门' }] : []),
        ...(canViewPage('roles') ? [{ key: 'roles', icon: <SafetyOutlined />, label: '角色与权限' }] : []),
        ...(canViewPage('tenants') ? [{ key: 'tenants', icon: <ApartmentOutlined />, label: '租户管理' }] : []),
        ...(canViewPage('governance') ? [{ key: 'governance', icon: <ExperimentOutlined />, label: '治理中心' }] : []),
        ...(canViewPage('shelf') ? [{ key: 'shelf', icon: <AppstoreOutlined />, label: '版本与能力' }] : []),
      ],
    },
  ]
  const menuItems = rawMenuGroups.filter(
    (group) => group.children.length > 0,
  ) as MenuProps['items']

  const modelTag = (() => {
    if (!model) return <Tag>模型状态未知</Tag>
    if (model.active_provider === 'mock') {
      return (
        <Tooltip title="当前使用的是演示模型">
          <Tag color="orange">演示模型</Tag>
        </Tooltip>
      )
    }
    if (model.configured) {
      return (
        <Tag color="green">
          {model.provider} / {model.model}
        </Tag>
      )
    }
    return (
      <Tooltip title={model.error ?? '未配置模型'}>
        <Tag color="red">模型未配置</Tag>
      </Tooltip>
    )
  })()

  const isDark = themeMode === 'dark'

  async function logout() {
    try {
      await api.logout()
    } finally {
      setMe((prev) => ({
        auth_enabled: prev?.auth_enabled ?? true,
        authenticated: false,
        user: null,
      }))
    }
  }

  if (authLoading) {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Spin tip="正在校验登录状态…" size="large" />
      </div>
    )
  }

  if (me?.auth_enabled && !me.authenticated) {
    return (
      <LoginPage
        onSuccess={(user) => {
          setMe({ auth_enabled: true, authenticated: true, user })
          setMode('workspace')
          window.location.hash = '/workspace'
        }}
      />
    )
  }

  if (mode === 'workspace' || (me?.user && !canEnterAdmin)) {
    return (
      <ConfigProvider theme={workspaceTheme(themeMode === 'dark')}>
        <ChatPage
          me={me}
          license={license}
          model={model}
          theme={themeMode}
          onToggleTheme={() => setThemeMode((prev) => (prev === 'light' ? 'dark' : 'light'))}
          onViewAudit={(sessionId) => openAudit(sessionId)}
          onEnterAdmin={() => navigate(firstAllowedPage())}
          onOpenSchedules={() => navigate('schedules')}
          onOpenSessions={() => setSessionsOpen(true)}
          onLogout={() => void logout()}
        />
        <SessionsModal open={sessionsOpen} onClose={() => setSessionsOpen(false)} />
      </ConfigProvider>
    )
  }

  return (
    <ConfigProvider theme={adminTheme(isDark)}>
      <div className={`cq-admin-shell ${isDark ? 'is-dark' : 'is-light'}`}>
        <aside className="cq-admin-sider">
          <div className="cq-admin-brand">
            <span className="cq-admin-brand-mark">苍</span>
            <span className="cq-admin-brand-text">
              <strong>苍擎 AI</strong>
              <small>管理后台</small>
            </span>
          </div>
          <Menu
            className="cq-admin-menu"
            mode="inline"
            theme={isDark ? 'dark' : 'light'}
            selectedKeys={[page]}
            items={menuItems}
            onClick={({ key }) => {
              if (key === 'users') setUsersTab('users')
              navigate(key as PageKey)
            }}
          />
          <button type="button" className="cq-admin-back" onClick={openWorkspace}>
            ← 返回工作区
          </button>
        </aside>

        <main className="cq-admin-main">
          <header className="cq-admin-header">
            <div className="cq-admin-heading">
              <span className="cq-admin-eyebrow">管理后台</span>
              <h1>{PAGE_TITLES[page]}</h1>
            </div>
            <div className="cq-admin-actions">
              <span className="cq-admin-seat">
                {license
                  ? `员工位 ${license.employee_count}/${license.max_employees}`
                  : '员工位 —'}
              </span>
              {license && (
                <Tag color={license.expired ? 'red' : 'blue'}>
                  {({ agent: '数字员工版', matrix: '矩阵协同版', platform: '企业数字员工平台' } as Record<string, string>)[license.sku] || license.sku}
                  {license.expired ? ' · 已到期' : ''}
                </Tag>
              )}
              {modelTag}
              {me?.auth_enabled && me.user && (
                <Tag icon={<UserOutlined />}>
                  {me.user.display_name || me.user.username} · {displayRole}
                  {me.user.department_name ? ` · ${me.user.department_name}` : ''}
                </Tag>
              )}
              <Button
                type="text"
                size="small"
                icon={<ReloadOutlined />}
                loading={statusLoading}
                onClick={() => void loadStatus()}
                title="刷新版本和模型状态"
              />
              {me?.authenticated && (
                <Button
                  type="text"
                  size="small"
                  icon={<DesktopOutlined />}
                  onClick={() => setSessionsOpen(true)}
                >
                  登录设备
                </Button>
              )}
              {me?.auth_enabled && (
                <Button type="text" size="small" icon={<LogoutOutlined />} onClick={() => void logout()}>
                  退出
                </Button>
              )}
            </div>
          </header>

          <div className="cq-admin-scroll">
            <div className="cq-admin-inner">
          {!canViewPage(page) ? (
            <p className="cq-page-desc">
              当前账号无权访问该页面，请从左侧菜单选择有权限的功能。
            </p>
          ) : (
            <>
          {page === 'employees' && (
            <EmployeesPage onChanged={() => void loadStatus()} canManage={canManage} />
          )}
          {page === 'audit' && <AuditPage initialSessionId={auditSession} />}
          {page === 'channels' && (
            <ChannelsPage
              canManage={hasPerm('system.manage') || hasPerm('channel.company.manage')}
              canDepartmentManage={hasPerm('channel.department.manage')}
              canLegacyManage={hasPerm('system.manage')}
              onGoRobotsApps={() => navigate('robots')}
            />
          )}
          {page === 'robots' && (
            <RobotsAppsPage
              canManage={hasPerm('system.manage') || hasPerm('channel.company.manage')}
              canDepartmentManage={hasPerm('channel.department.manage')}
            />
          )}
          {page === 'connectors' && <ConnectorsPage canManage={canManage} />}
          {page === 'models' && (
            <ModelsPage canManage={canManage} onChanged={() => void loadStatus()} />
          )}
          {page === 'knowledge' && <KnowledgePage canManage={canManage} />}
          {page === 'capabilities' && <CapabilitiesPage canManage={canManage} />}
          {page === 'schedules' && <SchedulesPage canManage={canManage} />}
          {page === 'users' && <UsersPage initialTab={usersTab} />}
          {page === 'departments' && (
            <DepartmentsPage
              canManageOrg={hasPerm('org.manage')}
              canManageMembers={hasPerm('org.member.manage')}
              canSyncChannelOrg={hasPerm('system.manage') || hasPerm('channel.company.manage')}
              onGoChannelIdentities={() => {
                setUsersTab('identities')
                navigate('users')
              }}
            />
          )}
          {page === 'roles' && <RolesPage />}
          {page === 'tenants' && <TenantsPage />}
          {page === 'shelf' && (
            <ShelfPage license={license} onRefresh={loadStatus} canManage={canManage} />
          )}
          {page === 'governance' && <GovernancePage canManage={canManage} />}
            </>
          )}
            </div>
          </div>
        </main>
      </div>
      <SessionsModal open={sessionsOpen} onClose={() => setSessionsOpen(false)} />
    </ConfigProvider>
  )
}
