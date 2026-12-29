import { useEffect, useMemo, useState, type ReactNode } from 'react'
import {
  AccountBookOutlined,
  BellOutlined,
  CaretDownOutlined,
  CaretRightOutlined,
  ClockCircleOutlined,
  CloseOutlined,
  DeleteOutlined,
  EditOutlined,
  FolderAddOutlined,
  FolderOpenOutlined,
  FolderOutlined,
  LogoutOutlined,
  MenuOutlined,
  MoonOutlined,
  MoreOutlined,
  PlusOutlined,
  RestOutlined,
  RobotOutlined,
  SafetyCertificateOutlined,
  SearchOutlined,
  SettingOutlined,
  SunOutlined,
} from '@ant-design/icons'
import { App, Button, Dropdown, Input, Modal, Spin } from 'antd'
import type { MenuProps } from 'antd'
import { api } from '../api'
import { navigate, type RouteInfo } from '../router'
import type { AuthUser, ModelStatus, ProjectInfo, ProjectSession } from '../types'
import { useWorkspace } from '../workspace'

const NAV_ITEMS = [
  { key: 'trash', path: '/trash', label: '回收站', icon: <RestOutlined /> },
  { key: 'billing', path: '/billing', label: '消费记录', icon: <AccountBookOutlined /> },
  { key: 'minor', path: '/minor-mode', label: '未成年模式', icon: <SafetyCertificateOutlined /> },
  { key: 'wechat', path: '/wechat-bot', label: '我的机器人', icon: <RobotOutlined /> },
  { key: 'schedules', path: '/schedules', label: '定时任务', icon: <ClockCircleOutlined /> },
  { key: 'messages', path: '/messages', label: '消息中心', icon: <BellOutlined /> },
  { key: 'settings', path: '/settings', label: '设置', icon: <SettingOutlined /> },
]

function sessionTitle(session: ProjectSession): string {
  return String(session.title || '').trim() || '未命名对话'
}

export default function AppShell({
  children,
  me,
  user,
  model: _model,
  route,
  activeSessionId,
  theme,
  onToggleTheme,
  onLogout,
  onOpenSettings,
  onOpenProfile,
  settingsOpen,
}: {
  children: ReactNode
  me: { auth_enabled?: boolean; authenticated?: boolean } | null
  user: AuthUser | null
  model: ModelStatus | null
  route: RouteInfo
  activeSessionId?: string
  theme: 'light' | 'dark'
  onToggleTheme: () => void
  onLogout: () => void
  onOpenSettings: () => void
  onOpenProfile: () => void
  settingsOpen?: boolean
}) {
  const { message, modal } = App.useApp()
  const {
    projects,
    sessionsByProject,
    loading,
    error,
    createProject,
    patchProject,
    removeProject,
    createSession,
    patchSession,
    removeSession,
    refreshTree,
  } = useWorkspace()

  const [collapsed, setCollapsed] = useState(() => {
    try {
      const stored = localStorage.getItem('cq:web:side-collapsed')
      if (stored === '1') return true
      if (stored === '0') return false
    } catch {
      // ignore
    }
    return window.innerWidth < 1280 && window.innerWidth >= 1024
  })
  const [mobileOpen, setMobileOpen] = useState(false)
  const [searchOpen, setSearchOpen] = useState(false)
  const [searchText, setSearchText] = useState('')
  const [expanded, setExpanded] = useState<Record<string, boolean>>({})
  const [projectModalOpen, setProjectModalOpen] = useState(false)
  const [projectName, setProjectName] = useState('')
  const [projectDescription, setProjectDescription] = useState('')
  const [projectSaving, setProjectSaving] = useState(false)
  const [renameTarget, setRenameTarget] = useState<
    | { type: 'project'; projectId: string; value: string }
    | { type: 'session'; projectId: string; sessionId: string; value: string }
    | null
  >(null)
  const [renameSaving, setRenameSaving] = useState(false)
  const [messagesUnread, setMessagesUnread] = useState(0)

  useEffect(() => {
    document.documentElement.dataset.theme = theme
    document.documentElement.classList.toggle('cq-theme-dark', theme === 'dark')
  }, [theme])

  useEffect(() => {
    setMobileOpen(false)
    setSearchOpen(false)
    setSearchText('')
  }, [route.path])

  useEffect(() => {
    if (!me?.authenticated) {
      setMessagesUnread(0)
      return
    }
    let cancelled = false
    const sync = () => {
      void api.unreadCount()
        .then((result) => {
          if (!cancelled) setMessagesUnread(Number(result.total_unread) || 0)
        })
        .catch(() => {
          // 未读数不可用时不展示假徽标
        })
    }
    sync()
    window.addEventListener('cq:messages-changed', sync)
    return () => {
      cancelled = true
      window.removeEventListener('cq:messages-changed', sync)
    }
  }, [me?.authenticated, route.path])

  function toggleCollapsed() {
    setCollapsed((prev) => {
      const next = !prev
      try {
        localStorage.setItem('cq:web:side-collapsed', next ? '1' : '0')
      } catch {
        // ignore
      }
      return next
    })
  }

  const filteredProjects = useMemo(() => {
    const keyword = searchText.trim().toLowerCase()
    if (!keyword) return projects
    return projects.filter((project) => (
      project.name.toLowerCase().includes(keyword)
      || (sessionsByProject[project.id] || []).some((session) => (
        sessionTitle(session).toLowerCase().includes(keyword)
      ))
    ))
  }, [projects, searchText, sessionsByProject])

  function projectSessions(projectId: string): ProjectSession[] {
    const list = sessionsByProject[projectId] || []
    const keyword = searchText.trim().toLowerCase()
    if (!keyword) return list
    const project = projects.find((item) => item.id === projectId)
    if (project && project.name.toLowerCase().includes(keyword)) return list
    return list.filter((session) => sessionTitle(session).toLowerCase().includes(keyword))
  }

  function isProjectExpanded(projectId: string): boolean {
    return expanded[projectId] !== false
  }

  function toggleProject(projectId: string) {
    setExpanded((prev) => ({ ...prev, [projectId]: !isProjectExpanded(projectId) }))
  }

  async function submitCreateProject() {
    const name = projectName.trim()
    if (!name) {
      message.warning('请输入项目名称')
      return
    }
    setProjectSaving(true)
    try {
      const project = await createProject({ name, description: projectDescription })
      setProjectModalOpen(false)
      setProjectName('')
      setProjectDescription('')
      message.success('项目已创建')
      navigate(`/project/${encodeURIComponent(project.id)}`)
    } catch (caught) {
      message.error((caught as Error).message || '项目创建失败')
    } finally {
      setProjectSaving(false)
    }
  }

  async function newSessionInProject(project: ProjectInfo) {
    try {
      const session = await createSession(project.id)
      setExpanded((prev) => ({ ...prev, [project.id]: true }))
      navigate(`/chat/${encodeURIComponent(session.session_id)}`)
    } catch (caught) {
      message.error((caught as Error).message || '新建对话失败')
    }
  }

  function projectMenu(project: ProjectInfo): MenuProps {
    return {
      items: [
        { key: 'new-session', label: '新建对话', icon: <PlusOutlined /> },
        { key: 'rename', label: '重命名', icon: <EditOutlined /> },
        { key: 'delete', label: '删除项目', icon: <DeleteOutlined />, danger: true },
      ],
      onClick: ({ key, domEvent }) => {
        domEvent.stopPropagation()
        if (key === 'new-session') void newSessionInProject(project)
        if (key === 'rename') {
          setRenameTarget({ type: 'project', projectId: project.id, value: project.name })
        }
        if (key === 'delete') {
          modal.confirm({
            title: `删除项目「${project.name}」？`,
            content: '将删除该项目及其中的会话与文件；仅清理消费端自身数据，Core 执行记录按现有机制保留。',
            okText: '删除',
            okButtonProps: { danger: true },
            cancelText: '取消',
            onOk: async () => {
              try {
                await removeProject(project.id)
                message.success('项目已删除')
                if (route.parts[0] === 'project' && route.parts[1] === project.id) navigate('/')
              } catch (caught) {
                message.error((caught as Error).message || '删除失败')
              }
            },
          })
        }
      },
    }
  }

  function sessionMenu(project: ProjectInfo, session: ProjectSession): MenuProps {
    return {
      items: [
        { key: 'rename', label: '重命名', icon: <EditOutlined /> },
        { key: 'delete', label: '删除对话', icon: <DeleteOutlined />, danger: true },
      ],
      onClick: ({ key, domEvent }) => {
        domEvent.stopPropagation()
        if (key === 'rename') {
          setRenameTarget({
            type: 'session',
            projectId: project.id,
            sessionId: session.session_id,
            value: sessionTitle(session),
          })
        }
        if (key === 'delete') {
          modal.confirm({
            title: '删除该对话？',
            content: '对话将移入回收站，保留期内可恢复；到期后系统清理消费端会话/消息，Core 执行数据按现有机制保留。',
            okText: '移入回收站',
            okButtonProps: { danger: true },
            cancelText: '取消',
            onOk: async () => {
              try {
                await removeSession(project.id, session.session_id)
                message.success('对话已移入回收站')
                if (activeSessionId === session.session_id) navigate('/')
              } catch (caught) {
                message.error((caught as Error).message || '删除失败')
              }
            },
          })
        }
      },
    }
  }

  async function submitRename() {
    if (!renameTarget) return
    const value = renameTarget.value.trim()
    if (!value) {
      message.warning('名称不能为空')
      return
    }
    setRenameSaving(true)
    try {
      if (renameTarget.type === 'project') {
        await patchProject(renameTarget.projectId, { name: value })
      } else {
        await patchSession(renameTarget.projectId, renameTarget.sessionId, { title: value })
      }
      message.success('已保存')
      setRenameTarget(null)
    } catch (caught) {
      message.error((caught as Error).message || '保存失败')
    } finally {
      setRenameSaving(false)
    }
  }

  function logout() {
    modal.confirm({
      title: '退出登录？',
      okText: '退出',
      cancelText: '取消',
      onOk: onLogout,
    })
  }

  const displayName = user?.display_name || user?.username || '未登录'
  const gradeText = user?.grade_label || (user?.grade ? user.grade : '未绑定年级')
  const initial = displayName.slice(0, 1).toUpperCase()

  return (
    <div className="cq-shell">
      <button
        type="button"
        className="cq-mobile-toggle"
        aria-label="打开导航"
        onClick={() => setMobileOpen(true)}
      >
        <MenuOutlined />
      </button>
      {mobileOpen && (
        <div className="cq-sidebar-overlay" onClick={() => setMobileOpen(false)} />
      )}
      <aside
        className={`cq-sidebar${collapsed ? ' is-collapsed' : ''}${mobileOpen ? ' is-mobile-open' : ''}`}
      >
        <div className="cq-sidebar-brand">
          <span className="cq-sidebar-brand-mark">知</span>
          <div className="cq-sidebar-brand-text">
            <span className="cq-sidebar-brand-name">知题 AI</span>
            <span className="cq-sidebar-brand-sub">教育 AI 学习助手</span>
          </div>
          <button
            type="button"
            className="cq-sidebar-collapse"
            title={collapsed ? '展开侧栏' : '折叠侧栏'}
            aria-label={collapsed ? '展开侧栏' : '折叠侧栏'}
            onClick={toggleCollapsed}
          >
            <span className="cq-sidebar-toggle-glyph" aria-hidden="true" />
          </button>
        </div>

        <div className="cq-sidebar-actions">
          <button
            type="button"
            className="cq-side-button is-primary"
            title="新建对话"
            onClick={() => {
              navigate('/')
              window.setTimeout(() => {
                window.dispatchEvent(new CustomEvent('cq:focus-composer'))
              }, 60)
            }}
          >
            <PlusOutlined />
            <span className="cq-side-button-label">新建对话</span>
          </button>
          <button
            type="button"
            className="cq-side-button"
            title="新建项目"
            onClick={() => setProjectModalOpen(true)}
          >
            <FolderAddOutlined />
            <span className="cq-side-button-label">新建项目</span>
          </button>
          <button
            type="button"
            className="cq-side-button"
            title="搜索"
            onClick={() => setSearchOpen((prev) => !prev)}
          >
            <SearchOutlined />
            <span className="cq-side-button-label">搜索</span>
          </button>
        </div>

        {searchOpen && !collapsed && (
          <div className="cq-sidebar-search">
            <Input
              autoFocus
              allowClear
              size="small"
              prefix={<SearchOutlined />}
              placeholder="搜索项目或对话"
              value={searchText}
              onChange={(event) => setSearchText(event.target.value)}
            />
          </div>
        )}

        <div className="cq-sidebar-tree">
          {!collapsed && <div className="cq-tree-section-label">我的空间</div>}
          {loading && !projects.length ? (
            <div className="cq-tree-empty"><Spin size="small" /></div>
          ) : error && !projects.length ? (
            <div className="cq-tree-empty">
              {error}
              <Button type="link" size="small" onClick={() => void refreshTree()}>
                重试
              </Button>
            </div>
          ) : filteredProjects.length === 0 ? (
            <div className="cq-tree-empty">
              {searchText ? '没有匹配的项目或对话' : '暂无项目，点击「新建项目」开始'}
            </div>
          ) : filteredProjects.map((project) => {
            const sessions = projectSessions(project.id)
            const open = isProjectExpanded(project.id) || Boolean(searchText.trim())
            const activeProject = route.parts[0] === 'project' && route.parts[1] === project.id
            return (
              <div className="cq-tree-project" key={project.id}>
                <div className={`cq-tree-project-row${activeProject ? ' is-active' : ''}`}>
                  {!collapsed && (
                    <button
                      type="button"
                      className="cq-tree-toggle"
                      aria-label={open ? '收起项目' : '展开项目'}
                      onClick={() => toggleProject(project.id)}
                    >
                      {open ? <CaretDownOutlined /> : <CaretRightOutlined />}
                    </button>
                  )}
                  <button
                    type="button"
                    className="cq-tree-project-link"
                    title={project.name}
                    aria-label={`打开项目 ${project.name}`}
                    onClick={() => navigate(`/project/${encodeURIComponent(project.id)}`)}
                  >
                    {open ? <FolderOpenOutlined /> : <FolderOutlined />}
                    {!collapsed && <span className="cq-tree-project-name">{project.name}</span>}
                  </button>
                  {!collapsed && (
                    <div className="cq-tree-row-actions">
                      <button
                        type="button"
                        className="cq-tree-icon-btn"
                        title="在此项目新建对话"
                        aria-label={`在项目 ${project.name} 新建对话`}
                        onClick={() => void newSessionInProject(project)}
                      >
                        <PlusOutlined />
                      </button>
                      <Dropdown menu={projectMenu(project)} trigger={['click']}>
                        <button type="button" className="cq-tree-icon-btn" title="更多操作" aria-label={`项目 ${project.name} 更多操作`}>
                          <MoreOutlined />
                        </button>
                      </Dropdown>
                    </div>
                  )}
                </div>
                {!collapsed && open && (
                  <div className="cq-tree-sessions">
                    {sessions.length === 0 ? (
                      <div className="cq-tree-empty">该项目暂无对话</div>
                    ) : sessions.map((session) => (
                      <div
                        key={session.session_id}
                        className={`cq-tree-session${activeSessionId === session.session_id ? ' is-active' : ''}`}
                      >
                        <button
                          type="button"
                          className="cq-tree-session-link"
                          title={sessionTitle(session)}
                          onClick={() => navigate(`/chat/${encodeURIComponent(session.session_id)}`)}
                        >
                          <span className="cq-tree-session-title">{sessionTitle(session)}</span>
                        </button>
                        <div className="cq-tree-row-actions">
                          <Dropdown menu={sessionMenu(project, session)} trigger={['click']}>
                            <button type="button" className="cq-tree-icon-btn" title="对话操作" aria-label={`${sessionTitle(session)} 对话操作`}>
                              <MoreOutlined />
                            </button>
                          </Dropdown>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )
          })}
        </div>

        <nav className="cq-sidebar-bottom">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.key}
              type="button"
              title={item.label}
              aria-label={item.label}
              className={`cq-nav-item${route.path === item.path || (item.key === 'settings' && settingsOpen) ? ' is-active' : ''}`}
              onClick={() => {
                if (item.key === 'settings') onOpenSettings()
                else navigate(item.path)
              }}
            >
              {item.icon}
              <span className="cq-nav-label">{item.label}</span>
              {item.key === 'messages' && messagesUnread > 0 && (
                <span className="cq-nav-badge" aria-label={`${messagesUnread} 条未读`}>
                  {messagesUnread > 99 ? '99+' : messagesUnread}
                </span>
              )}
            </button>
          ))}
          <div className="cq-sidebar-account">
            <button
              type="button"
              className="cq-sidebar-account-main"
              title="查看个人资料"
              aria-label="查看个人资料"
              onClick={onOpenProfile}
            >
              <span className="cq-sidebar-account-avatar">{initial}</span>
              <span className="cq-sidebar-account-info">
                <span className="cq-sidebar-account-name" title={displayName}>{displayName}</span>
                <span className="cq-sidebar-account-grade" title={gradeText}>{gradeText}</span>
              </span>
            </button>
            <button
              type="button"
              className="cq-tree-icon-btn"
              title={theme === 'dark' ? '切换浅色' : '切换深色'}
              aria-label="切换主题"
              onClick={onToggleTheme}
            >
              {theme === 'dark' ? <SunOutlined /> : <MoonOutlined />}
            </button>
            <button
              type="button"
              className="cq-tree-icon-btn"
              title="退出登录"
              aria-label="退出登录"
              onClick={logout}
            >
              <LogoutOutlined />
            </button>
          </div>
        </nav>
      </aside>

      <main className="cq-main">{children}</main>

      <Modal
        title="新建项目"
        open={projectModalOpen}
        onCancel={() => setProjectModalOpen(false)}
        onOk={() => void submitCreateProject()}
        confirmLoading={projectSaving}
        okText="创建"
        cancelText="取消"
        destroyOnHidden
      >
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-project-name">项目名称</label>
          <div className="cq-login-input">
            <input
              id="cq-project-name"
              value={projectName}
              maxLength={120}
              placeholder="例如：高一数学期末复习"
              onChange={(event) => setProjectName(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') void submitCreateProject()
              }}
            />
          </div>
        </div>
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-project-desc">项目说明（可选）</label>
          <div className="cq-login-input">
            <input
              id="cq-project-desc"
              value={projectDescription}
              maxLength={500}
              placeholder="简单描述这个项目的用途"
              onChange={(event) => setProjectDescription(event.target.value)}
            />
          </div>
        </div>
      </Modal>

      <Modal
        title={renameTarget?.type === 'project' ? '重命名项目' : '重命名对话'}
        open={Boolean(renameTarget)}
        onCancel={() => setRenameTarget(null)}
        onOk={() => void submitRename()}
        confirmLoading={renameSaving}
        okText="保存"
        cancelText="取消"
        destroyOnHidden
      >
        <div className="cq-login-field">
          <label className="cq-login-label" htmlFor="cq-rename-input">名称</label>
          <div className="cq-login-input">
            <input
              id="cq-rename-input"
              autoFocus
              value={renameTarget?.value || ''}
              maxLength={120}
              onChange={(event) => setRenameTarget((prev) => (
                prev ? { ...prev, value: event.target.value } : prev
              ))}
              onKeyDown={(event) => {
                if (event.key === 'Enter') void submitRename()
              }}
            />
          </div>
        </div>
      </Modal>
    </div>
  )
}
