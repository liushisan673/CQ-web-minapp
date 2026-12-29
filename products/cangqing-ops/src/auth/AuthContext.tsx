import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { ApiError } from '../api/client'
import { opsAuthApi } from '../api/opsAuth'
import { systemApi } from '../api/system'
import type {
  OpsAuthUser,
  OpsLoginResponse,
  SystemStatus,
} from '../api/types'
import { navigate } from '../router/hash'
import { DEV_PERMISSIONS, DEV_USER, IS_DEV_SHELL } from './devMode'

export type AuthContextValue = {
  loading: boolean
  authenticated: boolean
  user: OpsAuthUser | null
  permissions: string[]
  backendUnavailable: boolean
  backendMessage?: string
  devMode: boolean
  systemStatus: SystemStatus | null
  systemStatusError: string | null
  refreshAuth: () => Promise<void>
  refreshSystemStatus: () => Promise<void>
  login: (username: string, password: string, totp?: string) => Promise<OpsLoginResponse>
  logout: () => Promise<void>
  hasPerm: (code: string) => boolean
  hasAnyPerm: (codes?: string[]) => boolean
}

const AuthContext = createContext<AuthContextValue | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const dev = IS_DEV_SHELL
  const [loading, setLoading] = useState(!dev)
  const [authenticated, setAuthenticated] = useState(dev)
  const [user, setUser] = useState<OpsAuthUser | null>(dev ? DEV_USER : null)
  const [permissions, setPermissions] = useState<string[]>(dev ? DEV_PERMISSIONS : [])
  const [backendUnavailable, setBackendUnavailable] = useState(false)
  const [backendMessage, setBackendMessage] = useState<string | undefined>(undefined)
  const [systemStatus, setSystemStatus] = useState<SystemStatus | null>(null)
  const [systemStatusError, setSystemStatusError] = useState<string | null>(null)

  const applyUser = useCallback((next: OpsAuthUser | null) => {
    setUser(next)
    setPermissions(next?.permissions ?? [])
    setAuthenticated(Boolean(next))
  }, [])

  const loadAuth = useCallback(async () => {
    if (dev) return
    setLoading(true)
    try {
      const response = await opsAuthApi.me()
      const nextUser = response.authenticated === false ? null : (response.user ?? null)
      applyUser(nextUser)
      setBackendUnavailable(false)
      setBackendMessage(undefined)
      if (response.system) setSystemStatus(response.system)
    } catch (error) {
      applyUser(null)
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        // 后端运营身份接口可用，当前未登录
        setBackendUnavailable(false)
        setBackendMessage(undefined)
      } else {
        // 404/501/503/网络异常：运营后端尚未就绪，不伪造登录态
        setBackendUnavailable(true)
        setBackendMessage(error instanceof Error ? error.message : '运营后端接口未就绪')
      }
    } finally {
      setLoading(false)
    }
  }, [applyUser, dev])

  const refreshSystemStatus = useCallback(async () => {
    if (dev) return
    try {
      const response = await systemApi.status()
      setSystemStatus(response)
      setSystemStatusError(null)
    } catch (error) {
      setSystemStatus(null)
      setSystemStatusError(error instanceof Error ? error.message : '系统状态不可用')
    }
  }, [dev])

  useEffect(() => {
    if (!dev) void loadAuth()
  }, [dev, loadAuth])

  useEffect(() => {
    if (authenticated && !dev) void refreshSystemStatus()
  }, [authenticated, dev, refreshSystemStatus])

  useEffect(() => {
    if (dev) return undefined
    const onUnauthorized = () => {
      applyUser(null)
      setSystemStatus(null)
      const current = window.location.hash.replace(/^#/, '') || '/'
      if (!current.startsWith('/login')) {
        navigate(`/login?redirect=${encodeURIComponent(current)}`, { replace: true })
      }
    }
    window.addEventListener('cq-ops:unauthorized', onUnauthorized)
    return () => window.removeEventListener('cq-ops:unauthorized', onUnauthorized)
  }, [applyUser, dev])

  const login = useCallback(
    async (username: string, password: string, totp?: string) => {
      const response = await opsAuthApi.login({ username, password, totp })
      await loadAuth()
      return response
    },
    [loadAuth],
  )

  const logout = useCallback(async () => {
    if (dev) return
    try {
      await opsAuthApi.logout()
    } catch {
      // 会话已失效或后端不可用时也清理本地状态
    }
    applyUser(null)
    setSystemStatus(null)
    setSystemStatusError(null)
    navigate('/login', { replace: true })
  }, [applyUser, dev])

  const hasPerm = useCallback(
    (code: string) => {
      if (dev) return true
      return permissions.includes(code)
    },
    [dev, permissions],
  )

  const hasAnyPerm = useCallback(
    (codes?: string[]) => {
      if (!codes || codes.length === 0) return true
      if (dev) return true
      return codes.some((code) => permissions.includes(code))
    },
    [dev, permissions],
  )

  const value = useMemo<AuthContextValue>(
    () => ({
      loading,
      authenticated,
      user,
      permissions,
      backendUnavailable,
      backendMessage,
      devMode: dev,
      systemStatus,
      systemStatusError,
      refreshAuth: loadAuth,
      refreshSystemStatus,
      login,
      logout,
      hasPerm,
      hasAnyPerm,
    }),
    [
      loading,
      authenticated,
      user,
      permissions,
      backendUnavailable,
      backendMessage,
      dev,
      systemStatus,
      systemStatusError,
      loadAuth,
      refreshSystemStatus,
      login,
      logout,
      hasPerm,
      hasAnyPerm,
    ],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthContextValue {
  const context = useContext(AuthContext)
  if (!context) throw new Error('useAuth 必须在 AuthProvider 内使用')
  return context
}
