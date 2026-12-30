import { ApiError, request } from './client'

export type AuditFacet = {
  value: string
  label: string
}

export type AuditListItem = {
  audit_id: string
  account_id: string
  account_name: string
  action: string
  action_label: string
  target_type: string
  target_type_label: string
  target_id: string
  reason: string
  result: string
  error_summary: string
  ip: string
  created_at: string
}

export type AuditDiffEntry = {
  field: string
  label: string
  before: string
  after: string
  masked: boolean
}

export type AuditDetail = AuditListItem & {
  user_agent: string
  request_id: string
  before: Record<string, string>
  after: Record<string, string>
  diff: AuditDiffEntry[]
}

export type AuditListResponse = {
  items: AuditListItem[]
  total: number
  page: number
  page_size: number
  facets?: {
    actions?: AuditFacet[]
    target_types?: AuditFacet[]
  }
}

export type AuditFilters = {
  account?: string
  action?: string
  target_type?: string
  target_id?: string
  result?: string
  start?: string
  end?: string
  keyword?: string
  page?: number
  page_size?: number
}

export type LoginAttempt = {
  attempt_id: string
  username: string
  ip: string
  result: string
  reason: string
  created_at: string
}

export type LoginAttemptListResponse = {
  items: LoginAttempt[]
  total: number
  page: number
  page_size: number
}

export type LoginAttemptFilters = {
  username?: string
  result?: string
  start?: string
  end?: string
  page?: number
  page_size?: number
}

export type LoginRecordScope = 'ops' | 'consumer'

export type ConsumerLoginRecord = {
  session_id: string
  user_id: string
  username_masked: string
  client_type: string
  device_summary: string
  created_at: string
  last_seen_at: string
  revoked_at: string | null
  revoked_reason: string
  status: 'active' | 'revoked' | 'expired' | string
  ip_masked: string
}

export type UnifiedLoginRecord = LoginAttempt & Partial<ConsumerLoginRecord>

export type UnifiedLoginRecordsResponse = {
  scope: LoginRecordScope
  items: UnifiedLoginRecord[]
  total: number
  page: number
  page_size: number
  boundary: string
}

export type UnifiedLoginRecordFilters = {
  scope: LoginRecordScope
  keyword?: string
  result?: string
  start?: string
  end?: string
  page?: number
  page_size?: number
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

/** 运营端 O9 审计中心接口（操作审计 / 登录记录；计费审计等 B5-1 未开通）。 */
export const opsAuditApi = {
  list: (filters: AuditFilters = {}, signal?: AbortSignal) =>
    request<AuditListResponse>(`/api/ops/audit${toQuery(filters)}`, { signal }),

  detail: (auditId: string, signal?: AbortSignal) =>
    request<{ item: AuditDetail }>(`/api/ops/audit/${encodeURIComponent(auditId)}`, {
      signal,
    }),

  exportCsv: async (filters: AuditFilters = {}): Promise<void> => {
    const query = toQuery({
      account: filters.account,
      action: filters.action,
      target_type: filters.target_type,
      target_id: filters.target_id,
      result: filters.result,
      start: filters.start,
      end: filters.end,
      keyword: filters.keyword,
    })
    const response = await fetch(`/api/ops/audit/export${query}`, {
      method: 'POST',
      credentials: 'include',
      headers: {
        'X-Ops-Reason': encodeURIComponent('导出操作审计记录'),
        'Idempotency-Key':
          typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
            ? crypto.randomUUID()
            : `${Date.now()}-${Math.random().toString(16).slice(2)}`,
      },
    })
    if (!response.ok) {
      if (response.status === 401 && typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('cq-ops:unauthorized'))
      }
      let message = `导出失败（HTTP ${response.status}）`
      try {
        const payload = (await response.json()) as { detail?: string; message?: string }
        if (payload?.detail) message = payload.detail
        else if (payload?.message) message = payload.message
      } catch {
        // 非 JSON 错误响应，保留默认提示
      }
      throw new ApiError({ status: response.status, message })
    }
    const blob = await response.blob()
    if (typeof URL === 'undefined' || typeof document === 'undefined') return
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = 'ops-audit-export.csv'
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  },

  loginAttempts: (filters: LoginAttemptFilters = {}, signal?: AbortSignal) =>
    request<LoginAttemptListResponse>(
      `/api/ops/auth/login-attempts${toQuery(filters)}`,
      { signal },
    ),

  /** O9 统一登录记录：scope=ops 运营登录 / scope=consumer 消费端脱敏会话记录。 */
  loginRecords: (filters: UnifiedLoginRecordFilters, signal?: AbortSignal) =>
    request<UnifiedLoginRecordsResponse>(
      `/api/ops/login-records${toQuery(filters as Record<string, string | number | undefined>)}`,
      { signal },
    ),
}
