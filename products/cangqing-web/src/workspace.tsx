import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import { api } from './api'
import type { ProjectInfo, ProjectSession } from './types'

interface WorkspaceContextValue {
  projects: ProjectInfo[]
  sessionsByProject: Record<string, ProjectSession[]>
  loading: boolean
  error: string
  refreshProjects: () => Promise<ProjectInfo[]>
  refreshSessions: (projectId: string) => Promise<ProjectSession[]>
  refreshTree: () => Promise<void>
  createProject: (input: { name: string; description?: string }) => Promise<ProjectInfo>
  patchProject: (
    projectId: string,
    body: { name?: string; description?: string; status?: string; pinned?: boolean },
  ) => Promise<void>
  removeProject: (projectId: string) => Promise<void>
  createSession: (projectId: string) => Promise<ProjectSession>
  patchSession: (
    projectId: string,
    sessionId: string,
    body: { title?: string; pinned?: boolean },
  ) => Promise<void>
  removeSession: (projectId: string, sessionId: string) => Promise<void>
}

const WorkspaceContext = createContext<WorkspaceContextValue | null>(null)

export function WorkspaceProvider({
  children,
  enabled,
}: {
  children: ReactNode
  enabled: boolean
}) {
  const [projects, setProjects] = useState<ProjectInfo[]>([])
  const [sessionsByProject, setSessionsByProject] = useState<Record<string, ProjectSession[]>>({})
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  const refreshSessions = useCallback(async (projectId: string) => {
    try {
      const result = await api.projectSessions(projectId)
      setSessionsByProject((prev) => ({ ...prev, [projectId]: result.items }))
      return result.items
    } catch {
      setSessionsByProject((prev) => ({ ...prev, [projectId]: prev[projectId] || [] }))
      return []
    }
  }, [])

  const refreshProjects = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const result = await api.projects()
      const items = result.items || []
      setProjects(items)
      await Promise.all(items.map((item) => refreshSessions(item.id)))
      return items
    } catch (caught) {
      const detail = (caught as Error).message || '工作区加载失败'
      setError(detail)
      throw caught
    } finally {
      setLoading(false)
    }
  }, [refreshSessions])

  const refreshTree = useCallback(async () => {
    try {
      await refreshProjects()
    } catch {
      // 错误已存入 error，由页面展示
    }
  }, [refreshProjects])

  useEffect(() => {
    if (enabled) void refreshTree()
  }, [enabled, refreshTree])

  const createProject = useCallback(async (input: { name: string; description?: string }) => {
    const result = await api.createProject({
      name: input.name.trim(),
      description: input.description?.trim() || '',
    })
    await refreshProjects()
    return result.project
  }, [refreshProjects])

  const patchProject = useCallback(async (
    projectId: string,
    body: { name?: string; description?: string; status?: string; pinned?: boolean },
  ) => {
    await api.updateProject(projectId, body)
    await refreshProjects()
  }, [refreshProjects])

  const removeProject = useCallback(async (projectId: string) => {
    await api.deleteProject(projectId)
    setSessionsByProject((prev) => {
      const next = { ...prev }
      delete next[projectId]
      return next
    })
    await refreshProjects()
  }, [refreshProjects])

  const createSession = useCallback(async (projectId: string) => {
    const result = await api.createProjectSession(projectId)
    setSessionsByProject((prev) => ({
      ...prev,
      [projectId]: [
        result.session,
        ...(prev[projectId] || []).filter((item) => item.session_id !== result.session.session_id),
      ],
    }))
    return result.session
  }, [])

  const patchSession = useCallback(async (
    projectId: string,
    sessionId: string,
    body: { title?: string; pinned?: boolean },
  ) => {
    const result = await api.updateSession(sessionId, body)
    setSessionsByProject((prev) => ({
      ...prev,
      [projectId]: (prev[projectId] || []).map((item) => (
        item.session_id === sessionId ? { ...item, ...result.session } : item
      )),
    }))
  }, [])

  const removeSession = useCallback(async (projectId: string, sessionId: string) => {
    await api.deleteSession(sessionId)
    setSessionsByProject((prev) => ({
      ...prev,
      [projectId]: (prev[projectId] || []).filter((item) => item.session_id !== sessionId),
    }))
  }, [])

  const value = useMemo<WorkspaceContextValue>(() => ({
    projects,
    sessionsByProject,
    loading,
    error,
    refreshProjects,
    refreshSessions,
    refreshTree,
    createProject,
    patchProject,
    removeProject,
    createSession,
    patchSession,
    removeSession,
  }), [
    projects, sessionsByProject, loading, error, refreshProjects, refreshSessions,
    refreshTree, createProject, patchProject, removeProject, createSession,
    patchSession, removeSession,
  ])

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>
}

export function useWorkspace(): WorkspaceContextValue {
  const context = useContext(WorkspaceContext)
  if (!context) throw new Error('useWorkspace 必须在 WorkspaceProvider 内使用')
  return context
}

/** 按会话 id 反查所属项目（侧栏树/聊天页共用）。 */
export function findSessionProject(
  sessionsByProject: Record<string, ProjectSession[]>,
  sessionId: string | undefined,
): { projectId: string; session: ProjectSession } | null {
  if (!sessionId) return null
  for (const [projectId, items] of Object.entries(sessionsByProject)) {
    const session = items.find((item) => item.session_id === sessionId)
    if (session) return { projectId, session }
  }
  return null
}
