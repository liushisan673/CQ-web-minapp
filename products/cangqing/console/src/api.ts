/** 控制台 API 客户端（同源 /api，由产品服务 8101 提供）。 */
import type {
  AuditPage,
  AuditParams,
  AppUser,
  AuthSession,
  DirectoryUser,
  Department,
  DepartmentMember,
  Tenant,
  ChannelAccount,
  ChannelAccountGrant,
  ChannelAccountMember,
  ChannelConnectPayload,
  ChannelDepartmentBinding,
  ChannelDepartmentStatusResponse,
  ChannelIdentity,
  ChannelOrgSyncResult,
  ChannelInfo,
  ChannelMessage,
  ChannelSessionItem,
  ChatResult,
  ConnectorInfo,
  ConnectorTool,
  ProjectFile,
  ProjectFileVersion,
  ProjectInfo,
  ProjectMember,
  ProjectSession,
  ProjectTeamMember,
  SessionMessage,
  Skill,
  SkillDependency,
  SkillRevision,
  SkillRunLog,
  SkillTestRun,
  SkillUserOverride,
  TeamRun,
  UsageSummary,
  Employee,
  EmployeeDetail,
  EmployeeList,
  ImportResult,
  KnowledgeSearchResult,
  KnowledgeSources,
  KnowledgeDocument,
  KnowledgeDocumentsPage,
  KnowledgeDocumentDetail,
  KnowledgeFolder,
  RetrievalSettings,
  RetrievalTestResult,
  LicenseStatus,
  LoginResponse,
  MeResponse,
  SsoProvider,
  UserDepartment,
  RoleInfo,
  PermissionInfo,
  DataScopeOption,
  UserRolesPayload,
  UserOverview,
  UserImportResult,
  ModelProvider,
  ModelProviderInput,
  ModelStatus,
  ModelTemplate,
  MarketSkill,
  SkillGeneration,
  GovernanceDashboard,
  GovernanceTrace,
  GovernanceReview,
  GovernanceEvalDataset,
  GovernanceEvalCase,
  GovernanceEvalRun,
  GovernanceEvalResult,
  ExternalSkillRecord,
} from './types'

export class ApiError extends Error {
  status: number
  retryAfter?: number

  constructor(message: string, status: number, retryAfter?: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.retryAfter = retryAfter
  }
}

function query(params: object): string {
  const sp = new URLSearchParams()
  for (const [key, value] of Object.entries(params as Record<string, unknown>)) {
    if (value === undefined || value === null || value === '') continue
    sp.set(key, String(value))
  }
  const text = sp.toString()
  return text ? `?${text}` : ''
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const startedAt = performance.now()
  // 控制台保留通用 Diff 审查：后端据此不自动接受最终交付文档（消费端才自动入库）。
  const headers = new Headers(init?.headers || {})
  if (!headers.has('X-CQ-Client')) headers.set('X-CQ-Client', 'console')
  try {
    const response = await fetch(path, { ...init, headers })
    const raw = await response.text()
    let data: unknown = null
    if (raw) {
      try {
        data = JSON.parse(raw)
      } catch {
        data = raw
      }
    }
    if (!response.ok) {
      if (response.status === 401 && !path.startsWith('/api/auth/login') && typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('cq:unauthorized'))
      }
      const detail =
        data && typeof data === 'object' && 'detail' in data
          ? (data as { detail: unknown }).detail
          : data
      const retryAfterRaw = Number(response.headers.get('Retry-After'))
      const retryAfter = response.status === 429
        && Number.isFinite(retryAfterRaw) && retryAfterRaw > 0
        ? Math.ceil(retryAfterRaw)
        : undefined
      throw new ApiError(
        typeof detail === 'string' && detail.trim() ? detail : `HTTP ${response.status}`,
        response.status,
        retryAfter,
      )
    }
    return data as T
  } finally {
    // 开发态记录全部接口耗时；生产只告警慢请求，便于定位首屏卡顿
    const cost = Math.round(performance.now() - startedAt)
    if (import.meta.env.DEV || cost >= 400) {
      const line = `[api] ${path} ${cost}ms`
      if (cost >= 800) console.warn(line)
      else console.debug(line)
    }
  }
}

function json(body: unknown): RequestInit {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

// docs/63 T1.2：单员工项目对话默认走新 Core；保留 legacy 回退用于灰度排障。
const CORE_CHAT_ENABLED = import.meta.env.VITE_CQ_CHAT_TRANSPORT !== 'legacy'
const CORE_RUN_STORAGE_PREFIX = 'cq:core-run:'

type CoreRunState = {
  runId: string
  approvalId?: string
  employeeId: string
  lastEventId?: string
}

function coreRunKey(sessionId: string): string {
  return `${CORE_RUN_STORAGE_PREFIX}${sessionId}`
}

const coreRuns = new Map<string, CoreRunState>()

function rememberCoreRun(sessionId: string, state: CoreRunState): void {
  coreRuns.set(sessionId, state)
  const raw = JSON.stringify(state)
  try {
    sessionStorage.setItem(coreRunKey(sessionId), raw)
  } catch {
    // 浏览器禁用 sessionStorage 时仍保留当前页面内的恢复能力。
  }
  try {
    // 同时落 localStorage：刷新/新标签页/会话存储被清理时仍能接续运行并回放事件。
    localStorage.setItem(coreRunKey(sessionId), raw)
  } catch {
    // localStorage 不可用不影响页面内恢复
  }
}

function currentCoreRun(sessionId: string): CoreRunState | undefined {
  const inMemory = coreRuns.get(sessionId)
  if (inMemory) return inMemory
  let raw: string | null = null
  try {
    raw = sessionStorage.getItem(coreRunKey(sessionId))
  } catch {
    raw = null
  }
  if (!raw) {
    try {
      raw = localStorage.getItem(coreRunKey(sessionId))
    } catch {
      raw = null
    }
  }
  if (!raw) return undefined
  try {
    const parsed = JSON.parse(raw) as CoreRunState
    if (!parsed.runId || !parsed.employeeId) return undefined
    coreRuns.set(sessionId, parsed)
    return parsed
  } catch {
    return undefined
  }
}

function forgetCoreRun(sessionId: string): void {
  coreRuns.delete(sessionId)
  try {
    sessionStorage.removeItem(coreRunKey(sessionId))
  } catch {
    // ignore
  }
  try {
    localStorage.removeItem(coreRunKey(sessionId))
  } catch {
    // ignore
  }
}

type TeamStartBody = {
  text: string
  specialist_ids: string[]
  budget_tokens?: number
  max_parallel?: number
  session_id?: string
  record_user?: boolean
}

function newIdempotencyKey(): string {
  return globalThis.crypto?.randomUUID?.() || `cq-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

async function coreTeamSnapshot(projectId: string, runId: string): Promise<TeamRun> {
  const result = await request<{ run: TeamRun }>(
    `/api/projects/${encodeURIComponent(projectId)}/team/runs/${encodeURIComponent(runId)}`,
  )
  return result.run
}

async function waitForCoreTeam(projectId: string, runId: string): Promise<TeamRun> {
  const deadline = Date.now() + 900_000
  while (Date.now() < deadline) {
    const run = await request<{
      status: string; approval_id?: string; error?: { message?: string }
    }>(`/api/runs/${encodeURIComponent(runId)}`)
    if (run.status === 'waiting_approval') return coreTeamSnapshot(projectId, runId)
    if (['completed', 'failed', 'cancelled'].includes(run.status)) {
      return coreTeamSnapshot(projectId, runId)
    }
    await new Promise((resolve) => window.setTimeout(resolve, 500))
  }
  throw new Error('等待团队任务结束超时，请稍后刷新查看')
}

async function startCoreTeam(
  projectId: string,
  body: TeamStartBody,
): Promise<{ detail: string; run: TeamRun }> {
  if (!body.session_id) throw new Error('团队任务缺少会话')
  const project = await request<{ project: ProjectInfo }>(
    `/api/projects/${encodeURIComponent(projectId)}`,
  )
  const run = await request<{ run_id: string }>('/api/runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'Idempotency-Key': newIdempotencyKey() },
    body: JSON.stringify({
      project_id: projectId,
      session_id: body.session_id,
      employee_id: project.project.employee_id,
      message: body.text,
      team: {
        supervisor_id: project.project.employee_id,
        specialist_ids: body.specialist_ids,
        budget_tokens: body.budget_tokens,
        max_parallel: body.max_parallel,
        ...(body.record_user === false ? { record_user: false } : {}),
      },
    }),
  })
  // 团队 run 使用独立 team_run.id（与 Core run_id 相同），不占用普通聊天的
  // coreRuns[session]，避免同一会话中两种运行互相覆盖停止与审批状态。
  // planner 可能先运行数十秒；快照创建前持续等待，不能把正常规划误判为失败。
  for (let attempt = 0; attempt < 1800; attempt += 1) {
    try {
      const snapshot = await coreTeamSnapshot(projectId, run.run_id)
      return { detail: 'ok', run: snapshot }
    } catch {
      // 规划尚未写入 team_run；继续等待，同时检查 Core 是否已失败。
      if (attempt % 20 === 19) {
        const status = await request<{ status: string; error?: { message?: string } }>(
          `/api/runs/${encodeURIComponent(run.run_id)}`,
        )
        if (status.status === 'failed') {
          throw new Error(status.error?.message || '团队规划或执行失败')
        }
      }
      await new Promise((resolve) => window.setTimeout(resolve, 500))
    }
  }
  throw new Error('等待团队规划超时，请稍后刷新查看')
}

async function confirmCoreTeam(
  projectId: string, run: TeamRun, taskId: string, answer: string,
): Promise<{ detail: string; run: TeamRun }> {
  const approvalId = `team-task:${taskId}`
  await request(`/api/runs/${encodeURIComponent(run.id)}/resume`, json({
    approval_id: approvalId,
    decision: 'approved',
    input: { answer },
  }))
  const snapshot = await waitForCoreTeam(projectId, run.id)
  return { detail: 'ok', run: snapshot }
}

async function cancelCoreTeam(projectId: string, run: TeamRun): Promise<TeamRun> {
  await request(`/api/runs/${encodeURIComponent(run.id)}/cancel`, json({ reason: 'user stopped team' }))
  let snapshot = await coreTeamSnapshot(projectId, run.id)
  for (let attempt = 0; attempt < 100 && snapshot.status !== 'cancelled'; attempt += 1) {
    await new Promise((resolve) => window.setTimeout(resolve, 100))
    snapshot = await coreTeamSnapshot(projectId, run.id)
  }
  return snapshot
}

async function responseDetail(response: Response): Promise<string> {
  try {
    const data = await response.json()
    return typeof data?.detail === 'string' ? data.detail : `HTTP ${response.status}`
  } catch {
    return `HTTP ${response.status}`
  }
}

async function streamCoreChat(
  runId: string,
  sessionId: string,
  employeeId: string,
  onDelta?: (text: string, turn: number) => void,
  onToolEvent?: (phase: 'started' | 'finished', data: Record<string, any>) => void,
  options?: { fromStart?: boolean },
): Promise<ChatResult> {
  const current = currentCoreRun(sessionId)
  // 页面刷新/重进后前端状态已重建：必须从 run 事件流起点回放，
  // 否则会跳过已生成的正文/工具事件，直到终态落库才一次性显示。
  const replayFromStart = Boolean(options?.fromStart)
  if (replayFromStart && current) {
    current.lastEventId = undefined
    rememberCoreRun(sessionId, current)
  }
  const response = await fetch(`/api/runs/${encodeURIComponent(runId)}/events`, {
    headers: !replayFromStart && current?.lastEventId
      ? { 'Last-Event-ID': current.lastEventId }
      : undefined,
    signal: AbortSignal.timeout(900_000),
  })
  if (!response.ok) throw new Error(await responseDetail(response))
  if (!response.body) throw new Error('浏览器不支持 SSE 响应流')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let finalText = ''
  let auditIds: string[] = []
  let meta: Record<string, any> = {}
  let eventCount = 0
  const coreEvents: Array<Record<string, any>> = []
  const coreArtifacts: Array<Record<string, any>> = []

  const result = (
    status: ChatResult['status'],
    interrupts: Array<Record<string, any>> = [],
    extra: Record<string, any> = {},
  ): ChatResult => ({
    employee_id: employeeId,
    session_id: sessionId,
    status,
    final_text: finalText || null,
    interrupts,
    event_ids: auditIds,
    event_count: eventCount,
    cancelled: Boolean(extra.cancelled),
    meta: {
      ...meta,
      core_run_id: runId,
      core_events: coreEvents,
      core_artifacts: coreArtifacts,
      ...extra,
    },
  })

  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const blocks = buffer.split(/\r?\n\r?\n/)
      buffer = blocks.pop() || ''
      for (const block of blocks) {
        const lines = block.split(/\r?\n/)
        const eventId = lines.find((line) => line.startsWith('id:'))?.slice(3).trim()
        if (eventId && current) {
          current.lastEventId = eventId
          rememberCoreRun(sessionId, current)
        }
        const dataLines = lines
          .filter((line) => line.startsWith('data:'))
          .map((line) => line.slice(5).trimStart())
        if (!dataLines.length) continue
        let event: Record<string, any>
        try {
          event = JSON.parse(dataLines.join('\n'))
        } catch {
          continue
        }
        eventCount += 1
        const type = String(event.type || '')
        const data = event.data && typeof event.data === 'object' ? event.data : event
        if (['tool_call_started', 'tool_result', 'artifact_created'].includes(type)) {
          coreEvents.push({ ...data, type, event_id: eventId, ts: event.ts })
        }
        if (type === 'tool_call_started') {
          onToolEvent?.('started', data)
        } else if (type === 'tool_result') {
          onToolEvent?.('finished', data)
        }
        if (type === 'artifact_created') {
          coreArtifacts.push(data)
        }
        if (type === 'model_delta' && data.text) {
          onDelta?.(String(data.text), Number(data.turn) || 0)
        }
        if (type === 'model_message' && data.text) {
          finalText = String(data.text)
        } else if (type === 'approval_required') {
          const approvalId = String(data.approval_id || '')
          if (current) {
            current.approvalId = approvalId
            rememberCoreRun(sessionId, current)
          }
          const interrupts = Array.isArray(data.interrupts) && data.interrupts.length
            ? data.interrupts
            : [{ ...data, approval_id: approvalId }]
          await reader.cancel().catch(() => undefined)
          return result('interrupted', interrupts)
        } else if (type === 'run_finished') {
          const status = String(data.status || 'completed')
          auditIds = Array.isArray(data.audit_ids) ? data.audit_ids.map(String) : []
          meta = data.meta && typeof data.meta === 'object' ? data.meta : {}
          await reader.cancel().catch(() => undefined)
          if (status === 'failed') throw new Error(String(data.message || 'Core 运行失败'))
          forgetCoreRun(sessionId)
          return result('completed', [], status === 'cancelled' ? { cancelled: true } : {})
        } else if (type === 'error') {
          throw new Error(String(data.message || data.code || 'Core 运行失败'))
        }
      }
    }
  } finally {
    reader.releaseLock()
  }
  // 连接提前结束但未收到终态：查询一次 run，避免把未知状态显示为成功。
  const run = await request<{ status: string; error?: { message?: string } }>(
    `/api/runs/${encodeURIComponent(runId)}`,
  )
  if (run.status === 'waiting_approval') {
    return result('interrupted', [{ approval_id: current?.approvalId || '' }])
  }
  if (run.status === 'cancelled') {
    forgetCoreRun(sessionId)
    return result('completed', [], { cancelled: true })
  }
  if (run.status !== 'completed') {
    throw new Error(run.error?.message || `Core 运行尚未结束：${run.status}`)
  }
  forgetCoreRun(sessionId)
  return result('completed')
}

async function coreChat(body: {
  employee_id: string
  chat_id: string
  user_id: string
  text: string
  session_id?: string
  project_id?: string
  mentions?: string[]
  attachments?: string[]
  reasoning_effort?: string
  onDelta?: (text: string, turn: number) => void
  onToolEvent?: (phase: 'started' | 'finished', data: Record<string, any>) => void
}): Promise<ChatResult> {
  const sessionId = body.session_id || body.chat_id
  let projectId = body.project_id
  if (projectId === undefined) {
    const messages = await request<{ project_id?: string }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/messages`,
    )
    projectId = messages.project_id || ''
    if (!projectId) throw new Error('会话未关联项目，无法启动 Core 运行')
  }
  const run = await request<{ run_id: string }>('/api/runs', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Idempotency-Key': newIdempotencyKey(),
    },
    body: JSON.stringify({
      project_id: projectId,
      session_id: sessionId,
      employee_id: body.employee_id,
      message: body.text,
      mentions: body.mentions,
      reasoning_effort: body.reasoning_effort,
      ...(body.attachments?.length ? { attachments: body.attachments } : {}),
    }),
    signal: AbortSignal.timeout(900_000),
  })
  rememberCoreRun(sessionId, { runId: run.run_id, employeeId: body.employee_id })
  return streamCoreChat(
    run.run_id, sessionId, body.employee_id, body.onDelta, body.onToolEvent,
  )
}

export const api = {
  authMe: () => request<MeResponse>('/api/auth/me'),

  login: (username: string, password: string, tenantId?: string) =>
    request<LoginResponse>('/api/auth/login', json({
      username, password, ...(tenantId ? { tenant_id: tenantId } : {}),
    })),

  authUsers: (params: { department_id?: string; include_children?: boolean; keyword?: string } = {}) => {
    const query = new URLSearchParams()
    if (params.department_id) query.set('department_id', params.department_id)
    if (params.include_children !== undefined) query.set('include_children', String(params.include_children))
    if (params.keyword) query.set('keyword', params.keyword)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return request<{ items: DirectoryUser[]; total: number }>(`/api/auth/users${suffix}`)
  },

  createAuthUser: (body: {
    username: string
    password: string
    role: string
    display_name?: string
    email?: string
    mobile?: string
    title?: string
    department_id?: string
    department_ids?: string[]
  }) =>
    request<{ detail: string; user: DirectoryUser }>('/api/auth/users', json(body)),

  updateAuthUser: (username: string, body: {
    role?: string
    status?: string
    password?: string
    display_name?: string
    email?: string
    mobile?: string
    title?: string
  }) =>
    request<{ detail: string; user: DirectoryUser }>(
      `/api/auth/users/${encodeURIComponent(username)}`,
      { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) },
    ),

  setUserDepartments: (username: string, items: Array<{
    dept_id: string
    is_primary?: boolean
    position?: string
  }>) =>
    request<{
      detail: string
      user_id: string
      username: string
      department_id: string
      departments: UserDepartment[]
    }>(
      `/api/auth/users/${encodeURIComponent(username)}/departments`,
      { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ items }) },
    ),

  unlockAuthUserLogin: (username: string) =>
    request<{ detail: string; deleted_attempts: number }>(
      `/api/auth/users/${encodeURIComponent(username)}/unlock-login`,
      { method: 'POST' },
    ),

  deleteAuthUser: (username: string) =>
    request<{ detail: string }>(
      `/api/auth/users/${encodeURIComponent(username)}`,
      { method: 'DELETE' },
    ),

  forceLogoutAuthUser: (username: string) =>
    request<{ detail: string; revoked: number }>(
      `/api/auth/users/${encodeURIComponent(username)}/sessions`,
      { method: 'DELETE' },
    ),

  authSessions: () =>
    request<{ items: AuthSession[] }>('/api/auth/sessions'),

  revokeAuthSession: (sessionId: string) =>
    request<{ detail: string }>(
      `/api/auth/sessions/${encodeURIComponent(sessionId)}`,
      { method: 'DELETE' },
    ),

  revokeOtherSessions: () =>
    request<{ detail: string; revoked: number }>(
      '/api/auth/sessions/revoke-others',
      { method: 'POST' },
    ),

  tenants: () => request<{ items: Tenant[]; total: number }>('/api/tenants'),

  createTenant: (body: {
    tenant_id: string
    name?: string
    plan?: string
    data_plane?: 'shared' | 'dedicated'
    note?: string
    admin_username: string
    admin_password: string
  }) => request<{ detail: string; tenant: Tenant }>('/api/tenants', json(body)),

  suspendTenant: (tenantId: string) =>
    request<{ detail: string; tenant: Tenant; revoked: number }>(
      `/api/tenants/${encodeURIComponent(tenantId)}/suspend`,
      { method: 'POST' },
    ),

  resumeTenant: (tenantId: string) =>
    request<{ detail: string; tenant: Tenant; revoked: number }>(
      `/api/tenants/${encodeURIComponent(tenantId)}/resume`,
      { method: 'POST' },
    ),

  deleteTenant: (tenantId: string) =>
    request<{ detail: string; tenant: Tenant; revoked: number }>(
      `/api/tenants/${encodeURIComponent(tenantId)}`,
      { method: 'DELETE' },
    ),

  handoverTenantAdmin: (tenantId: string, body: { username: string; password: string }) =>
    request<{ detail: string; admin: string; revoked: number }>(
      `/api/tenants/${encodeURIComponent(tenantId)}/admin`,
      json(body),
    ),

  departments: () =>
    request<{ items: Department[]; flat: Department[]; total: number }>('/api/departments'),

  createDepartment: (body: {
    dept_id: string
    name: string
    parent_id?: string
    sort_order?: number
    external_id?: string
    manager_user_id?: string
    manager_username?: string
  }) => request<{ detail: string; department: Department }>('/api/departments', json(body)),

  updateDepartment: (deptId: string, body: {
    name?: string
    parent_id?: string
    sort_order?: number
    status?: 'active' | 'disabled'
    external_id?: string
    manager_user_id?: string
    manager_username?: string
  }) => request<{ detail: string; department: Department }>(
    `/api/departments/${encodeURIComponent(deptId)}`,
    { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) },
  ),

  departmentMembers: (deptId: string, includeChildren = false) =>
    request<{ items: DepartmentMember[]; total: number }>(
      `/api/departments/${encodeURIComponent(deptId)}/members?include_children=${includeChildren}`,
    ),

  addDepartmentMember: (deptId: string, body: {
    user_id?: string
    username?: string
    is_primary?: boolean
    position?: string
  }) => request<{ detail: string; member: DepartmentMember }>(
    `/api/departments/${encodeURIComponent(deptId)}/members`,
    json(body),
  ),

  removeDepartmentMember: (deptId: string, identifier: string) =>
    request<{ detail: string }>(
      `/api/departments/${encodeURIComponent(deptId)}/members/${encodeURIComponent(identifier)}`,
      { method: 'DELETE' },
    ),

  deleteDepartment: (deptId: string) =>
    request<{ detail: string }>(
      `/api/departments/${encodeURIComponent(deptId)}`,
      { method: 'DELETE' },
    ),

  importDepartments: (body: {
    departments?: Array<Record<string, unknown>>
    members?: Array<Record<string, unknown>>
    csv?: string
    dry_run?: boolean
  }) => request<{
    detail: string
    dry_run: boolean
    errors: string[]
    departments: { created: number; updated: number }
    members: number
  }>('/api/departments/import', json(body)),

  assignUserDepartment: (username: string, departmentId: string) =>
    request<{ detail: string; username: string; department_id: string }>(
      `/api/auth/users/${encodeURIComponent(username)}/department`,
      json({ department_id: departmentId }),
    ),

  authzPermissions: () =>
    request<{ items: PermissionInfo[]; data_scopes: DataScopeOption[] }>(
      '/api/authz/permissions',
    ),

  authzRoles: () =>
    request<{ items: RoleInfo[] }>('/api/authz/roles'),

  createRole: (body: {
    role_id: string
    name: string
    description?: string
    data_scope: string
    permissions: string[]
  }) => request<{ detail: string; role: RoleInfo }>('/api/authz/roles', json(body)),

  updateRole: (roleId: string, body: {
    name?: string
    description?: string
    data_scope?: string
    permissions?: string[]
  }) => request<{ detail: string; role: RoleInfo }>(
    `/api/authz/roles/${encodeURIComponent(roleId)}`,
    { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) },
  ),

  deleteRole: (roleId: string) =>
    request<{ detail: string }>(`/api/authz/roles/${encodeURIComponent(roleId)}`, {
      method: 'DELETE',
    }),

  userRoles: (username: string) =>
    request<UserRolesPayload>(
      `/api/authz/users/${encodeURIComponent(username)}/roles`,
    ),

  setUserRoles: (username: string, items: Array<{
    role_id: string
    scope_type: 'company' | 'department'
    scope_id?: string
  }>) =>
    request<UserRolesPayload>(
      `/api/authz/users/${encodeURIComponent(username)}/roles`,
      { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ items }) },
    ),

  userOverview: (username: string) =>
    request<UserOverview>(
      `/api/authz/users/${encodeURIComponent(username)}/overview`,
    ),

  importAuthUsers: (body: {
    departments?: Array<Record<string, unknown>>
    users: Array<Record<string, unknown>>
    dry_run?: boolean
  }) =>
    request<UserImportResult>('/api/auth/users/import', json(body)),

  logout: () => request<{ detail: string }>('/api/auth/logout', { method: 'POST' }),

  ssoProviders: () => request<{ items: SsoProvider[] }>('/api/auth/sso/providers'),

  ssoLogin: (providerId: string, username: string, password: string) =>
    request<LoginResponse>(`/api/auth/sso/${encodeURIComponent(providerId)}/login`, json({
      username, password,
    })),

  employees: () => request<EmployeeList>('/api/employees'),

  employee: (employeeId: string) =>
    request<EmployeeDetail>(`/api/employees/${encodeURIComponent(employeeId)}`),

  createEmployee: (body: {
    employee_id: string
    name: string
    industry?: string
    capability?: string
    system_prompt: string
    onboarding?: string
    taboos?: string[]
  }) => request<ImportResult>('/api/employees', json(body)),

  updateEmployeePrompt: (
    employeeId: string,
    body: { system_prompt: string; onboarding: string },
  ) =>
    request<{ employee: Employee; official: Record<string, unknown> }>(
      `/api/employees/${encodeURIComponent(employeeId)}/prompt`,
      { ...json(body), method: 'PUT' },
    ),

  importPack: (file: File, employeeId?: string) => {
    const form = new FormData()
    form.append('file', file)
    if (employeeId?.trim()) form.append('employee_id', employeeId.trim())
    return request<ImportResult>('/api/employees/import', {
      method: 'POST',
      body: form,
    })
  },

  importDemo: () =>
    request<ImportResult>('/api/employees/import-demo', { method: 'POST' }),

  setEmployeeStatus: (employeeId: string, status: 'active' | 'offboarded' | 'suspended') =>
    request<{ employee: EmployeeList['items'][number] }>(
      `/api/employees/${encodeURIComponent(employeeId)}/status`,
      json({ status }),
    ),

  updateEmployeeCapability: (employeeId: string, capability: string) =>
    request<{ employee: Employee }>(
      `/api/employees/${encodeURIComponent(employeeId)}`,
      { ...json({ capability }), method: 'PATCH' },
    ),

  license: () => request<LicenseStatus>('/api/license'),

  modelStatus: () => request<ModelStatus>('/api/model/status'),

  modelTemplates: () => request<{ items: ModelTemplate[]; total: number }>('/api/models/templates'),

  modelProviders: () =>
    request<{ items: ModelProvider[]; total: number }>('/api/models/providers'),

  discoverModels: (body: { base_url: string; api_key?: string; provider_id?: string }) =>
    request<{ models: string[]; total: number }>('/api/models/discover', json(body)),

  createModelProvider: (body: ModelProviderInput) =>
    request<{ provider: ModelProvider }>('/api/models/providers', json(body)),

  updateModelProvider: (id: string, body: Partial<ModelProviderInput>) =>
    request<{ provider: ModelProvider }>(`/api/models/providers/${id}`, {
      ...json(body),
      method: 'PUT',
    }),

  deleteModelProvider: (id: string) =>
    request<{ detail: string }>(`/api/models/providers/${id}`, { method: 'DELETE' }),

  refreshModelModels: (id: string) =>
    request<{ provider_id: string; models: string[] }>(
      `/api/models/providers/${id}/refresh`,
      { method: 'POST' },
    ),

  testModelProvider: (id: string) =>
    request<{ ok: boolean; models: string[]; message: string }>(
      `/api/models/providers/${id}/test`,
      { method: 'POST' },
    ),

  setDefaultModel: (id: string, model?: string | null) =>
    request<{ provider: ModelProvider }>(`/api/models/providers/${id}/default`, {
      method: 'POST',
      ...json({ model: model ?? null }),
    }),

  knowledgeSources: (employeeId: string) =>
    request<KnowledgeSources>(
      `/api/knowledge/sources${query({ employee_id: employeeId })}`,
    ),

  knowledgeSearch: (employeeId: string, text: string, topK = 5) =>
    request<KnowledgeSearchResult>(
      '/api/knowledge/search',
      json({ employee_id: employeeId, query: text, top_k: topK }),
    ),

  knowledgeDocuments: (
    employeeId: string,
    folderId: string | null = '',
    page = 1,
    pageSize = 10,
    keyword = '',
  ) => {
    const params = new URLSearchParams({
      employee_id: employeeId,
      page: String(page),
      page_size: String(pageSize),
    })
    if (folderId !== null) params.set('folder_id', folderId)
    if (keyword.trim()) params.set('keyword', keyword.trim())
    return request<KnowledgeDocumentsPage>(`/api/knowledge/documents?${params.toString()}`)
  },

  knowledgeDocumentPreview: (docId: string, employeeId: string) => {
    const params = new URLSearchParams({ employee_id: employeeId })
    return request<KnowledgeDocumentDetail>(
      `/api/knowledge/documents/${encodeURIComponent(docId)}?${params.toString()}`,
    )
  },

  knowledgeDownload: async (docId: string, employeeId: string) => {
    const params = new URLSearchParams({ employee_id: employeeId })
    const path = `/api/knowledge/documents/${encodeURIComponent(docId)}/download?${params.toString()}`
    const response = await fetch(path)
    if (!response.ok) {
      let detail = `HTTP ${response.status}`
      try {
        const data = (await response.json()) as { detail?: unknown }
        if (typeof data?.detail === 'string' && data.detail.trim()) detail = data.detail
      } catch {
        // 非 JSON 错误响应时保留 HTTP 状态
      }
      throw new ApiError(detail, response.status)
    }
    return response.blob()
  },

  knowledgeFolders: (employeeId: string) =>
    request<{ items: KnowledgeFolder[]; total: number }>(
      `/api/knowledge/folders${query({ employee_id: employeeId })}`,
    ),

  createKnowledgeFolder: (employeeId: string, name: string, parentId = '') =>
    request<{ folder: KnowledgeFolder; items: KnowledgeFolder[] }>(
      '/api/knowledge/folders',
      json({ employee_id: employeeId, name, parent_id: parentId }),
    ),

  deleteKnowledgeFolder: (folderId: string, employeeId: string) => {
    const params = new URLSearchParams({ employee_id: employeeId })
    return request<{
      detail: string
      id: string
      parent_id: string
      deleted_folders: number
      moved_documents: number
    }>(
      `/api/knowledge/folders/${encodeURIComponent(folderId)}?${params.toString()}`,
      { method: 'DELETE' },
    )
  },

  moveKnowledgeDocument: (docId: string, employeeId: string, folderId = '') =>
    request<{ detail: string; id: string; filename: string; folder_id: string }>(
      `/api/knowledge/documents/${encodeURIComponent(docId)}/move`,
      json({ employee_id: employeeId, folder_id: folderId }),
    ),

  knowledgeUpload: async (employeeId: string, file: File, folderId = '') => {
    const body = new FormData()
    body.append('employee_id', employeeId)
    if (folderId) body.append('folder_id', folderId)
    body.append('file', file)
    return request<{ document: KnowledgeDocument; documents: KnowledgeDocument[]; indexed: number }>(
      '/api/knowledge/upload',
      { method: 'POST', body },
    )
  },

  knowledgeRebuild: (employeeId: string) =>
    request<{ employee_id: string; indexed: number; documents: KnowledgeDocument[] }>(
      '/api/knowledge/rebuild',
      json({ employee_id: employeeId }),
    ),

  knowledgeDelete: (docId: string) =>
    request<{ detail: string; employee_id: string; indexed: number }>(
      `/api/knowledge/documents/${encodeURIComponent(docId)}`,
      { method: 'DELETE' },
    ),

  retrievalSettings: () =>
    request<RetrievalSettings>('/api/knowledge/retrieval'),

  saveRetrievalSettings: (body: {
    embedding_provider: string
    embedding_model: string
    embedding_model_dir?: string
    embedding_max_tokens?: number
    embedding_base_url: string
    embedding_timeout: number
    vector_backend: string
    vector_url: string
    vector_timeout: number
    hybrid_enabled: boolean
    rerank_enabled: boolean
    rerank_api_url: string
    rerank_api_key?: string
    rerank_model: string
    rerank_timeout: number
  }) =>
    request<RetrievalSettings>('/api/knowledge/retrieval', {
      ...json(body),
      method: 'PUT',
    }),

  testRetrieval: () =>
    request<RetrievalTestResult>('/api/knowledge/retrieval/test', json({})),

  rebuildAllKnowledge: () =>
    request<{ employees: number; indexed: number; keyword_entries?: number }>(
      '/api/knowledge/rebuild-all',
      { method: 'POST' },
    ),

  skills: (employeeId: string) =>
    request<{ items: Skill[]; total: number }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills`,
    ),

  createSkill: (employeeId: string, body: { name: string; description: string; instruction: string; scope: string; execution_type?: string; execution_code?: string }) =>
    request<{ detail: string; skill: Skill }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills`,
      json(body),
    ),

  updateSkill: (employeeId: string, skillId: string, body: { name?: string; description?: string; instruction?: string; execution_type?: string; execution_code?: string }) =>
    request<{ detail: string; skill: Skill }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}`,
      { ...json(body), method: 'PUT' },
    ),

  deleteSkill: (employeeId: string, skillId: string) =>
    request<{ detail: string }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}`,
      { method: 'DELETE' },
    ),

  setSkillEnabled: (employeeId: string, skillId: string, enabled: boolean) =>
    request<{ detail: string; skill: Skill }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}/${enabled ? 'enable' : 'disable'}`,
      { method: 'POST' },
    ),

  skillRevisions: (employeeId: string, skillId: string) =>
    request<{ items: SkillRevision[] }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}/revisions`,
    ),

  rollbackSkill: (employeeId: string, skillId: string, revisionId: string) =>
    request<{ detail: string; skill: Skill }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}/rollback`,
      json({ revision_id: revisionId }),
    ),

  testSkill: (employeeId: string, skillId: string, input: string) =>
    request<{ detail: string; run: SkillTestRun }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}/test`,
      json({ input }),
    ),

  skillDependencies: (employeeId: string, skillId: string) =>
    request<{ items: SkillDependency[] }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}/dependencies`,
    ),

  installSkillDeps: (employeeId: string, skillId: string) =>
    request<{ detail: string; skill: Skill; install: { status: string; reused: boolean; venv?: string; log?: string } }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}/install`,
      { method: 'POST' },
    ),

  skillRuns: (employeeId: string, skillId: string) =>
    request<{ items: SkillRunLog[] }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}/runs`,
    ),

  setSkillDependencies: (employeeId: string, skillId: string, dependsOn: string[]) =>
    request<{ detail: string; items: SkillDependency[] }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}/dependencies`,
      { ...json({ depends_on: dependsOn }), method: 'PUT' },
    ),

  skillOverrides: (employeeId: string, skillId: string) =>
    request<{ items: SkillUserOverride[] }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}/overrides`,
    ),

  setSkillOverride: (employeeId: string, skillId: string, body: { user_id: string; enabled: boolean | null; instruction: string | null }) =>
    request<{ detail: string; override: SkillUserOverride }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}/overrides`,
      { ...json(body), method: 'PUT' },
    ),

  skillMarket: () => request<{ items: MarketSkill[] }>('/api/skills/market'),

  publishSkill: (employeeId: string, skillId: string, category = '通用') =>
    request<{ detail: string; market: MarketSkill }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/${encodeURIComponent(skillId)}/publish`,
      json({ category }),
    ),

  installSkill: (employeeId: string, marketId: string) =>
    request<{ detail: string; skill: Skill }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/market/install`,
      json({ market_id: marketId }),
    ),

  verifySkillMarket: (marketId: string) =>
    request<{ detail: string; sandbox_status: string; scan_result: string }>(
      `/api/skills/market/${encodeURIComponent(marketId)}/verify`,
      { method: 'POST' },
    ),

  approveSkillMarket: (marketId: string) =>
    request<{ detail: string; market: MarketSkill }>(
      `/api/skills/market/${encodeURIComponent(marketId)}/approve`,
      { method: 'POST' },
    ),

  installSkillsOffice: (employeeId: string) =>
    request<{ detail: string; skill: Skill }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/install-office`,
      { method: 'POST' },
    ),

  generateSkill: (employeeId: string, sourceText: string) =>
    request<{ detail: string; generation: SkillGeneration }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/generate`,
      json({ source_text: sourceText }),
    ),

  importSkills: async (employeeId: string, file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<{ detail: string; created: Skill[]; skipped: string[]; errors: string[] }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/import`,
      { method: 'POST', body },
    )
  },

  skillGenerations: (employeeId: string) =>
    request<{ items: SkillGeneration[] }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/generations`,
    ),

  approveSkillGeneration: (employeeId: string, generationId: string) =>
    request<{ detail: string; generation: SkillGeneration }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/generations/${encodeURIComponent(generationId)}/approve`,
      { method: 'POST' },
    ),

  rejectSkillGeneration: (employeeId: string, generationId: string) =>
    request<{ detail: string; generation: SkillGeneration }>(
      `/api/employees/${encodeURIComponent(employeeId)}/skills/generations/${encodeURIComponent(generationId)}/reject`,
      { method: 'POST' },
    ),

  importLicense: async (file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<{ detail: string; license: LicenseStatus }>('/api/license/import', {
      method: 'POST',
      body,
    })
  },

  connectors: () => request<{ items: ConnectorInfo[]; total: number }>('/api/connectors'),

  createConnector: (body: {
    name: string
    command?: string
    args?: string[]
    env?: Record<string, string> | null
    cwd?: string
    enabled: boolean
    timeout_seconds: number
    transport?: string
    url?: string
    headers?: Record<string, string> | null
    calls_per_minute?: number
  }) => request<{ detail: string; connector: ConnectorInfo }>('/api/connectors', json(body)),

  updateConnector: (
    name: string,
    body: {
      command?: string
      args?: string[]
      env?: Record<string, string> | null
      cwd?: string
      enabled: boolean
      timeout_seconds: number
      transport?: string
      url?: string
      headers?: Record<string, string> | null
      calls_per_minute?: number
    },
  ) =>
    request<{ detail: string; connector: ConnectorInfo }>(
      `/api/connectors/${encodeURIComponent(name)}`,
      { ...json(body), method: 'PUT' },
    ),

  deleteConnector: (name: string) =>
    request<{ detail: string }>(`/api/connectors/${encodeURIComponent(name)}`, {
      method: 'DELETE',
    }),

  testConnector: (name: string) =>
    request<{
      detail: string
      transport?: string
      calls_per_minute?: number
      quota_remaining?: number
      tools: ConnectorTool[]
    }>(
      `/api/connectors/${encodeURIComponent(name)}/test`,
      json({}),
    ),

  projects: (includeArchived = false) => request<{ items: ProjectInfo[]; total: number }>(
    `/api/projects${query({ include_archived: includeArchived ? true : undefined })}`,
  ),

  projectInfo: (projectId: string) => request<{ project: ProjectInfo; role: string }>(
    `/api/projects/${encodeURIComponent(projectId)}`,
  ),

  createProject: (body: { name: string; description: string; employee_id?: string }) =>
    request<{ detail: string; project: ProjectInfo }>('/api/projects', json(body)),

  updateProject: (projectId: string, body: { name?: string; description?: string; status?: string; pinned?: boolean }) =>
    request<{ detail: string; project: ProjectInfo }>(
      `/api/projects/${encodeURIComponent(projectId)}`,
      { ...json(body), method: 'PATCH' },
    ),

  deleteProject: (projectId: string) =>
    request<{ detail: string }>(`/api/projects/${encodeURIComponent(projectId)}`, {
      method: 'DELETE',
    }),

  projectMembers: (projectId: string) =>
    request<{ items: ProjectMember[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/members`,
    ),

  addProjectMember: (projectId: string, body: { user_id: string; role: string }) =>
    request<{ detail: string; member: ProjectMember }>(
      `/api/projects/${encodeURIComponent(projectId)}/members`,
      json(body),
    ),

  transferProject: (projectId: string, userId: string) =>
    request<{ detail: string; project: ProjectInfo; role: string }>(
      `/api/projects/${encodeURIComponent(projectId)}/transfer`,
      json({ user_id: userId }),
    ),

  updateProjectMember: (projectId: string, userId: string, role: 'member' | 'viewer') =>
    request<{ detail: string; member: ProjectMember }>(
      `/api/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(userId)}`,
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ user_id: userId, role }),
      },
    ),

  removeProjectMember: (projectId: string, userId: string) =>
    request<{ detail: string }>(
      `/api/projects/${encodeURIComponent(projectId)}/members/${encodeURIComponent(userId)}`,
      { method: 'DELETE' },
    ),

  projectSessions: (projectId: string) =>
    request<{ items: ProjectSession[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/sessions`,
    ),

  createProjectSession: (projectId: string) =>
    request<{ detail: string; session: { session_id: string; project_id: string; title: string } }>(
      `/api/projects/${encodeURIComponent(projectId)}/sessions`,
      json({}),
    ),

  updateSession: (sessionId: string, body: { title?: string; pinned?: boolean }) =>
    request<{ detail: string; session: ProjectSession }>(
      `/api/sessions/${encodeURIComponent(sessionId)}`,
      { ...json(body), method: 'PATCH' },
    ),

  deleteSession: (sessionId: string) =>
    request<{ detail: string }>(`/api/sessions/${encodeURIComponent(sessionId)}`, {
      method: 'DELETE',
    }),

  sessionMessages: (sessionId: string) =>
    request<{ session_id: string; project_id: string; items: SessionMessage[] }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/messages`,
    ),

  rewindSession: (sessionId: string, keepCount: number) =>
    request<{ detail: string; removed: number; kept: number }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/rewind`,
      json({ keep_count: keepCount }),
    ),

  projectFiles: (projectId: string, params?: { include_pending?: number; session_id?: string }) =>
    request<{ items: ProjectFile[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/files${query(params || {})}`,
    ),

  uploadProjectFile: async (projectId: string, file: File, path: string) => {
    const body = new FormData()
    body.append('file', file)
    body.append('path', path)
    return request<{ detail: string; file: ProjectFile; auto_kb?: boolean; kb_threshold_mb?: number }>(
      `/api/projects/${encodeURIComponent(projectId)}/files`,
      { method: 'POST', body },
    )
  },

  deleteProjectFile: (projectId: string, target: string | { path?: string; file_id?: string }) =>
    request<{ detail: string; path?: string; file_id?: string; project_revision_seq?: number }>(
      `/api/projects/${encodeURIComponent(projectId)}/files${query(
        typeof target === 'string' ? { path: target } : target,
      )}`,
      { method: 'DELETE' },
    ),

  projectDownloadUrl: (projectId: string) =>
    `/api/projects/${encodeURIComponent(projectId)}/download`,

  projectFileUrl: (projectId: string, path: string, inline = false) =>
    `/api/projects/${encodeURIComponent(projectId)}/file${query({ path, inline: inline ? 1 : undefined })}`,

  projectFileText: (projectId: string, path: string) =>
    request<{ path: string; text: string; size: number }>(
      `/api/projects/${encodeURIComponent(projectId)}/files/text${query({ path })}`,
    ),

  projectFileVersions: (
    projectId: string,
    target: string | { path?: string; file_id?: string; include_deleted?: number; include_legacy?: number },
  ) =>
    request<{ items: ProjectFileVersion[]; legacy_items?: ProjectFileVersion[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/files/versions${query(
        typeof target === 'string' ? { path: target } : target,
      )}`,
    ),

  projectFileVersionUrl: (projectId: string, versionId: string) =>
    `/api/projects/${encodeURIComponent(projectId)}/files/version${query({ version_id: versionId })}`,

  projectFileVersionInlineUrl: (projectId: string, versionId: string) =>
    `/api/projects/${encodeURIComponent(projectId)}/files/version${query({ version_id: versionId, inline: 1 })}`,

  projectFileVersionText: (projectId: string, versionId: string) =>
    request<{ path: string; version_id: string; text: string; size: number }>(
      `/api/projects/${encodeURIComponent(projectId)}/files/text${query({ version_id: versionId })}`,
    ),

  projectFileVersionsDiff: (projectId: string, fileId: string, from: string, to: string) =>
    request<import('./types').ProjectDiff>(
      `/api/projects/${encodeURIComponent(projectId)}/files/versions/diff${query({ file_id: fileId, from, to })}`,
    ),

  addProjectVersionTag: (projectId: string, versionId: string, tagName: string) =>
    request<{ detail: string; created?: boolean; tag?: any }>(
      `/api/projects/${encodeURIComponent(projectId)}/files/versions/${encodeURIComponent(versionId)}/tags`,
      { ...json({ tag_name: tagName }), method: 'POST' },
    ),

  deleteProjectFileVersion: (projectId: string, versionId: string) =>
    request<{ detail: string; deleted?: number; removed_blob?: boolean }>(
      `/api/projects/${encodeURIComponent(projectId)}/files/versions/${encodeURIComponent(versionId)}`,
      { method: 'DELETE' },
    ),

  removeProjectVersionTag: (projectId: string, versionId: string, tagName: string) =>
    request<{ detail: string; removed?: number }>(
      `/api/projects/${encodeURIComponent(projectId)}/files/versions/${encodeURIComponent(versionId)}/tags/${encodeURIComponent(tagName)}`,
      { method: 'DELETE' },
    ),

  projectFileHistory: (
    projectId: string,
    params?: { page?: number; page_size?: number; query?: string },
  ) =>
    request<{
      items: import('./types').ProjectFileHistoryItem[];
      total: number; page: number; page_size: number; has_more: boolean;
    }>(
      `/api/projects/${encodeURIComponent(projectId)}/files/history${query(
        params ? Object.fromEntries(Object.entries(params).filter(([, v]) => v !== undefined && v !== '')) : {},
      )}`,
    ),

  projectTimeline: (
    projectId: string, params?: { limit?: number; cursor?: string },
  ) =>
    request<{ items: import('./types').ProjectTimelineEvent[]; next_cursor?: string | null; has_more?: boolean }>(
      `/api/projects/${encodeURIComponent(projectId)}/timeline${query(
        params ? Object.fromEntries(Object.entries(params).filter(([, v]) => v !== undefined && v !== '')) : {},
      )}`,
    ),

  projectChanges: (
    projectId: string,
    params?: { status?: string; origin_type?: string; open?: string; limit?: number; cursor?: string },
  ) => request<{ items: import('./types').ProjectChangeSet[]; next_cursor?: string | null; has_more?: boolean }>(
    `/api/projects/${encodeURIComponent(projectId)}/changes${query(
      params ? Object.fromEntries(Object.entries(params).filter(([, v]) => v !== undefined && v !== '')) : {},
    )}`,
  ),

  projectChangeDetail: (projectId: string, changeSetId: string) =>
    request<import('./types').ProjectChangeSet>(
      `/api/projects/${encodeURIComponent(projectId)}/changes/${encodeURIComponent(changeSetId)}`,
    ),

  projectChangeDiff: (projectId: string, changeSetId: string, fileId: string) =>
    request<import('./types').ProjectDiff>(
      `/api/projects/${encodeURIComponent(projectId)}/changes/${encodeURIComponent(changeSetId)}/diff${query({ file_id: fileId })}`,
    ),

  acceptProjectChange: (
    projectId: string, changeSetId: string,
    body?: { file_ids?: string[]; comment?: string; idempotency_key?: string },
  ) =>
    request<{
      detail: string; change_set: import('./types').ProjectChangeSet;
      applied_file_ids: string[]; project_revision_seq?: number; apply_id?: string;
    }>(
      `/api/projects/${encodeURIComponent(projectId)}/changes/${encodeURIComponent(changeSetId)}/accept`,
      { ...json(body || {}), method: 'POST' },
    ),

  acceptProjectChangeHunks: (
    projectId: string, changeSetId: string,
    body: {
      file_id: string; hunk_ids?: string[]; hunk_indexes?: number[];
      line_ids?: string[]; structured_ids?: string[];
      expected_base_sha?: string | null; comment?: string; idempotency_key?: string;
    },
  ) =>
    request<{
      detail: string; change_set: import('./types').ProjectChangeSet;
      applied_file_ids: string[]; project_revision_seq?: number; apply_id?: string;
      file_id?: string; revision_no?: number; accepted_hunks?: string[];
      accepted_structured_ids?: string[]; remaining_hunks?: number;
    }>(
      `/api/projects/${encodeURIComponent(projectId)}/changes/${encodeURIComponent(changeSetId)}/hunks/accept`,
      { ...json(body), method: 'POST' },
    ),

  rejectProjectChangeHunks: (
    projectId: string, changeSetId: string,
    body: {
      file_id: string; hunk_ids?: string[]; hunk_indexes?: number[];
      line_ids?: string[]; structured_ids?: string[];
      expected_base_sha?: string | null; comment?: string; idempotency_key?: string;
    },
  ) =>
    request<{
      detail: string; change_set: import('./types').ProjectChangeSet;
      file_id?: string; rejected_all?: boolean; new_sha?: string;
      rejected_structured_ids?: string[];
      remaining_hunks?: number; remaining_lines?: number;
    }>(
      `/api/projects/${encodeURIComponent(projectId)}/changes/${encodeURIComponent(changeSetId)}/hunks/reject`,
      { ...json(body), method: 'POST' },
    ),

  rejectProjectChange: (
    projectId: string, changeSetId: string,
    body?: { file_ids?: string[]; comment?: string; idempotency_key?: string },
  ) =>
    request<{ detail: string; change_set: import('./types').ProjectChangeSet }>(
      `/api/projects/${encodeURIComponent(projectId)}/changes/${encodeURIComponent(changeSetId)}/reject`,
      { ...json(body || {}), method: 'POST' },
    ),

  holdProjectChange: (projectId: string, changeSetId: string, body?: { comment?: string; file_change_id?: string }) =>
    request<{ detail: string; change_set: import('./types').ProjectChangeSet }>(
      `/api/projects/${encodeURIComponent(projectId)}/changes/${encodeURIComponent(changeSetId)}/hold`,
      { ...json(body || {}), method: 'POST' },
    ),

  supersedeProjectChange: (
    projectId: string, changeSetId: string,
    body?: { comment?: string; replaced_by_change_set_id?: string; idempotency_key?: string },
  ) =>
    request<{ detail: string; change_set: import('./types').ProjectChangeSet }>(
      `/api/projects/${encodeURIComponent(projectId)}/changes/${encodeURIComponent(changeSetId)}/supersede`,
      { ...json(body || {}), method: 'POST' },
    ),

  projectRevisions: (projectId: string, params?: { limit?: number; cursor?: string }) =>
    request<{ items: import('./types').ProjectRevision[]; next_cursor?: string | null; has_more?: boolean }>(
      `/api/projects/${encodeURIComponent(projectId)}/revisions${query(params || {})}`,
    ),

  projectRevisionItems: (projectId: string, revisionId: string, params?: { limit?: number; cursor?: string }) =>
    request<{ items: import('./types').ProjectRevisionItem[]; next_cursor?: string | null; has_more?: boolean }>(
      `/api/projects/${encodeURIComponent(projectId)}/revisions/${encodeURIComponent(revisionId)}/items${query(params || {})}`,
    ),

  projectRestorePreview: (projectId: string, revisionId: string) =>
    request<import('./types').RestorePreview>(
      `/api/projects/${encodeURIComponent(projectId)}/revisions/${encodeURIComponent(revisionId)}/restore-preview`,
    ),

  projectRestorePreviewItems: (
    projectId: string, revisionId: string,
    params?: { action?: string; limit?: number; cursor?: string },
  ) =>
    request<{ items: import('./types').ProjectRevisionItem[]; total?: number; next_cursor?: string | null; has_more?: boolean }>(
      `/api/projects/${encodeURIComponent(projectId)}/revisions/${encodeURIComponent(revisionId)}/restore-preview/items${query(params || {})}`,
    ),

  restoreProjectRevision: (
    projectId: string, revisionId: string,
    body: {
      confirm: boolean; expected_project_revision_seq: number; comment?: string;
      idempotency_key?: string; allow_partial?: boolean;
    },
  ) =>
    request<{
      detail: string; parent_revision_id?: string; project_revision_seq?: number;
      apply_id?: string; applied_file_ids?: string[]; noop?: boolean;
      partial?: boolean; skipped?: { path: string; file_revision_no: number; message: string; reason?: string }[];
    }>(
      `/api/projects/${encodeURIComponent(projectId)}/revisions/${encodeURIComponent(revisionId)}/restore`,
      { ...json(body), method: 'POST' },
    ),

  projectFileRollbackPreview: (projectId: string, fileId: string, versionId: string) =>
    request<import('./types').RollbackPreview>(
      `/api/projects/${encodeURIComponent(projectId)}/files/rollback-preview${query({ file_id: fileId, version_id: versionId })}`,
    ),

  rollbackProjectFile: (
    projectId: string,
    body: { file_id: string; version_id: string; confirm: boolean; expected_revision_no: number; comment?: string; idempotency_key?: string },
  ) =>
    request<{ detail: string; file_id?: string; revision_no?: number; project_revision_seq?: number; apply_id?: string }>(
      `/api/projects/${encodeURIComponent(projectId)}/files/rollback`,
      { ...json(body), method: 'POST' },
    ),

  startTeamRun: (projectId: string, body: TeamStartBody) => CORE_CHAT_ENABLED
    ? startCoreTeam(projectId, body)
    : request<{ detail: string; run: TeamRun }>(
        `/api/projects/${encodeURIComponent(projectId)}/team/start`,
        json(body),
      ),

  getTeamRun: (projectId: string, runId: string) =>
    request<{ run: TeamRun }>(
      `/api/projects/${encodeURIComponent(projectId)}/team/runs/${encodeURIComponent(runId)}`,
    ),

  teamStreamUrl: (projectId: string, runId: string) =>
    `/api/projects/${encodeURIComponent(projectId)}/team/runs/${encodeURIComponent(runId)}/stream`,

  webSettings: () => request<import('./types').WebSettings>('/api/settings/web'),

  saveWebSettings: (body: {
    enabled: boolean
    provider: string
    base_url?: string
    api_key?: string
    use_jina_reader?: boolean
    jina_api_key?: string
    max_results?: number
    timeout?: number
  }) => request<import('./types').WebSettings>('/api/settings/web', {
    ...json(body),
    method: 'PUT',
  }),

  testWebSearch: (query: string) => request<{
    query: string
    provider: string
    results: { title: string; url: string; snippet: string }[]
  }>('/api/settings/web/test', json({ query })),

  teamRun: (projectId: string, body: TeamStartBody) => CORE_CHAT_ENABLED
    ? startCoreTeam(projectId, body)
    : request<{ detail: string; run: TeamRun }>(
        `/api/projects/${encodeURIComponent(projectId)}/team/runs`,
        json(body),
      ),

  routeTask: (projectId: string, body: { text: string; mentions?: string[]; team_enabled?: boolean }) =>
    request<{
      mode: 'single' | 'team' | 'ask'
      primary: string
      specialists: { employee_id: string; name: string }[]
      suggested: { employee_id: string; name: string; score?: number }[]
      reason: string
      requires_confirmation: boolean
      fallback?: string
    }>(
      `/api/projects/${encodeURIComponent(projectId)}/route`,
      json(body),
    ),

  projectTeam: (projectId: string) =>
    request<{ items: ProjectTeamMember[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/team`,
    ),

  setProjectTeam: (projectId: string, employeeIds: string[], capabilities?: Record<string, string>) =>
    request<{ items: ProjectTeamMember[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/team`,
      { ...json({ employee_ids: employeeIds, capabilities: capabilities || {} }), method: 'PUT' },
    ),

  confirmTeamTask: async (projectId: string, runId: string, taskId: string, answer = '确认') => {
    if (!CORE_CHAT_ENABLED) {
      return request<{ detail: string; run: TeamRun }>(
        `/api/projects/${encodeURIComponent(projectId)}/team/runs/${encodeURIComponent(runId)}/tasks/${encodeURIComponent(taskId)}/confirm`,
        json({ answer }),
      )
    }
    const run = await coreTeamSnapshot(projectId, runId)
    return confirmCoreTeam(projectId, run, taskId, answer)
  },

  teamRuns: (projectId: string, sessionId?: string) =>
    request<{ items: TeamRun[] }>(
      `/api/projects/${encodeURIComponent(projectId)}/team/runs${query({ session_id: sessionId })}`,
    ),

  cancelTeamRun: async (projectId: string, runId: string) => {
    if (!CORE_CHAT_ENABLED) {
      return request<{ detail: string; run: TeamRun }>(
        `/api/projects/${encodeURIComponent(projectId)}/team/runs/${encodeURIComponent(runId)}/cancel`,
        { method: 'POST' },
      )
    }
    const run = await coreTeamSnapshot(projectId, runId)
    return { detail: 'ok', run: await cancelCoreTeam(projectId, run) }
  },

  retryTeamRun: async (projectId: string, runId: string) => {
    if (!CORE_CHAT_ENABLED) {
      return request<{ detail: string; run: TeamRun }>(
        `/api/projects/${encodeURIComponent(projectId)}/team/runs/${encodeURIComponent(runId)}/retry`,
        { method: 'POST' },
      )
    }
    const old = await coreTeamSnapshot(projectId, runId)
    // 与首次发起一致：先返回新 run，由调用方通过 SSE/轮询跟踪，避免 HTTP
    // 请求同步阻塞到整个团队执行结束。
    return startCoreTeam(projectId, {
      text: old.user_text,
      specialist_ids: old.specialist_ids,
      budget_tokens: old.budget_tokens,
      max_parallel: old.max_parallel,
      session_id: old.session_id || undefined,
      record_user: false,
    })
  },

  usageSummary: () => request<UsageSummary>('/api/usage/summary'),

  auditEvents: (params: AuditParams) =>
    request<AuditPage>(`/api/audit/events${query(params)}`),

  auditEventTypes: () => request<{ items: string[] }>('/api/audit/event-types'),

  auditStreamUrl: (params: AuditParams) => `/api/audit/stream${query(params)}`,

  channels: () => request<{ channels: ChannelInfo[]; accounts?: ChannelAccount[] }>(
    '/api/channels',
  ),

  mySessions: (params: { account_id?: string; limit?: number; offset?: number } = {}) =>
    request<{ items: ChannelSessionItem[]; total: number; limit: number; offset: number }>(
      `/api/my/sessions${query(params)}`,
    ),

  sessionStreamUrl: (sessionId: string, lastMessageId?: string) => {
    const params = new URLSearchParams({ interval: '0.2' })
    if (lastMessageId) params.set('last_event_id', lastMessageId)
    return `/api/sessions/${encodeURIComponent(sessionId)}/stream?${params.toString()}`
  },

  sendChannelMessage: (
    name: string,
    body: {
      chat_id: string
      content: string
      account_id?: string
      idempotency_key?: string
    },
  ) =>
    request<{ detail: string; message: ChannelMessage }>(
      `/api/channels/${encodeURIComponent(name)}/messages`,
      json(body),
    ),

  channelMessages: (params: { status?: string; limit?: number; offset?: number } = {}) =>
    request<{ items: ChannelMessage[]; limit: number; offset: number }>(
      `/api/channel-messages${query(params)}`,
    ),

  retryChannelMessage: (messageId: string) =>
    request<{ detail: string; message: ChannelMessage }>(
      `/api/channel-messages/${encodeURIComponent(messageId)}/retry`,
      { method: 'POST' },
    ),

  channelIdentities: (channel?: string) =>
    request<{ items: ChannelIdentity[]; users: AppUser[] }>(
      `/api/channel-identities${query({ channel })}`,
    ),

  bindChannelIdentity: (body: {
    channel: string
    external_user_id: string
    user_id: string
    display_name?: string
    external_union_id?: string
  }) =>
    request<{ detail: string }>('/api/channel-identities/bind', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),

  channelDepartments: (channel?: string) =>
    request<ChannelDepartmentStatusResponse>(
      `/api/channel-departments${query({ channel })}`,
    ),

  syncChannelOrg: (
    channel: string,
    body: {
      dry_run?: boolean
      auto_create?: boolean
      root_external_dept_id?: string
      default_department_id?: string
      remove_stale?: boolean
    },
  ) =>
    request<ChannelOrgSyncResult>(
      `/api/channel-org/sync/${encodeURIComponent(channel)}`,
      json(body),
    ),

  bindChannelDepartment: (body: {
    channel: string
    external_dept_id: string
    department_id: string
  }) =>
    request<{ detail: string; binding: ChannelDepartmentBinding }>(
      '/api/channel-departments/bind',
      json(body),
    ),

  removeChannelDepartment: (channel: string, externalDeptId: string) =>
    request<{ detail: string }>(
      `/api/channel-departments/${encodeURIComponent(channel)}/${encodeURIComponent(externalDeptId)}`,
      { method: 'DELETE' },
    ),

  createChannelAccount: (body: {
    channel_name: string
    label: string
    employee_id: string
    enabled: boolean
    credentials?: Record<string, unknown>
    extra?: Record<string, unknown>
    mode?: 'app' | 'bot'
    visibility?: 'private' | 'shared'
    scope?: 'company' | 'department' | 'personal'
    department_id?: string
    owner_user_id?: string
    unauth_reply?: string
    project_id?: string
  }) =>
    request<{ detail: string; account: ChannelAccount }>('/api/channel-accounts', json(body)),

  updateChannelAccount: (
    accountId: string,
    body: {
      label?: string
      employee_id?: string
      enabled?: boolean
      credentials?: Record<string, unknown>
      extra?: Record<string, unknown>
      clear_credentials?: boolean
      mode?: 'app' | 'bot'
      visibility?: 'private' | 'shared'
      scope?: 'company' | 'department' | 'personal'
      department_id?: string
      owner_user_id?: string
      unauth_reply?: string
      project_id?: string
    },
  ) =>
    request<{ detail: string; account: ChannelAccount }>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}`,
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      },
    ),

  channelAccountGrants: (accountId: string) =>
    request<{ account: ChannelAccount; items: ChannelAccountGrant[] }>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/grants`,
    ),

  setChannelAccountGrants: (
    accountId: string,
    items: Array<{
      principal_type: 'user' | 'department'
      principal_id: string
      role: 'use' | 'manager'
    }>,
  ) =>
    request<{ detail: string; items: ChannelAccountGrant[] }>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/grants`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ items }),
      },
    ),

  removeChannelAccountGrant: (
    accountId: string,
    params: { principal_type: 'user' | 'department'; principal_id: string },
  ) =>
    request<{ detail: string; items: ChannelAccountGrant[] }>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/grants` +
        query({ ...params }),
      { method: 'DELETE' },
    ),

  startChannelAccountConnect: (
    accountId: string,
    body: { force?: boolean; domain?: string } = {},
  ) =>
    request<ChannelConnectPayload>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/connect/start`,
      json(body),
    ),

  pollChannelAccountConnect: (
    accountId: string,
    sessionId: string,
    verifyCode?: string,
  ) =>
    request<ChannelConnectPayload>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/connect/poll`,
      json({ session_id: sessionId, verify_code: verifyCode }),
    ),

  cancelChannelAccountConnect: (accountId: string, sessionId: string) =>
    request<ChannelConnectPayload>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/connect/cancel`,
      json({ session_id: sessionId }),
    ),

  channelAccountMembers: (accountId: string) =>
    request<{ account: ChannelAccount; items: ChannelAccountMember[] }>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/members`,
    ),

  addChannelAccountMember: (
    accountId: string,
    body: { user_id: string; role: 'manager' | 'member' },
  ) =>
    request<{ detail: string; member: ChannelAccountMember }>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/members`,
      json(body),
    ),

  removeChannelAccountMember: (accountId: string, userId: string) =>
    request<{ detail: string }>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/members/${encodeURIComponent(userId)}`,
      { method: 'DELETE' },
    ),

  deleteChannelAccount: (accountId: string) =>
    request<{ detail: string }>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}`,
      { method: 'DELETE' },
    ),

  updateChannel: (
    name: string,
    body: { enabled?: boolean; credentials?: Record<string, unknown> | null },
  ) =>
    request<{ detail: string; config: Record<string, unknown> | null }>(
      `/api/channels/${encodeURIComponent(name)}/config`,
      {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      },
    ),

  startChannelConnect: (name: string, body: { force?: boolean; domain?: string } = {}) =>
    request<ChannelConnectPayload>(
      `/api/channels/${encodeURIComponent(name)}/connect/start`,
      json(body),
    ),

  pollChannelConnect: (name: string, sessionId: string, verifyCode?: string) =>
    request<ChannelConnectPayload>(
      `/api/channels/${encodeURIComponent(name)}/connect/poll`,
      json({ session_id: sessionId, verify_code: verifyCode }),
    ),

  cancelChannelConnect: (name: string, sessionId: string) =>
    request<ChannelConnectPayload>(
      `/api/channels/${encodeURIComponent(name)}/connect/cancel`,
      json({ session_id: sessionId }),
    ),

  chat: (body: {
    employee_id: string
    chat_id: string
    user_id: string
    text: string
    session_id?: string
    project_id?: string
    mentions?: string[]
    attachments?: string[]
    reasoning_effort?: string
    onDelta?: (text: string, turn: number) => void
    onToolEvent?: (phase: 'started' | 'finished', data: Record<string, any>) => void
  }) => CORE_CHAT_ENABLED
    ? coreChat(body)
    : request<ChatResult>('/api/chat/message', {
        ...json(body),
        signal: AbortSignal.timeout(900_000),
      }),

  /** 外部渠道会话在工作区续聊：强制走渠道 web 入口（同会话、支持工作区工具确认）。 */
  chatChannel: (body: {
    employee_id: string
    chat_id: string
    user_id: string
    text: string
    session_id?: string
    reasoning_effort?: string
  }) => request<ChatResult>('/api/chat/message', {
    ...json(body),
    signal: AbortSignal.timeout(900_000),
  }),

  steer: (body: { session_id: string; text: string; user_id?: string; client_msg_id?: string }) => {
    const current = CORE_CHAT_ENABLED ? currentCoreRun(body.session_id) : undefined
    if (current) {
      return request<{ status: 'queued' | 'idle'; queued: number }>(
        `/api/runs/${encodeURIComponent(current.runId)}/steer`,
        json({ message: body.text }),
      )
    }
    return request<{ status: 'queued' | 'idle'; queued: number }>(
      '/api/chat/steer',
      json(body),
    )
  },

  resumeCoreRun: async (
    sessionId: string,
    onDelta?: (text: string, turn: number) => void,
    onToolEvent?: (phase: 'started' | 'finished', data: Record<string, any>) => void,
  ) => {
    const current = currentCoreRun(sessionId)
    if (!current || !CORE_CHAT_ENABLED) return null
    const run = await request<{ status: string }>(
      `/api/runs/${encodeURIComponent(current.runId)}`,
    )
    if (['completed', 'cancelled', 'failed'].includes(run.status)) {
      let artifacts: any[] = []
      if (run.status === 'completed') {
        try {
          const response = await request<{ items: any[] }>(
            `/api/runs/${encodeURIComponent(current.runId)}/artifacts`,
          )
          artifacts = response.items
        } catch {
          // 消息本身已持久化；artifact 元数据缺失不应阻止历史恢复。
        }
      }
      forgetCoreRun(sessionId)
      if (run.status !== 'completed') return null
      return {
        employee_id: current.employeeId, session_id: sessionId,
        final_text: '', status: 'completed' as const, interrupts: [], event_ids: [],
        event_count: 0, meta: { core_artifacts: artifacts },
      }
    }
    return streamCoreChat(
      current.runId, sessionId, current.employeeId, onDelta, onToolEvent,
      { fromStart: true },
    )
  },

  stop: async (sessionId: string) => {
    const current = currentCoreRun(sessionId)
    if (CORE_CHAT_ENABLED && current) {
      await request(`/api/runs/${encodeURIComponent(current.runId)}/cancel`, json({
        reason: 'user stopped from console',
      }))
      return { cancelled: true, detail: '已请求停止 Core 运行', session_id: sessionId }
    }
    return request<{ cancelled: boolean; detail: string; session_id: string }>(
      '/api/chat/stop',
      json({ session_id: sessionId }),
    )
  },

  sessionState: (sessionId: string) =>
    request<{ running: boolean; queued: number }>(
      `/api/chat/state?session_id=${encodeURIComponent(sessionId)}`,
    ),

  resume: async (
    sessionId: string,
    resumeValue: unknown,
    onDelta?: (text: string, turn: number) => void,
    onToolEvent?: (phase: 'started' | 'finished', data: Record<string, any>) => void,
  ) => {
    const current = currentCoreRun(sessionId)
    if (CORE_CHAT_ENABLED && current) {
      const approved = resumeValue === '确认' || resumeValue === 'approved'
      await request(`/api/runs/${encodeURIComponent(current.runId)}/resume`, json({
        approval_id: current.approvalId || `${sessionId}:pending`,
        decision: approved ? 'approved' : 'rejected',
        input: { resume_value: resumeValue },
      }))
      return streamCoreChat(
        current.runId, sessionId, current.employeeId, onDelta, onToolEvent,
      )
    }
    return request<ChatResult>(
      '/api/chat/resume',
      json({ session_id: sessionId, resume_value: resumeValue }),
    )
  },

  branchSession: (sessionId: string, upToIndex?: number) =>
    request<{ detail: string; session: ProjectSession; context_cloned: boolean }>(
      '/api/chat/branch',
      json({ session_id: sessionId, up_to_index: upToIndex }),
    ),

  // ------------------------------------------------------------ 定时任务（docs/39）
  schedules: () => request<{ items: ScheduleItem[] }>('/api/schedules'),

  createSchedule: (body: {
    name: string
    project_id: string
    prompt: string
    cron: string
    timezone?: string
    employee_id?: string | null
    enabled?: boolean
  }) => request<{ schedule: ScheduleItem }>('/api/schedules', json(body)),

  updateSchedule: (
    scheduleId: string,
    body: Partial<{
      name: string
      prompt: string
      cron: string
      timezone: string
      employee_id: string | null
      enabled: boolean
    }>,
  ) =>
    request<{ schedule: ScheduleItem }>(
      `/api/schedules/${encodeURIComponent(scheduleId)}`,
      { ...json(body), method: 'PATCH' },
    ),

  deleteSchedule: (scheduleId: string) =>
    request<{ deleted: boolean }>(
      `/api/schedules/${encodeURIComponent(scheduleId)}`,
      { ...json({}), method: 'DELETE' },
    ),

  runSchedule: (scheduleId: string) =>
    request<{ schedule: ScheduleItem }>(
      `/api/schedules/${encodeURIComponent(scheduleId)}/run`,
      json({}),
    ),

  scheduleRuns: (scheduleId: string) =>
    request<{ items: ScheduleRun[] }>(
      `/api/schedules/${encodeURIComponent(scheduleId)}/runs`,
    ),

  // ------------------------------------------------------------ G4 治理中心
  governanceDashboard: (days = 7) =>
    request<{ dashboard: GovernanceDashboard }>(
      `/api/governance/dashboard?days=${encodeURIComponent(String(days))}`,
    ),

  governanceTraces: (params: { limit?: number; session_id?: string; employee_id?: string; status?: string } = {}) =>
    request<{ items: GovernanceTrace[]; total: number }>(
      `/api/governance/traces${query(params)}`,
    ),

  governanceTraceDetail: (traceId: string) =>
    request<{ trace: GovernanceTrace }>(
      `/api/governance/traces/${encodeURIComponent(traceId)}`,
    ),

  governanceTraceOtel: (traceId: string) =>
    request<Record<string, unknown>>(
      `/api/governance/traces/${encodeURIComponent(traceId)}/otel`,
    ),

  governanceReviews: (params: {
    status?: string
    kind?: string
    source_type?: string
    limit?: number
  } = {}) =>
    request<{ items: GovernanceReview[]; total: number }>(
      `/api/governance/reviews${query(params)}`,
    ),

  submitReview: (
    reviewId: string,
    body: {
      selected?: string[] | string
      custom_text?: string
      comment?: string
      answers?: Record<string, unknown>[]
    },
  ) =>
    request<{ detail: string; review: GovernanceReview; side_effect?: Record<string, unknown> }>(
      `/api/governance/reviews/${encodeURIComponent(reviewId)}/submit`,
      json(body),
    ),

  rejectReview: (reviewId: string, body: { comment: string }) =>
    request<{ detail: string; review: GovernanceReview; side_effect?: Record<string, unknown> }>(
      `/api/governance/reviews/${encodeURIComponent(reviewId)}/reject`,
      json(body),
    ),

  expireReviews: () =>
    request<{ detail: string; expired: number }>(
      '/api/governance/reviews/expire',
      json({}),
    ),

  evalDatasets: () =>
    request<{ items: GovernanceEvalDataset[]; total: number }>(
      '/api/governance/evaluation/datasets',
    ),

  createEvalDataset: (body: {
    name: string
    description?: string
    target_type?: string
    target_id?: string
    gate_min_pass_rate?: number
  }) =>
    request<{ detail: string; dataset: GovernanceEvalDataset }>(
      '/api/governance/evaluation/datasets',
      json(body),
    ),

  deleteEvalDataset: (datasetId: string) =>
    request<{ detail: string }>(
      `/api/governance/evaluation/datasets/${encodeURIComponent(datasetId)}`,
      { method: 'DELETE' },
    ),

  evalDatasetDetail: (datasetId: string) =>
    request<{
      dataset: GovernanceEvalDataset
      cases: GovernanceEvalCase[]
      runs: GovernanceEvalRun[]
    }>(`/api/governance/evaluation/datasets/${encodeURIComponent(datasetId)}`),

  addEvalCase: (
    datasetId: string,
    body: {
      name?: string
      input: string
      expected?: string
      rubric?: Record<string, unknown>
      tags?: string[]
      source?: string
    },
  ) =>
    request<{ detail: string; case: GovernanceEvalCase }>(
      `/api/governance/evaluation/datasets/${encodeURIComponent(datasetId)}/cases`,
      json(body),
    ),

  deleteEvalCase: (datasetId: string, caseId: string) =>
    request<{ detail: string }>(
      `/api/governance/evaluation/datasets/${encodeURIComponent(datasetId)}/cases/${encodeURIComponent(caseId)}`,
      { method: 'DELETE' },
    ),

  runEvaluation: (
    datasetId: string,
    body: {
      model?: string
      prompt_version?: string
      kb_version?: string
      baseline_run_id?: string
      gate_max_latency_ms?: number
      gate_max_cost?: number
    } = {},
  ) =>
    request<{ detail: string; run: GovernanceEvalRun }>(
      `/api/governance/evaluation/datasets/${encodeURIComponent(datasetId)}/run`,
      json(body),
    ),

  evalRunDetail: (runId: string) =>
    request<{ run: GovernanceEvalRun }>(
      `/api/governance/evaluation/runs/${encodeURIComponent(runId)}`,
    ),

  externalSkills: (params: { status?: string; provider?: string; limit?: number } = {}) =>
    request<{ items: ExternalSkillRecord[]; total: number }>(
      `/api/governance/external-skills${query(params)}`,
    ),

  discoverExternalSkills: (body: {
    provider: string
    query?: string
    trending?: boolean
    limit?: number
  }) =>
    request<{ detail: string; items: ExternalSkillRecord[]; total: number }>(
      '/api/governance/external-skills/discover',
      json(body),
    ),

  syncExternalSkill: (recordId: string, body: { employee_id?: string } = {}) =>
    request<{ detail: string; external: ExternalSkillRecord; review_id: string }>(
      `/api/governance/external-skills/${encodeURIComponent(recordId)}/sync`,
      json(body),
    ),

  rejectExternalSkill: (recordId: string, body: { reason: string }) =>
    request<{ detail: string; external: ExternalSkillRecord }>(
      `/api/governance/external-skills/${encodeURIComponent(recordId)}/reject`,
      json(body),
    ),

  installExternalSkill: (recordId: string, body: { employee_id: string }) =>
    request<{ detail: string; external: ExternalSkillRecord; skill: Skill }>(
      `/api/governance/external-skills/${encodeURIComponent(recordId)}/install`,
      json(body),
    ),
}

export interface ScheduleItem {
  id: string
  name: string
  project_id: string
  project_name?: string
  employee_id?: string | null
  employee_name?: string
  prompt: string
  cron: string
  cron_text?: string
  timezone: string
  enabled: boolean
  session_id?: string | null
  next_run_at?: string | null
  last_run_at?: string | null
  last_status?: string | null
  last_error?: string | null
}

export interface ScheduleRun {
  id: string
  schedule_id: string
  session_id?: string | null
  status: string
  started_at: string
  finished_at?: string | null
  error?: string | null
}
