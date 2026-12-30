/** 知题 AI Web 网页端 BFF 客户端（同源 /api，由产品服务 8101 提供）。 */
import type {
  AnnouncementItem,
  AuditEvent,
  BillingAccount,
  BillingBalance,
  BillingCheckinRecord,
  BillingCheckinStatus,
  BillingLot,
  BillingMember,
  BillingOrder,
  BillingPackage,
  BillingPayResult,
  BillingPaymentInfo,
  BillingRefund,
  BillingRunBill,
  BillingTransaction,
  BillingUsageEvent,
  AuthSession,
  ChannelAccount,
  ChannelConnectPayload,
  ChannelInfo,
  ChatResult,
  ConsumerProfile,
  DeleteRequestResult,
  GradeOption,
  LoginResponse,
  MeResponse,
  ModelStatus,
  NotificationItem,
  PrivacyConsent,
  PrivacyDocument,
  ProjectFile,
  ProjectFileVersion,
  ProjectInfo,
  ProjectSession,
  SessionMessage,
  ScheduleItem,
  ScheduleRun,
  TrashEntry,
  UnreadCountResponse,
  UserDevice,
  WechatIdentity,
} from './types'

export class ApiError extends Error {
  status: number
  code?: string
  retryAfter?: number

  constructor(message: string, status: number, code?: string, retryAfter?: number) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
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

function json(body: unknown): RequestInit {
  return {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }
}

export function newIdempotencyKey(): string {
  return globalThis.crypto?.randomUUID?.()
    || `zt-${Date.now()}-${Math.random().toString(16).slice(2)}`
}

/** 浏览器级设备标识（仅本地随机 ID，用于区分登录设备、避免重复会话） */
function webDeviceKey(): string {
  try {
    const existing = localStorage.getItem('cq_web_device_key')
    if (existing) return existing
    const key = globalThis.crypto?.randomUUID?.()
      || `web-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
    localStorage.setItem('cq_web_device_key', key)
    return key
  } catch {
    return 'web-local'
  }
}

async function errorDetail(response: Response): Promise<{ detail: string; code?: string }> {
  try {
    const data = await response.json()
    const detail = data && typeof data === 'object'
      ? String((data as Record<string, unknown>).detail
        || (data as Record<string, unknown>).message
        || `HTTP ${response.status}`)
      : `HTTP ${response.status}`
    const code = data && typeof data === 'object' && typeof (data as any).code === 'string'
      ? String((data as any).code)
      : undefined
    return { detail, code }
  } catch {
    return { detail: `HTTP ${response.status}` }
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response
  try {
    const headers = new Headers(init?.headers)
    if (!headers.has('X-Device-Key')) {
      headers.set('X-Device-Key', webDeviceKey())
    }
    response = await fetch(path, { credentials: 'same-origin', ...init, headers })
  } catch {
    throw new ApiError('网络连接失败，请检查网络后重试', 0)
  }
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
    const rawDetail = data && typeof data === 'object' && 'detail' in data
      ? (data as { detail: unknown }).detail
      : data
    let detailText: string | undefined
    let detailCode: string | undefined
    if (rawDetail && typeof rawDetail === 'object' && !Array.isArray(rawDetail)) {
      const obj = rawDetail as Record<string, unknown>
      if (typeof obj.message === 'string') detailText = obj.message
      else if (typeof obj.detail === 'string') detailText = obj.detail
      if (typeof obj.code === 'string') detailCode = obj.code
    } else if (typeof rawDetail === 'string' || Array.isArray(rawDetail)) {
      detailText = rawDetail as unknown as string
    }
    const detail = detailText ?? rawDetail
    const topCode = data && typeof data === 'object' && 'code' in data
      ? String((data as { code: unknown }).code)
      : undefined
    const code = detailCode || topCode
    const retryAfterRaw = Number(response.headers.get('Retry-After'))
    const retryAfter = response.status === 429 && Number.isFinite(retryAfterRaw) && retryAfterRaw > 0
      ? Math.ceil(retryAfterRaw)
      : undefined
    if (
      response.status === 401
      && !path.startsWith('/api/auth/login')
      && !path.startsWith('/api/auth/register')
      && !path.startsWith('/api/auth/me')
      && typeof window !== 'undefined'
    ) {
      window.dispatchEvent(new CustomEvent('cq:unauthorized'))
    }
    throw new ApiError(
      typeof detail === 'string' && detail.trim() ? detail : `HTTP ${response.status}`,
      response.status,
      code,
      retryAfter,
    )
  }
  return data as T
}

// ------------------------------------------------------------ 会话运行状态
export interface ActiveRunState {
  runId: string
  approvalId?: string
  lastEventId?: string
  startedAt?: string
}

const RUN_KEY_PREFIX = 'cq:web:run:'
const runMemory = new Map<string, ActiveRunState>()

function runKey(sessionId: string): string {
  return `${RUN_KEY_PREFIX}${sessionId}`
}

export function rememberRun(sessionId: string, state: ActiveRunState): void {
  if (!sessionId || !state.runId) return
  runMemory.set(sessionId, state)
  try {
    localStorage.setItem(runKey(sessionId), JSON.stringify(state))
  } catch {
    // localStorage 不可用时仅进程内记忆
  }
}

export function readRun(sessionId: string): ActiveRunState | undefined {
  if (!sessionId) return undefined
  const cached = runMemory.get(sessionId)
  if (cached) return cached
  try {
    const raw = localStorage.getItem(runKey(sessionId))
    if (!raw) return undefined
    const parsed = JSON.parse(raw) as ActiveRunState
    if (!parsed?.runId) return undefined
    runMemory.set(sessionId, parsed)
    return parsed
  } catch {
    return undefined
  }
}

export function forgetRun(sessionId: string): void {
  runMemory.delete(sessionId)
  try {
    localStorage.removeItem(runKey(sessionId))
  } catch {
    // ignore
  }
}

// ------------------------------------------------------------------ SSE
export interface RunStreamHandlers {
  onEvent?: (type: string, data: Record<string, any>, eventId?: string) => void
  onDelta?: (text: string, turn: number) => void
  onToolEvent?: (phase: 'started' | 'finished', data: Record<string, any>) => void
}

export interface RunStreamOptions {
  /** 从事件流起点回放（刷新/重进后恢复现场）。 */
  fromStart?: boolean
  maxRetries?: number
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms))
}

interface StreamAttemptResult {
  terminal: boolean
  result?: ChatResult
}

/**
 * 消费 Core Run 事件流（fetch + ReadableStream 解析 SSE）。
 * 断线/提前结束时按 Last-Event-ID 指数退避重连（默认最多 3 次），
 * 仍无法恢复时用 GET /api/runs/{id} 校准状态，不把未知状态当成功。
 */
export async function streamRunEvents(
  sessionId: string,
  runId: string,
  handlers: RunStreamHandlers,
  options: RunStreamOptions = {},
): Promise<ChatResult> {
  const maxRetries = options.maxRetries ?? 3
  if (options.fromStart) {
    const current = readRun(sessionId)
    if (current) rememberRun(sessionId, { ...current, lastEventId: undefined })
  }
  let attempt = 0
  let lastFailure = ''
  while (true) {
    try {
      const outcome = await attemptStream(sessionId, runId, handlers)
      if (outcome.terminal && outcome.result) return outcome.result
      // 流提前结束：先校准状态，仍在运行则继续重连。
      const reconciled = await reconcileRun(sessionId, runId, handlers)
      if (reconciled) return reconciled
      lastFailure = '连接中断，正在尝试恢复…'
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) throw error
      lastFailure = (error as Error).message || '连接已断开'
      if (
        error instanceof ApiError
        && (error.status === 404 || error.status === 409 || error.code === 'run_failed')
      ) {
        forgetRun(sessionId)
        throw error
      }
    }
    if (attempt >= maxRetries) break
    attempt += 1
    await sleep(Math.min(4000, 300 * 2 ** (attempt - 1)))
  }
  const reconciled = await reconcileRun(sessionId, runId, handlers)
  if (reconciled) return reconciled
  throw new Error(lastFailure || '连接已断开，请点击重试')
}

async function attemptStream(
  sessionId: string,
  runId: string,
  handlers: RunStreamHandlers,
): Promise<StreamAttemptResult> {
  const current = readRun(sessionId)
  const lastEventId = current?.lastEventId
  const response = await fetch(`/api/runs/${encodeURIComponent(runId)}/events`, {
    credentials: 'same-origin',
    headers: lastEventId ? { 'Last-Event-ID': lastEventId } : undefined,
    signal: AbortSignal.timeout(900_000),
  })
  if (!response.ok) {
    const { detail, code } = await errorDetail(response)
    throw new ApiError(detail, response.status, code)
  }
  if (!response.body) throw new Error('浏览器不支持流式响应')

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  let finalText = ''
  const coreArtifacts: Record<string, any>[] = []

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
        if (eventId) {
          const state = readRun(sessionId)
          if (state) rememberRun(sessionId, { ...state, lastEventId: eventId })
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
        const type = String(event.type || '')
        const data = event.data && typeof event.data === 'object' ? event.data : event
        handlers.onEvent?.(type, data, eventId)
        if (type === 'tool_call_started') {
          handlers.onToolEvent?.('started', data)
        } else if (type === 'tool_result') {
          handlers.onToolEvent?.('finished', data)
        } else if (type === 'artifact_created') {
          coreArtifacts.push(data)
        } else if (type === 'model_delta' && data.text) {
          handlers.onDelta?.(String(data.text), Number(data.turn) || 0)
        } else if (type === 'model_message' && data.text) {
          finalText = String(data.text)
        } else if (type === 'approval_required') {
          const approvalId = String(data.approval_id || '')
          const state = readRun(sessionId)
          if (state && approvalId) rememberRun(sessionId, { ...state, approvalId })
          const interrupts = Array.isArray(data.interrupts) && data.interrupts.length
            ? data.interrupts
            : [{ ...data, approval_id: approvalId }]
          await reader.cancel().catch(() => undefined)
          return {
            terminal: true,
            result: {
              status: 'interrupted',
              final_text: finalText || null,
              interrupts,
              meta: { core_run_id: runId, core_artifacts: coreArtifacts },
            },
          }
        } else if (type === 'run_finished') {
          const status = String(data.status || 'completed')
          await reader.cancel().catch(() => undefined)
          if (status === 'failed') {
            forgetRun(sessionId)
            throw new ApiError(
              String(data.message || '运行失败，请稍后重试'),
              500,
              'run_failed',
            )
          }
          forgetRun(sessionId)
          const meta = data.meta && typeof data.meta === 'object' ? data.meta : {}
          return {
            terminal: true,
            result: {
              status: status === 'cancelled' ? 'cancelled' : 'completed',
              final_text: finalText || null,
              cancelled: status === 'cancelled',
              interrupts: [],
              meta: {
                ...meta,
                core_run_id: runId,
                core_artifacts: [
                  ...(Array.isArray(meta.core_artifacts) ? meta.core_artifacts : []),
                  ...coreArtifacts,
                ],
              },
            },
          }
        } else if (type === 'error') {
          forgetRun(sessionId)
          throw new ApiError(
            String(data.message || data.code || '运行失败，请稍后重试'),
            500,
            'run_failed',
          )
        }
      }
    }
  } finally {
    reader.releaseLock()
  }
  return { terminal: false }
}

/** 查询 Run 状态校准；返回 null 表示仍在执行，可继续重连事件流。 */
async function reconcileRun(
  sessionId: string,
  runId: string,
  handlers: RunStreamHandlers,
): Promise<ChatResult | null> {
  let run: { status?: string; error?: { message?: string } }
  try {
    run = await request<{ status?: string; error?: { message?: string } }>(
      `/api/runs/${encodeURIComponent(runId)}`,
    )
  } catch {
    return null
  }
  const status = String(run.status || '')
  if (status === 'waiting_approval') {
    const state = readRun(sessionId)
    return {
      status: 'interrupted',
      final_text: null,
      interrupts: [{ approval_id: state?.approvalId || '' }],
      meta: { core_run_id: runId },
    }
  }
  if (status === 'cancelled') {
    forgetRun(sessionId)
    return {
      status: 'cancelled',
      final_text: null,
      cancelled: true,
      interrupts: [],
      meta: { core_run_id: runId },
    }
  }
  if (status === 'failed') {
    forgetRun(sessionId)
    throw new ApiError(run.error?.message || '运行失败，请稍后重试', 500, 'run_failed')
  }
  if (status === 'completed') {
    forgetRun(sessionId)
    let artifacts: Record<string, any>[] = []
    try {
      const result = await request<{ items?: Record<string, any>[] }>(
        `/api/runs/${encodeURIComponent(runId)}/artifacts`,
      )
      artifacts = Array.isArray(result.items) ? result.items : []
    } catch {
      // 产物元数据缺失不影响消息落库
    }
    handlers.onEvent?.('reconciled', { status })
    return {
      status: 'completed',
      final_text: null,
      interrupts: [],
      meta: { core_run_id: runId, core_artifacts: artifacts },
    }
  }
  return null
}

// ---------------------------------------------------------------- API
export const api = {
  // 认证
  authMe: () => request<MeResponse>('/api/auth/me'),
  login: (
    username: string,
    password: string,
    options: { grade?: string } = {},
  ) => request<LoginResponse>('/api/auth/login', json({
    username,
    password,
    ...(options.grade ? { grade: options.grade } : {}),
  })),
  register: (body: {
    username: string
    password: string
    grade: string
    display_name?: string
  }) => request<LoginResponse>('/api/auth/register', json(body)),

  // 手机号验证码注册/登录（migration 071）；dev 模式响应回显 dev_code
  sendPhoneCode: (phone: string, purpose: 'register' | 'login' | 'reset_password' | 'change_phone_new') =>
    request<{ detail: string; ttl_minutes?: number; dev_code?: string; retry_after?: number }>(
      '/api/auth/phone/send-code',
      json({ phone, purpose }),
    ),
  phoneRegister: (body: {
    phone: string
    code: string
    grade: string
    password?: string
  }) => request<LoginResponse>('/api/auth/phone/register', json(body)),
  phoneLogin: (phone: string, code: string) =>
    request<LoginResponse>('/api/auth/phone/login', json({ phone, code })),
  passwordLogin: (phone: string, password: string) =>
    request<LoginResponse>('/api/auth/password/login', json({ phone, password })),
  passwordReset: (phone: string, code: string, newPassword: string) =>
    request<{ detail: string }>('/api/auth/password/reset', json({
      phone, code, new_password: newPassword,
    })),
  passwordSet: (password: string, reauthToken: string) =>
    request<{ detail: string }>('/api/auth/password/set', json({
      password, reauth_token: reauthToken,
    })),
  reauthSendCode: () =>
    request<{ detail: string; ttl_minutes?: number; dev_code?: string }>(
      '/api/auth/reauth/send-code', { method: 'POST' },
    ),
  reauthVerify: (body: { code?: string; password?: string }) =>
    request<{ detail: string; reauth_token: string; expires_in: number }>(
      '/api/auth/reauth/verify', json(body),
    ),
  identities: () => request<{ items: WechatIdentity[] }>('/api/auth/identities'),
  unbindIdentity: (identityId: string, reauthToken: string) =>
    request<{ detail: string }>(`/api/auth/identities/${encodeURIComponent(identityId)}`, {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json', 'X-Reauth-Token': reauthToken },
      body: JSON.stringify({ reauth_token: reauthToken }),
    }),
  phoneChange: (newPhone: string, code: string, reauthToken: string) =>
    request<{ detail: string; masked_phone: string }>('/api/auth/phone/change', json({
      new_phone: newPhone, code, reauth_token: reauthToken,
    })),
  deleteAccountRequest: (reauthToken: string, reason?: string) =>
    request<DeleteRequestResult>('/api/auth/account/delete/request', json({
      reauth_token: reauthToken, ...(reason ? { reason } : {}),
    })),
  deleteAccountWithdraw: () =>
    request<{ detail: string; status: string }>('/api/auth/account/delete/withdraw', {
      method: 'POST',
    }),
  wechatStatus: () =>
    request<{ enabled: boolean; app_id: string }>('/api/auth/wechat/status'),
  logout: () => request<{ detail: string }>('/api/auth/logout', { method: 'POST' }),
  authSessions: () => request<{ items: AuthSession[] }>('/api/auth/sessions'),
  revokeAuthSession: (sessionId: string) =>
    request<{ detail: string }>(`/api/auth/sessions/${encodeURIComponent(sessionId)}`, {
      method: 'DELETE',
    }),
  revokeOtherSessions: () =>
    request<{ detail: string; revoked: number }>('/api/auth/sessions/revoke-others', {
      method: 'POST',
    }),

  // 隐私协议与接受记录（B9-1 migration 075）
  privacyDocument: (docType: string) =>
    request<{ document: PrivacyDocument }>(
      `/api/privacy/documents/${encodeURIComponent(docType)}/current`,
    ),
  privacyConsents: (docType?: string) =>
    request<{ items: PrivacyConsent[] }>(
      `/api/privacy/consents${query({ doc_type: docType })}`,
    ),
  acceptPrivacyConsent: (docType: string, docVersion: string, clientType: 'web' | 'miniapp' = 'web') =>
    request<{ detail: string; duplicate: boolean; consent: PrivacyConsent }>(
      '/api/privacy/consents',
      json({ doc_type: docType, doc_version: docVersion, client_type: clientType }),
    ),

  // 设备管理（B9-1 migration 075；最小必要字段，服务端哈希存储）
  devices: () => request<{ items: UserDevice[] }>('/api/devices'),
  registerDevice: (payload: {
    client_type: 'web' | 'miniapp'
    device_key?: string
    device_type?: string
    device_model?: string
    os_name?: string
    os_version?: string
    browser_name?: string
    browser_version?: string
    app_version?: string
    consent_version?: string
  }) => request<{ detail: string; device: UserDevice }>('/api/devices/register', json(payload)),
  removeDevice: (deviceId: string) =>
    request<{ detail: string }>(`/api/devices/${encodeURIComponent(deviceId)}`, {
      method: 'DELETE',
    }),

  // 消费端个人资料与年级
  gradeOptions: () => request<{ items: GradeOption[] }>('/api/consumer/grade-options'),
  consumerProfile: () => request<ConsumerProfile>('/api/consumer/profile'),
  updateConsumerProfile: (grade: string) =>
    request<{ detail: string; profile: ConsumerProfile }>(
      '/api/consumer/profile',
      { ...json({ grade }), method: 'PUT' },
    ),

  // 模型状态（只读展示）
  modelStatus: () => request<ModelStatus>('/api/model/status'),

  // 项目（消费端 owner 隔离接口 /api/consumer/*，与控制台 /api/projects* 隔离）
  projects: (includeArchived = false) => request<{ items: ProjectInfo[]; total: number }>(
    `/api/consumer/projects${query({ include_archived: includeArchived ? 1 : undefined })}`,
  ),
  defaultProject: () =>
    request<{ project: ProjectInfo }>('/api/consumer/workspace/default-project'),
  projectInfo: (projectId: string) =>
    request<{ project: ProjectInfo }>(
      `/api/consumer/projects/${encodeURIComponent(projectId)}`,
    ),
  createProject: (body: { name: string; description?: string }) =>
    request<{ detail: string; project: ProjectInfo }>('/api/consumer/projects', json(body)),
  updateProject: (
    projectId: string,
    body: { name?: string; description?: string; status?: string; pinned?: boolean },
  ) => request<{ detail: string; project: ProjectInfo }>(
    `/api/consumer/projects/${encodeURIComponent(projectId)}`,
    { ...json(body), method: 'PATCH' },
  ),
  /** 两阶段删除：成功返回回收站摘要；409 返回 code=default_project_undeletable 或 project_delete_blocked+blockers。 */
  deleteProject: (projectId: string) =>
    request<{
      detail: string
      recycle_entry_id: string
      job_id: string
      purge_at: string
      retention_days: number
    }>(`/api/consumer/projects/${encodeURIComponent(projectId)}`, { method: 'DELETE' }),

  // 回收站（项目/会话/文件；到期清理由后端执行，保留期以接口返回为准）
  trash: () => request<{ items: TrashEntry[]; retention_days: number }>('/api/consumer/trash'),
  restoreTrashEntry: (entryId: string) =>
    request<{ detail: string }>(
      `/api/consumer/trash/${encodeURIComponent(entryId)}/restore`,
      { method: 'POST' },
    ),

  // 会话
  projectSessions: (projectId: string) =>
    request<{ items: ProjectSession[] }>(
      `/api/consumer/projects/${encodeURIComponent(projectId)}/sessions`,
    ),
  createProjectSession: (projectId: string) =>
    request<{ detail: string; session: ProjectSession }>(
      `/api/consumer/projects/${encodeURIComponent(projectId)}/sessions`,
      json({}),
    ),
  updateSession: (sessionId: string, body: { title?: string; pinned?: boolean }) =>
    request<{ detail: string; session: ProjectSession }>(
      `/api/consumer/sessions/${encodeURIComponent(sessionId)}`,
      { ...json(body), method: 'PATCH' },
    ),
  deleteSession: (sessionId: string) =>
    request<{ detail: string; purge_at: string }>(
      `/api/consumer/sessions/${encodeURIComponent(sessionId)}`,
      { method: 'DELETE' },
    ),
  sessionMessages: (sessionId: string) =>
    request<{ session_id: string; project_id: string; items: SessionMessage[] }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/messages`,
    ),
  rewindSession: (sessionId: string, keepCount: number) =>
    request<{ detail: string; removed: number; kept: number }>(
      `/api/sessions/${encodeURIComponent(sessionId)}/rewind`,
      json({ keep_count: keepCount }),
    ),

  // 项目文件（消费端接口；列表/上传/软删除走回收站）
  projectFiles: (projectId: string) =>
    request<{ items: ProjectFile[] }>(
      `/api/consumer/projects/${encodeURIComponent(projectId)}/files`,
    ),
  uploadProjectFile: async (projectId: string, file: File, path: string) => {
    const body = new FormData()
    body.append('file', file)
    body.append('path', path)
    return request<{ detail: string; file: ProjectFile; auto_kb?: boolean; kb_threshold_mb?: number }>(
      `/api/consumer/projects/${encodeURIComponent(projectId)}/files`,
      { method: 'POST', body },
    )
  },
  deleteProjectFile: (projectId: string, path: string) =>
    request<{ detail: string; purge_at: string }>(
      `/api/consumer/projects/${encodeURIComponent(projectId)}/files${query({ path })}`,
      { method: 'DELETE' },
    ),
  projectFileUrl: (projectId: string, path: string, inline = false) =>
    `/api/consumer/projects/${encodeURIComponent(projectId)}/file${query({ path, inline: inline ? 1 : undefined })}`,
  projectFileText: (projectId: string, path: string) =>
    request<{ path: string; text: string; size: number }>(
      `/api/consumer/projects/${encodeURIComponent(projectId)}/files/text${query({ path })}`,
    ),

  // 输出文件历史版本与回退（仅输出文件可回退，后端强校验）
  projectFileVersions: (projectId: string, fileId: string) =>
    request<{ items?: ProjectFileVersion[] }>(
      `/api/consumer/projects/${encodeURIComponent(projectId)}/files/versions${query({ file_id: fileId, include_deleted: 0, include_legacy: 0 })}`,
    ),
  rollbackProjectFile: (
    projectId: string,
    body: { file_id: string; version_id: string; expected_revision_no?: number },
  ) => request<Record<string, unknown>>(
    `/api/consumer/projects/${encodeURIComponent(projectId)}/files/rollback`,
    {
      ...json({
        file_id: body.file_id,
        version_id: body.version_id,
        confirm: true,
        ...(body.expected_revision_no ? { expected_revision_no: body.expected_revision_no } : {}),
      }),
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Idempotency-Key': newIdempotencyKey() },
    },
  ),

  // 对话运行（不传 employee_id：由后端自动路由/兜底解析，消费端不感知内部路由）
  createRun: (body: {
    project_id: string
    session_id: string
    message: string
    reasoning_effort?: string
    attachments?: string[]
  }) => request<{
    run_id: string
    status?: string
    code?: string
    reply?: string
    [key: string]: unknown
  }>('/api/runs', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Idempotency-Key': newIdempotencyKey(),
    },
    body: JSON.stringify({
      project_id: body.project_id,
      session_id: body.session_id,
      message: body.message,
      ...(body.reasoning_effort ? { reasoning_effort: body.reasoning_effort } : {}),
      ...(body.attachments?.length ? { attachments: body.attachments } : {}),
    }),
    signal: AbortSignal.timeout(900_000),
  }),
  getRun: (runId: string) =>
    request<{ status: string; error?: { message?: string } }>(
      `/api/runs/${encodeURIComponent(runId)}`,
    ),
  cancelRun: (runId: string) =>
    request<{ [key: string]: unknown }>(
      `/api/runs/${encodeURIComponent(runId)}/cancel`,
      { ...json({ reason: '用户停止生成' }), method: 'POST' },
    ),
  steerRun: (runId: string, message: string) =>
    request<{ status: 'queued' | 'idle'; queued?: number }>(
      `/api/runs/${encodeURIComponent(runId)}/steer`,
      json({ message }),
    ),
  resumeRun: (
    runId: string,
    approvalId: string,
    decision: 'approved' | 'rejected',
    input?: Record<string, unknown>,
  ) =>
    request<{ [key: string]: unknown }>(
      `/api/runs/${encodeURIComponent(runId)}/resume`,
      json({
        approval_id: approvalId,
        decision,
        ...(input ? { input } : {}),
      }),
    ),

  // 审计事件（只用于还原本会话过程块，不展示内部配置）
  auditEvents: (params: {
    session_id?: string
    event_types?: string
    order?: 'asc' | 'desc'
    ts_from?: string
    limit?: number
    offset?: number
  }) => request<{ items: AuditEvent[]; total: number }>(
    `/api/audit/events${query(params)}`,
  ),

  // 我的机器人（仅微信个人号）
  channels: () => request<{ channels: ChannelInfo[]; accounts?: ChannelAccount[] }>(
    '/api/channels',
  ),
  createChannelAccount: (body: {
    channel_name: string
    label: string
    employee_id: string
    enabled: boolean
    mode: 'bot'
    scope: 'personal'
    visibility?: 'private' | 'shared'
  }) => request<{ detail: string; account: ChannelAccount }>('/api/channel-accounts', json(body)),
  updateChannelAccount: (
    accountId: string,
    body: { label?: string; enabled?: boolean },
  ) => request<{ detail: string; account: ChannelAccount }>(
    `/api/channel-accounts/${encodeURIComponent(accountId)}`,
    { ...json(body), method: 'PATCH' },
  ),
  deleteChannelAccount: (accountId: string) =>
    request<{ detail: string }>(`/api/channel-accounts/${encodeURIComponent(accountId)}`, {
      method: 'DELETE',
    }),
  startChannelAccountConnect: (accountId: string, body: { force?: boolean } = {}) =>
    request<ChannelConnectPayload>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/connect/start`,
      json(body),
    ),
  pollChannelAccountConnect: (accountId: string, sessionId: string, verifyCode?: string) =>
    request<ChannelConnectPayload>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/connect/poll`,
      json({ session_id: sessionId, verify_code: verifyCode }),
    ),
  cancelChannelAccountConnect: (accountId: string, sessionId: string) =>
    request<ChannelConnectPayload>(
      `/api/channel-accounts/${encodeURIComponent(accountId)}/connect/cancel`,
      json({ session_id: sessionId }),
    ),

  // 定时任务（消费端当前只读：写接口需管理员，页面按真实权限提示）
  schedules: () => request<{ items: ScheduleItem[] }>('/api/schedules'),
  scheduleRuns: (scheduleId: string) =>
    request<{ items: ScheduleRun[] }>(
      `/api/schedules/${encodeURIComponent(scheduleId)}/runs`,
    ),

  // 消息中心（B4）：公告与个人通知分开展示，已读状态与小程序共用
  announcements: (page = 1, pageSize = 20) =>
    request<{ items: AnnouncementItem[]; total: number; page: number; page_size: number; unread_count?: number }>(
      `/api/announcements${query({ client: 'web', page, page_size: pageSize })}`,
    ),
  announcement: (announcementId: string) =>
    request<AnnouncementItem>(
      `/api/announcements/${encodeURIComponent(announcementId)}${query({ client: 'web' })}`,
    ),
  readAnnouncement: (announcementId: string) =>
    request<{ read_at: string }>(
      `/api/announcements/${encodeURIComponent(announcementId)}/read${query({ client: 'web' })}`,
      json({}),
    ),
  readAllAnnouncements: () =>
    request<{ updated_count: number }>(
      `/api/announcements/read-all${query({ client: 'web' })}`,
      json({}),
    ),
  notifications: (status: 'unread' | 'all' = 'all', page = 1, pageSize = 20) =>
    request<{ items: NotificationItem[]; total: number; page: number; page_size: number; unread_count?: number }>(
      `/api/notifications${query({ status, page, page_size: pageSize })}`,
    ),
  notification: (notificationId: string) =>
    request<NotificationItem>(`/api/notifications/${encodeURIComponent(notificationId)}`),
  readNotification: (notificationId: string) =>
    request<{ read_at: string }>(
      `/api/notifications/${encodeURIComponent(notificationId)}/read`,
      json({}),
    ),
  readAllNotifications: () =>
    request<{ updated_count: number }>('/api/notifications/read-all', json({})),
  unreadCount: () =>
    request<UnreadCountResponse>(`/api/notifications/unread-count${query({ client: 'web' })}`),

  // 计费中心（W4 B5-1/B5-2/B5-3；仅消费端 /api/billing/*，不调用运营端接口）
  billingAccount: () => request<BillingAccount>('/api/billing/account'),
  billingBalance: () => request<BillingBalance>('/api/billing/balance'),
  billingLots: (page = 1, pageSize = 20) =>
    request<{ enabled: boolean; items: BillingLot[]; total: number; page: number; page_size: number }>(
      `/api/billing/lots${query({ page, page_size: pageSize })}`,
    ),
  billingTransactions: (page = 1, pageSize = 20) =>
    request<{ enabled: boolean; items: BillingTransaction[]; total: number; page: number; page_size: number }>(
      `/api/billing/transactions${query({ page, page_size: pageSize })}`,
    ),
  billingUsage: (page = 1, pageSize = 20) =>
    request<{ enabled: boolean; items: BillingUsageEvent[]; total: number; page: number; page_size: number }>(
      `/api/billing/usage${query({ page, page_size: pageSize })}`,
    ),
  billingRunBill: (contextId: string) =>
    request<BillingRunBill>(`/api/billing/runs/${encodeURIComponent(contextId)}`),
  billingPackages: (client: 'web' | 'miniapp' = 'web') =>
    request<{ enabled: boolean; billing_mode?: string; items: BillingPackage[] }>(
      `/api/billing/packages${query({ client })}`,
    ),
  billingCreateOrder: (packageId: string, options: { clientType?: 'web' | 'miniapp'; channel?: string } = {}) =>
    request<{ status: string; order?: BillingOrder; detail?: string; code?: string }>(
      '/api/billing/orders',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': newIdempotencyKey() },
        body: JSON.stringify({
          package_id: packageId,
          client_type: options.clientType || 'web',
          ...(options.channel ? { channel: options.channel } : {}),
        }),
      },
    ),
  billingOrders: (page = 1, pageSize = 20, status = '') =>
    request<{ enabled: boolean; items: BillingOrder[]; total: number; page: number; page_size: number }>(
      `/api/billing/orders${query({ page, page_size: pageSize, status })}`,
    ),
  billingOrder: (orderId: string) =>
    request<{ order: BillingOrder; payments: Array<Record<string, any>>; refunds: BillingRefund[] }>(
      `/api/billing/orders/${encodeURIComponent(orderId)}`,
    ),
  billingPayOrder: (orderId: string, channel = '') =>
    request<BillingPayResult>(`/api/billing/orders/${encodeURIComponent(orderId)}/pay`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Idempotency-Key': newIdempotencyKey() },
      body: JSON.stringify({ channel }),
    }),
  billingPayment: (transactionId: string) =>
    request<BillingPaymentInfo>(`/api/billing/payments/${encodeURIComponent(transactionId)}`),
  billingCancelOrder: (orderId: string) =>
    request<{ status: string; order_id: string }>(
      `/api/billing/orders/${encodeURIComponent(orderId)}/cancel`,
      { method: 'POST', headers: { 'Idempotency-Key': newIdempotencyKey() } },
    ),
  billingMockCallback: (payload: Record<string, unknown>) =>
    request<{ code?: string; order_id?: string; duplicate?: boolean; fulfilled?: boolean }>(
      '/api/billing/payments/callback/mock',
      { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) },
    ),
  billingRefunds: (page = 1, pageSize = 20) =>
    request<{ enabled: boolean; items: BillingRefund[]; total: number; page: number; page_size: number }>(
      `/api/billing/refunds${query({ page, page_size: pageSize })}`,
    ),
  billingRefundDetail: (refundId: string) =>
    request<{
      refund: BillingRefund
      events: Array<Record<string, unknown>>
      can_cancel: boolean
    }>(`/api/billing/refunds/${encodeURIComponent(refundId)}`),
  billingCreateRefund: (orderId: string, reason: string) =>
    request<{ status: string; refund?: BillingRefund; detail?: string; code?: string; max_refundable_cents?: number; estimate_note?: string }>(
      '/api/billing/refunds',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': newIdempotencyKey() },
        body: JSON.stringify({ order_id: orderId, reason }),
      },
    ),
  billingCancelRefund: (refundId: string, reason = '') =>
    request<{ status: string; refund?: BillingRefund; detail?: string; code?: string }>(
      `/api/billing/refunds/${encodeURIComponent(refundId)}/cancel`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'Idempotency-Key': newIdempotencyKey() },
        body: JSON.stringify({ reason }),
      },
    ),
  billingMember: () => request<BillingMember>('/api/billing/member'),
  billingCheckinStatus: () => request<BillingCheckinStatus>('/api/billing/checkin'),
  billingCheckin: () =>
    request<{ status?: string; checkin_date?: string; reward_micro?: number; is_member?: boolean; already_checked_in?: boolean; detail?: string }>(
      '/api/billing/checkin',
      { method: 'POST', headers: { 'Idempotency-Key': newIdempotencyKey() } },
    ),
  billingCheckins: (page = 1, pageSize = 20) =>
    request<{ enabled: boolean; items: BillingCheckinRecord[]; total: number; page: number; page_size: number }>(
      `/api/billing/checkins${query({ page, page_size: pageSize })}`,
    ),
}
