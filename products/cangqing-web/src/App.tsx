import { lazy, Suspense, useEffect, useState, type ReactNode } from 'react'
import { ConfigProvider, Spin } from 'antd'
import { workspaceTheme } from '@cangqing/ui-core'
import { api } from './api'
import AppShell from './components/AppShell'
import GradeGate from './components/GradeGate'
import { useRoute, navigate } from './router'
import ChatPage from './pages/ChatPage'
import LoginPage from './pages/LoginPage'
import type { AuthUser, MeResponse, ModelStatus } from './types'
import { WorkspaceProvider } from './workspace'

// 首屏只加载登录/首页/对话所需；其余功能页按路由懒加载，减小首屏包体积。
const ProjectPage = lazy(() => import('./pages/ProjectPage'))
const BillingPage = lazy(() => import('./pages/BillingPage'))
const MinorModePage = lazy(() => import('./pages/MinorModePage'))
const RecycleBinPage = lazy(() => import('./pages/RecycleBinPage'))
const WechatBotPage = lazy(() => import('./pages/WechatBotPage'))
const SchedulesPage = lazy(() => import('./pages/SchedulesPage'))
const MessagesPage = lazy(() => import('./pages/MessagesPage'))
const SettingsPage = lazy(() => import('./pages/SettingsPage'))
const ProfileModal = lazy(() => import('./components/ProfileModal'))
const NotFoundPage = lazy(() => import('./pages/NotFoundPage'))

function routeTarget(route: ReturnType<typeof useRoute>): string {
  const redirect = route.query.get('redirect') || ''
  // 仅允许站内 Hash 路由回跳，避免开放重定向与 /login 循环。
  if (
    redirect.startsWith('/')
    && !redirect.startsWith('//')
    && !redirect.startsWith('/login')
  ) {
    return redirect
  }
  return '/'
}

function PageLoading() {
  return (
    <div className="cq-page">
      <div className="cq-empty-box">
        <Spin description="正在加载页面…" />
      </div>
    </div>
  )
}

/**
 * 知题 AI Web 网页端入口：登录/注册（年级绑定）、Hash 路由、全局壳与各功能页。
 * 所有数据来自产品服务 /api/*；未就绪能力显示「暂未开通」。
 */
export default function App() {
  const route = useRoute()
  const [me, setMe] = useState<MeResponse | null>(null)
  const [authLoading, setAuthLoading] = useState(true)
  const [model, setModel] = useState<ModelStatus | null>(null)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [profileOpen, setProfileOpen] = useState(false)
  const [themeMode, setThemeMode] = useState<'light' | 'dark'>(() => (
    localStorage.getItem('cq_theme') === 'dark' ? 'dark' : 'light'
  ))

  useEffect(() => {
    document.documentElement.dataset.theme = themeMode
    document.documentElement.classList.toggle('cq-theme-dark', themeMode === 'dark')
    localStorage.setItem('cq_theme', themeMode)
  }, [themeMode])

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
      setMe((prev) => {
        // 本地开发关闭认证（auth_enabled=false）时使用 dev 身份，不因辅助接口 401 清空登录态；
        // 真实认证模式下会话失效仍按未登录回到登录页。
        if (prev?.auth_enabled === false) {
          return prev
        }
        return {
          auth_enabled: prev?.auth_enabled ?? true,
          authenticated: false,
          user: null,
        }
      })
    }
    window.addEventListener('cq:unauthorized', onUnauthorized)
    return () => window.removeEventListener('cq:unauthorized', onUnauthorized)
  }, [])

  useEffect(() => {
    if (!me?.authenticated) {
      setModel(null)
      return
    }
    void api.modelStatus()
      .then((result) => setModel(result))
      .catch(() => setModel(null))
  }, [me?.authenticated])

  useEffect(() => {
    if (me?.auth_enabled && me.authenticated && route.path === '/login') {
      navigate(routeTarget(route), true)
    }
  }, [me?.auth_enabled, me?.authenticated, route])

  // /settings、/profile 兼容深链：打开对应弹窗并保留对话页为背景
  useEffect(() => {
    if (route.path === '/settings' && me?.user) {
      setSettingsOpen(true)
    }
    if (route.path === '/profile' && me?.user) {
      setProfileOpen(true)
    }
  }, [route.path, me?.user])

  async function logout() {
    try {
      await api.logout()
    } catch {
      // 即使接口失败也清理本地登录态
    } finally {
      setMe((prev) => ({
        auth_enabled: prev?.auth_enabled ?? true,
        authenticated: false,
        user: null,
      }))
      navigate('/login', true)
    }
  }

  function handleLoginSuccess(user: AuthUser) {
    setMe({ auth_enabled: true, authenticated: true, user })
    if (route.path === '/login') navigate(routeTarget(route), true)
  }

  function handleUserChange(user: AuthUser) {
    setMe((prev) => (prev ? { ...prev, user } : prev))
  }

  function openProfileFromSettings() {
    setSettingsOpen(false)
    setProfileOpen(true)
    if (route.path === '/settings') navigate('/', true)
  }

  if (authLoading) {
    return (
      <div style={{ minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <Spin description="正在校验登录状态…" size="large" />
      </div>
    )
  }

  if (me?.auth_enabled && !me.authenticated) {
    return (
      <ConfigProvider theme={workspaceTheme(themeMode === 'dark')}>
        <LoginPage onSuccess={handleLoginSuccess} />
      </ConfigProvider>
    )
  }

  const user = me?.user || null
  const needsGrade = Boolean(me?.auth_enabled && user && !user.grade)

  if (needsGrade && user) {
    return (
      <ConfigProvider theme={workspaceTheme(themeMode === 'dark')}>
        <GradeGate user={user} onDone={handleUserChange} onLogout={() => void logout()} />
      </ConfigProvider>
    )
  }

  const authenticated = Boolean(me?.authenticated || user)
  const activeSessionId = route.parts[0] === 'chat' && route.parts[1]
    ? decodeURIComponent(route.parts[1])
    : undefined

  let page: ReactNode
  if (route.path === '/' || route.parts[0] === 'chat' || route.path === '/settings' || route.path === '/profile') {
    page = <ChatPage me={me} model={model} sessionId={activeSessionId} />
  } else if (route.parts[0] === 'project' && route.parts[1]) {
    page = <ProjectPage projectId={decodeURIComponent(route.parts[1])} />
  } else if (route.path === '/trash') {
    page = <RecycleBinPage />
  } else if (route.path === '/billing') {
    page = <BillingPage />
  } else if (route.path === '/minor-mode') {
    page = <MinorModePage user={user} />
  } else if (route.path === '/wechat-bot') {
    page = <WechatBotPage />
  } else if (route.path === '/schedules') {
    page = <SchedulesPage />
  } else if (route.path === '/messages') {
    page = <MessagesPage />
  } else if (route.path === '/login') {
    // 未登录进入登录页，已登录时上面的 effect 会跳转首页
    if (me?.auth_enabled && !me.authenticated) {
      page = <LoginPage onSuccess={handleLoginSuccess} />
    } else {
      page = <ChatPage me={me} model={model} />
    }
  } else {
    page = <NotFoundPage />
  }

  return (
    <ConfigProvider theme={workspaceTheme(themeMode === 'dark')}>
      <WorkspaceProvider enabled={authenticated}>
        <AppShell
          me={me}
          user={user}
          model={model}
          route={route}
          activeSessionId={activeSessionId}
          theme={themeMode}
          onToggleTheme={() => setThemeMode((prev) => (prev === 'light' ? 'dark' : 'light'))}
          onLogout={() => void logout()}
          onOpenSettings={() => setSettingsOpen(true)}
          onOpenProfile={() => setProfileOpen((prev) => !prev)}
          settingsOpen={settingsOpen}
        >
          <Suspense fallback={<PageLoading />}>
            {page}
          </Suspense>
        </AppShell>
        {user && (
          <Suspense fallback={null}>
            <SettingsPage
              open={settingsOpen}
              onClose={() => {
                setSettingsOpen(false)
                if (route.path === '/settings') navigate('/', true)
              }}
              user={user}
              theme={themeMode}
              onSetTheme={(next) => setThemeMode(next)}
              onUserChange={handleUserChange}
              onLogout={() => {
                setSettingsOpen(false)
                void logout()
              }}
              onOpenProfile={openProfileFromSettings}
            />
            <ProfileModal
              open={profileOpen}
              onClose={() => {
                setProfileOpen(false)
                if (route.path === '/profile') navigate('/', true)
              }}
              user={user}
              onUserChange={handleUserChange}
            />
          </Suspense>
        )}
      </WorkspaceProvider>
    </ConfigProvider>
  )
}
