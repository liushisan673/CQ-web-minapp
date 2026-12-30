import { request } from './client'

export type RoutePolicyMatch = {
  intent?: string
  keywords_any?: string[]
  keywords_all?: string[]
  exclude_keywords?: string[]
  clients?: string[]
  capabilities?: string[]
  team?: Record<string, unknown>
}

export type RoutePolicy = {
  policy_id: string
  name: string
  priority: number
  match: RoutePolicyMatch
  target_type: 'agent' | 'workflow' | 'team' | string
  target_ref: string
  target_agent_version_id: string
  enabled: boolean
  version: number
  route_mode: 'single_agent' | 'multi_agent' | string
  multi_agent_whitelisted?: boolean
  created_by?: string
  updated_by?: string
  created_at?: string
  updated_at?: string
}

export type RoutePolicyInput = {
  name: string
  priority: number
  match: RoutePolicyMatch
  target_type: string
  target_ref: string
  target_agent_version_id?: string
  enabled: boolean
  route_mode: string
}

export type RoutePolicyRevision = {
  revision_id: string
  version_no: number
  action: string
  snapshot: Record<string, unknown>
  operator: string
  reason: string
  created_at: string
}

function enc(value: string): string {
  return encodeURIComponent(value)
}

export const opsRoutingApi = {
  list: (params?: { enabled?: string; q?: string }, signal?: AbortSignal) => {
    const query = new URLSearchParams()
    if (params?.enabled) query.set('enabled', params.enabled)
    if (params?.q) query.set('q', params.q)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return request<{ items: RoutePolicy[]; total: number }>(`/api/ops/route-policies${suffix}`, { signal })
  },
  detail: (policyId: string, signal?: AbortSignal) =>
    request<{ policy: RoutePolicy & { revisions: RoutePolicyRevision[] } }>(
      `/api/ops/route-policies/${enc(policyId)}`,
      { signal },
    ),
  create: (payload: RoutePolicyInput, reason: string) =>
    request<{ policy: RoutePolicy }>('/api/ops/route-policies', {
      method: 'POST',
      json: payload,
      headers: { 'X-Ops-Reason': encodeURIComponent(reason) },
    }),
  update: (policyId: string, payload: Partial<RoutePolicyInput>, reason: string) =>
    request<{ policy: RoutePolicy }>(`/api/ops/route-policies/${enc(policyId)}`, {
      method: 'PATCH',
      json: payload,
      headers: { 'X-Ops-Reason': encodeURIComponent(reason) },
    }),
  remove: (policyId: string, reason: string) =>
    request<{ detail: string; policy_id: string }>(`/api/ops/route-policies/${enc(policyId)}`, {
      method: 'DELETE',
      headers: { 'X-Ops-Reason': encodeURIComponent(reason) },
    }),
  revisions: (policyId: string, signal?: AbortSignal) =>
    request<{ items: RoutePolicyRevision[]; total: number }>(
      `/api/ops/route-policies/${enc(policyId)}/revisions`,
      { signal },
    ),
}
