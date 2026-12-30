/**
 * 运营端 O1 可视化面板接口（`/api/ops/analytics/*`）。
 * - 只读聚合：全部带口径元信息与可用性标记；空数据返回空态不填假 0；
 * - 计费依赖指标（conversion/credits/cost）在计费模式 off 时返回 available=false；
 * - 导出需 `ops.analytics.export` + `X-Ops-Reason`，CSV 防注入/脱敏/留审计。
 */
import { ApiError, request } from './client'

export type MetricEnvelope = {
  key: string
  label: string
  definition: string
  definition_status?: string
  source: string
  period: string
  timezone?: string
  version?: string
  available: boolean
  unavailable_reason?: string
  updated_at?: string
  empty?: boolean
  value: unknown
}

export type AnalyticsOverview = {
  available: boolean
  stat_date: string | null
  from: string
  to: string
  client: string
  today_increment_enabled: boolean
  min_group_threshold: number
  metrics: Record<string, MetricEnvelope>
}

export type TrendPoint = { date: string; bucket: string; value: number }

export type TrendsResponse = {
  metric: string
  granularity: 'day' | 'week' | 'month'
  definition: Record<string, unknown>
  empty: boolean
  client?: string
  client_filter_applied?: boolean
  points: TrendPoint[]
}

export type RetentionRow = { cohort: string; users: number; rates: Record<string, number | null> }

export type RetentionResponse = {
  definition: Record<string, unknown>
  periods: number[]
  empty: boolean
  rows: RetentionRow[]
}

export type ActivityHour = {
  hour: number
  events: number
  active_users: number
  active_seconds: number
}

export type ActivityResponse = {
  definition: Record<string, unknown>
  timezone: string
  empty: boolean
  hours: ActivityHour[]
  total_active_seconds: number
  method: string
}

export type DistributionRow = { label: string; users: number; merged_groups?: number }

export type DistributionResponse = {
  definition: Record<string, unknown>
  min_group_threshold: number
  empty: boolean
  rows: { grade: DistributionRow[]; client: DistributionRow[] }
}

export type DevicesResponse = {
  definition: Record<string, unknown>
  min_group_threshold: number
  empty: boolean
  rows: DistributionRow[]
}

export type BillingMetricResponse = MetricEnvelope & {
  value: Record<string, unknown> | null
}

export type AnalyticsFilters = { from?: string; to?: string; client?: string }
export type TrendFilters = AnalyticsFilters & {
  metric: string
  granularity: 'day' | 'week' | 'month'
}
export type RetentionFilters = { cohort?: string; period?: string }

function toQuery(filters: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(filters)) {
    if (value === undefined || value === null || value === '') continue
    search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

function newKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

export const analyticsApi = {
  overview: (filters: AnalyticsFilters = {}, signal?: AbortSignal) =>
    request<AnalyticsOverview>(`/api/ops/analytics/overview${toQuery(filters)}`, { signal }),

  trends: (filters: TrendFilters, signal?: AbortSignal) =>
    request<TrendsResponse>(
      `/api/ops/analytics/trends${toQuery({
        metric: filters.metric, granularity: filters.granularity,
        from: filters.from, to: filters.to, client: filters.client,
      })}`,
      { signal },
    ),

  retention: (filters: RetentionFilters & AnalyticsFilters = {}, signal?: AbortSignal) =>
    request<RetentionResponse>(
      `/api/ops/analytics/retention${toQuery({
        cohort: filters.cohort, period: filters.period,
        from: filters.from, to: filters.to, client: filters.client,
      })}`,
      { signal },
    ),

  activity: (filters: AnalyticsFilters = {}, signal?: AbortSignal) =>
    request<ActivityResponse>(`/api/ops/analytics/activity${toQuery(filters)}`, { signal }),

  conversion: (filters: AnalyticsFilters = {}, signal?: AbortSignal) =>
    request<BillingMetricResponse>(`/api/ops/analytics/conversion${toQuery(filters)}`, { signal }),

  credits: (filters: AnalyticsFilters = {}, signal?: AbortSignal) =>
    request<BillingMetricResponse>(`/api/ops/analytics/credits${toQuery(filters)}`, { signal }),

  cost: (filters: AnalyticsFilters = {}, signal?: AbortSignal) =>
    request<BillingMetricResponse>(`/api/ops/analytics/cost${toQuery(filters)}`, { signal }),

  distribution: (filters: AnalyticsFilters = {}, signal?: AbortSignal) =>
    request<DistributionResponse>(`/api/ops/analytics/distribution${toQuery(filters)}`, { signal }),

  devices: (filters: AnalyticsFilters = {}, signal?: AbortSignal) =>
    request<DevicesResponse>(`/api/ops/analytics/devices${toQuery(filters)}`, { signal }),

  exportCsv: async (filters: AnalyticsFilters, reason: string): Promise<void> => {
    const query = toQuery({ from: filters.from, to: filters.to, client: filters.client })
    const response = await fetch(`/api/ops/analytics/export${query}`, {
      method: 'POST',
      credentials: 'include',
      headers: {
        'X-Ops-Reason': encodeURIComponent(reason),
        'Idempotency-Key': newKey(),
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
    link.download = 'ops-analytics.csv'
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  },
}
