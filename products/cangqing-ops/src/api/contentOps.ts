/**
 * 运营端 O7 内容运营 + O9 后台任务治理接口（全部 /api/ops/*）。
 * 写操作统一带 X-Ops-Reason（URL 编码）；一次性 X-Ops-Reauth 由 client.ts 的 reauth 处理器自动补齐。
 */
import { request } from './client'

export type ClientType = 'web' | 'miniapp'
export type AnnouncementStatus = 'draft' | 'scheduled' | 'published' | 'offline' | 'expired' | 'archived'
export type AnnouncementLevel = 'info' | 'notice' | 'warning'
export type BatchStatus = 'draft' | 'pending' | 'processing' | 'succeeded' | 'partial_failed' | 'failed' | 'cancelled'

export type Announcement = {
  announcement_id: string
  title: string
  body: string
  content_format: 'markdown' | 'plain'
  level: AnnouncementLevel
  clients: ClientType[]
  target_scope: 'all' | 'grade'
  target_grades: string[]
  popup_enabled: boolean
  pinned: boolean
  start_at?: string | null
  end_at?: string | null
  status: AnnouncementStatus
  published_at?: string | null
  archived_at?: string | null
  copied_from_announcement_id: string
  created_by: string
  created_at: string
  updated_at: string
}

export type AnnouncementInput = {
  title: string
  body: string
  content_format?: 'markdown' | 'plain'
  level?: AnnouncementLevel
  clients?: ClientType[]
  target_scope?: 'all' | 'grade'
  target_grades?: string[]
  popup_enabled?: boolean
  pinned?: boolean
  start_at?: string | null
  end_at?: string | null
}

export type NotificationBatch = {
  batch_id: string
  title: string
  body: string
  content_format: 'markdown' | 'plain'
  level: AnnouncementLevel
  type: string
  target_scope: string
  target_filter_json: string
  dedupe_key: string
  idempotency_key: string
  status: BatchStatus
  target_count: number
  resolved_count: number
  delivered_count: number
  failed_count: number
  target_resolved_at?: string | null
  created_by: string
  created_at: string
  updated_at: string
}

export type BatchInput = {
  title: string
  body: string
  content_format?: 'markdown' | 'plain'
  level?: AnnouncementLevel
  type?: string
  target_scope?: string
  target_filter?: Record<string, unknown>
  dedupe_key?: string
}

export type DeliveryItem = {
  delivery_id: string
  status: string
  attempts: number
  last_error: string
  created_at: string
  updated_at: string
}

export type EndConfigVersion = {
  version_id: string
  version_no: number
  snapshot: Record<string, unknown>
  change_summary: string
  status: 'active' | 'archived'
  created_by: string
  published_at: string
}

export type EndConfigResponse = {
  client: ClientType
  draft: Record<string, unknown>
  draft_version: number
  active_version_id: string
  versions: EndConfigVersion[]
}

export type PrivacyDocument = {
  doc_id: string
  doc_type: string
  version: string
  title: string
  content: string
  content_format: string
  effective_at: string
  status: string
  change_summary: string
  created_by: string
  published_by: string
  published_at?: string | null
  created_at: string
  updated_at: string
}

export type PrivacyConsent = {
  consent_id: string
  user_id?: string
  doc_type: string
  doc_version: string
  client_type: string
  accepted_at: string
  ip_masked?: string
  user_agent_summary?: string
  action?: string
  created_at?: string
}

export type BackgroundJob = {
  job_id: string
  tenant_id: string
  job_type: string
  biz_key: string
  status: string
  payload: Record<string, unknown>
  run_at?: string | null
  lease_owner: string
  lease_expires_at?: string | null
  attempts: number
  max_attempts: number
  last_error: string
  dead_letter_at?: string | null
  dead_letter_reason: string
  created_at: string
  updated_at: string
  events?: Array<{
    event_id: string
    from_status: string
    to_status: string
    attempts: number
    worker: string
    detail: string
    created_at: string
  }>
}

function toQuery(filters: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(filters)) {
    if (value === undefined || value === null || value === '') continue
    search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

function reasonHeaders(reason?: string): HeadersInit | undefined {
  if (!reason) return undefined
  return { 'X-Ops-Reason': encodeURIComponent(reason) }
}

function enc(value: string): string {
  return encodeURIComponent(value)
}

export const contentOpsApi = {
  // 公告
  listAnnouncements: (filters: { status?: string; page?: number; page_size?: number } = {}, signal?: AbortSignal) =>
    request<{ items: Announcement[]; total: number; page: number; page_size: number }>(
      `/api/ops/announcements${toQuery(filters)}`, { signal },
    ),
  createAnnouncement: (payload: AnnouncementInput, reason: string) =>
    request<Announcement>('/api/ops/announcements', {
      method: 'POST', json: payload, headers: reasonHeaders(reason),
    }),
  updateAnnouncement: (id: string, payload: Partial<AnnouncementInput>, reason: string) =>
    request<Announcement>(`/api/ops/announcements/${enc(id)}`, {
      method: 'PATCH', json: payload, headers: reasonHeaders(reason),
    }),
  deleteAnnouncement: (id: string, reason: string) =>
    request<{ deleted: boolean }>(`/api/ops/announcements/${enc(id)}`, {
      method: 'DELETE', headers: reasonHeaders(reason),
    }),
  publishAnnouncement: (id: string, payload: { start_at?: string | null; end_at?: string | null }, reason: string) =>
    request<Announcement>(`/api/ops/announcements/${enc(id)}/publish`, {
      method: 'POST', json: payload, headers: reasonHeaders(reason),
    }),
  offlineAnnouncement: (id: string, reason: string) =>
    request<Announcement>(`/api/ops/announcements/${enc(id)}/offline`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  copyAnnouncement: (id: string, reason: string) =>
    request<Announcement>(`/api/ops/announcements/${enc(id)}/copy`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  archiveAnnouncement: (id: string, reason: string) =>
    request<Announcement>(`/api/ops/announcements/${enc(id)}/archive`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),

  // 通知批次
  listBatches: (filters: { status?: string; page?: number; page_size?: number } = {}, signal?: AbortSignal) =>
    request<{ items: NotificationBatch[]; total: number; page: number; page_size: number }>(
      `/api/ops/notifications${toQuery(filters)}`, { signal },
    ),
  createBatch: (payload: BatchInput, reason: string, idempotencyKey?: string) =>
    request<NotificationBatch>('/api/ops/notifications', {
      method: 'POST', json: payload, headers: {
        ...(reasonHeaders(reason) ?? {}),
        ...(idempotencyKey ? { 'Idempotency-Key': idempotencyKey } : {}),
      },
    }),
  sendBatch: (id: string, reason: string) =>
    request<NotificationBatch & { preview_target_count?: number }>(
      `/api/ops/notifications/${enc(id)}/send`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),
  retryFailed: (id: string, reason: string) =>
    request<{ retried: number }>(`/api/ops/notifications/${enc(id)}/retry-failed`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  listDeliveries: (id: string, page = 1, page_size = 20) =>
    request<{
      summary: Record<string, number>
      items: DeliveryItem[]
      page: number
      page_size: number
    }>(`/api/ops/notifications/${enc(id)}/deliveries${toQuery({ page, page_size })}`),

  // 端配置
  getEndConfig: (client: ClientType, signal?: AbortSignal) =>
    request<EndConfigResponse>(`/api/ops/end-config/${client}`, { signal }),
  saveEndConfigDraft: (client: ClientType, payload: {
    draft_version: number
    snapshot: Record<string, unknown>
    change_summary: string
  }, reason: string) =>
    request<{ client: ClientType; draft: Record<string, unknown>; draft_version: number }>(
      `/api/ops/end-config/${client}/draft`,
      { method: 'PUT', json: payload, headers: reasonHeaders(reason) },
    ),
  publishEndConfig: (client: ClientType, draft_version: number, reason: string) =>
    request<{ client: ClientType; version_id: string; version_no: number }>(
      `/api/ops/end-config/${client}/publish`,
      { method: 'POST', json: { draft_version }, headers: reasonHeaders(reason) },
    ),
  rollbackEndConfig: (client: ClientType, version_id: string, reason: string) =>
    request<{ client: ClientType; version_id: string; version_no: number }>(
      `/api/ops/end-config/${client}/rollback`,
      { method: 'POST', json: { version_id }, headers: reasonHeaders(reason) },
    ),

  // 隐私协议（B9-1 已落地，权限 ops.privacy.read/manage）
  listPrivacyDocuments: (filters: { doc_type?: string; status?: string } = {}, signal?: AbortSignal) =>
    request<{ items: PrivacyDocument[] }>(`/api/ops/privacy-documents${toQuery(filters)}`, { signal }),
  createPrivacyDocument: (payload: {
    doc_type: string; version: string; title: string; content: string
    content_format?: string; effective_at?: string; change_summary?: string
  }) => request<PrivacyDocument>('/api/ops/privacy-documents', { method: 'POST', json: payload }),
  updatePrivacyDocument: (docId: string, payload: {
    title?: string; content?: string; content_format?: string
    effective_at?: string; change_summary?: string
  }) => request<PrivacyDocument>(`/api/ops/privacy-documents/${enc(docId)}`, {
    method: 'PATCH', json: payload,
  }),
  deletePrivacyDocument: (docId: string) =>
    request<{ deleted: boolean }>(`/api/ops/privacy-documents/${enc(docId)}`, { method: 'DELETE' }),
  publishPrivacyDocument: (docId: string, payload: { effective_at?: string; reason?: string } = {}) =>
    request<{ detail?: string; document?: PrivacyDocument }>(
      `/api/ops/privacy-documents/${enc(docId)}/publish`,
      { method: 'POST', json: payload },
    ),
  listPrivacyConsents: (filters: { doc_type?: string; doc_version?: string } = {}) =>
    request<{ items: PrivacyConsent[] }>(`/api/ops/privacy-consents${toQuery(filters)}`),

  // B7-2 后台任务治理（O9 审计接入）
  listJobs: (filters: { status?: string; job_type?: string; page?: number; page_size?: number } = {}, signal?: AbortSignal) =>
    request<{ items: BackgroundJob[]; total: number; page: number; page_size: number }>(
      `/api/ops/background-jobs${toQuery(filters)}`, { signal },
    ),
  getJob: (id: string) => request<BackgroundJob>(`/api/ops/background-jobs/${enc(id)}`),
  replayJob: (id: string, reason: string) =>
    request<BackgroundJob>(`/api/ops/background-jobs/${enc(id)}/replay`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  recoverJobs: (reason: string) =>
    request<Record<string, number>>('/api/ops/background-jobs/recover', {
      method: 'POST', headers: reasonHeaders(reason),
    }),
}
