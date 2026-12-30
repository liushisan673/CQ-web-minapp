/**
 * 运营端 O2 用户管理接口（`/api/ops/users*`）。
 * - 只读接口按 `ops.user.read` 权限裁剪脱敏；完整手机号需 `ops.user.pii.read`（后端审计）；
 * - 写操作统一携带 `X-Ops-Reason`（URL 编码）与 `Idempotency-Key`，
 *   一次性 `X-Ops-Reauth` 由 client.ts 的 reauth 处理器自动补齐；
 * - 不返回私人会话正文/文件内容/Core 数据，不展示 `device_key_hash`。
 */
import { request } from './client'

export type UserStatus = 'active' | 'disabled' | 'pending_deletion' | 'deleted'
export type UserSort = 'created_at_desc' | 'created_at_asc' | 'updated_at_desc'

export type UserUsage = {
  active_days: number
  active_seconds: number
  session_count: number
  message_count: number
  preferred_client: string
  source: string
}

export type UserCredit = {
  available_micro?: number
  frozen_micro?: number
  wallet_status?: string
  recharge_cents?: number
  refund_cents?: number
  credits_consumed_micro?: number
  source?: string
  available?: boolean
  reason?: string
}

export type UserItem = {
  user_id: string
  username: string
  display_name: string
  phone_masked: string
  phone_full: string | null
  wechat_bound: boolean
  open_id_masked: string
  union_id_masked: string
  wechat_nickname: string
  wechat_provider_type: string
  registered_at: string
  last_login_at: string | null
  status: UserStatus
  deletion_requested_at: string | null
  deletion_effective_at: string | null
  source: string
  usage?: UserUsage
  credit?: UserCredit
}

export type UserListFilters = {
  q?: string
  status?: UserStatus
  registered_from?: string
  registered_to?: string
  sort?: UserSort
  page?: number
  page_size?: number
}

export type UserListResponse = {
  total: number
  page: number
  page_size: number
  items: UserItem[]
  pii_granted: boolean
}

export type PrivacyConsent = {
  doc_type: string
  doc_version: string
  client_type: string
  accepted_at: string
}

export type UserDevice = {
  device_id: string
  client_type: string
  device_type: string
  device_model: string
  os_name: string
  os_version: string
  browser_name: string
  browser_version: string
  app_version: string
  first_seen_at: string
  last_seen_at: string
  last_ip_masked: string
  status: string
}

export type UserLoginRecord = {
  session_id: string
  client_type: string
  device_summary: string
  user_agent_summary: string
  created_at: string
  last_seen_at: string
  expires_at: string
  revoked_at: string | null
  revoked_reason: string
  ip_masked: string
}

export type UserAuditItem = {
  audit_id: string
  action: string
  before: Record<string, unknown>
  after: Record<string, unknown>
  reason: string
  result: string
  created_at: string
}

export type ImpactPreview = {
  consumer_data: {
    sessions: number
    projects: number
    devices: number
    notifications: number
    activity_events: number
    active_sessions: number
  }
  core_untouched: boolean
  audit_finance_untouched: boolean
  note: string
}

export type UserDetail = UserItem & {
  privacy_consents: PrivacyConsent[] | null
  credit_summary: { available: boolean; reason?: string; data?: UserCredit }
  impact: ImpactPreview
}

export type CleanupJobStep = {
  step_no: number
  name: string
  status: string
  detail: string
}

export type CleanupJob = {
  job_id: string
  job_type: string
  biz_key: string
  status: string
  attempts: number
  max_attempts: number
  last_error: string
  created_at: string
  updated_at: string
  steps: CleanupJobStep[]
}

export type UserActionResponse = {
  detail: string
  action: string
  user_id: string
  impact?: ImpactPreview
  duplicate?: boolean
  status?: string
  sessions_revoked?: number
  sessions_deleted?: number
  data_deleted?: boolean
  cleaned?: Record<string, unknown>
  cleanup_job_id?: string
  job_type?: string
  core_untouched?: boolean
  note?: string
}

export type WriteOptions = { reason: string; idempotencyKey?: string }

function toQuery(filters: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(filters)) {
    if (value === undefined || value === null || value === '') continue
    search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

function writeHeaders(options: WriteOptions): HeadersInit {
  const headers: Record<string, string> = {
    'X-Ops-Reason': encodeURIComponent(options.reason),
  }
  if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey
  return headers
}

function enc(value: string): string {
  return encodeURIComponent(value)
}

export const usersApi = {
  list: (filters: UserListFilters = {}, signal?: AbortSignal) =>
    request<UserListResponse>(`/api/ops/users${toQuery(filters)}`, { signal }),

  detail: (userId: string, signal?: AbortSignal) =>
    request<UserDetail>(`/api/ops/users/${enc(userId)}`, { signal }),

  impact: (userId: string, signal?: AbortSignal) =>
    request<ImpactPreview>(`/api/ops/users/${enc(userId)}/impact`, { signal }),

  devices: (userId: string, signal?: AbortSignal) =>
    request<{ items: UserDevice[]; device_key_hash_exposed: boolean }>(
      `/api/ops/users/${enc(userId)}/devices`, { signal },
    ),

  stats: (userId: string, signal?: AbortSignal) =>
    request<UserUsage>(`/api/ops/users/${enc(userId)}/stats`, { signal }),

  creditSummary: (userId: string, signal?: AbortSignal) =>
    request<{ available: boolean; reason?: string; data?: UserCredit }>(
      `/api/ops/users/${enc(userId)}/credit-summary`, { signal },
    ),

  loginRecords: (userId: string, signal?: AbortSignal) =>
    request<{ items: UserLoginRecord[] }>(`/api/ops/users/${enc(userId)}/login-records`, { signal }),

  audit: (userId: string, signal?: AbortSignal) =>
    request<{ items: UserAuditItem[] }>(`/api/ops/users/${enc(userId)}/audit`, { signal }),

  disable: (userId: string, options: WriteOptions) =>
    request<UserActionResponse>(`/api/ops/users/${enc(userId)}/disable`, {
      method: 'POST', headers: writeHeaders(options),
    }),

  enable: (userId: string, options: WriteOptions) =>
    request<UserActionResponse>(`/api/ops/users/${enc(userId)}/enable`, {
      method: 'POST', headers: writeHeaders(options),
    }),

  forceLogout: (userId: string, options: WriteOptions) =>
    request<UserActionResponse>(`/api/ops/users/${enc(userId)}/force-logout`, {
      method: 'POST', headers: writeHeaders(options),
    }),

  processDeletion: (userId: string, options: WriteOptions) =>
    request<UserActionResponse>(`/api/ops/users/${enc(userId)}/deletion/process`, {
      method: 'POST', headers: writeHeaders(options),
    }),

  eraseConsumerData: (userId: string, options: WriteOptions) =>
    request<UserActionResponse>(`/api/ops/users/${enc(userId)}/erase-consumer-data`, {
      method: 'POST', headers: writeHeaders(options),
    }),

  cleanupJob: (jobId: string, signal?: AbortSignal) =>
    request<CleanupJob>(`/api/ops/cleanup-jobs/${enc(jobId)}`, { signal }),
}
