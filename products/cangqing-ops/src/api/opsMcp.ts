import { request } from './client'

export type McpCredentialsSummary = {
  configured: boolean
  env_keys: string[]
  header_keys: string[]
  credential_keys: string[]
  updated_at: string
  connector_enabled: boolean
}

export type McpProfile = {
  profile_id: string
  connector_name: string
  display_name: string
  description: string
  category: string
  transport_type: 'http' | 'sse' | string
  endpoint_url: string
  auth_mode: 'none' | 'header' | 'env' | string
  allowed_domains: string[]
  visible_clients: string[]
  allowed_tools: string[]
  tool_policy: Record<string, unknown>
  listing_status: 'draft' | 'published' | 'paused' | 'delisted' | string
  safety_status: 'normal' | 'emergency_suspended' | string
  version: number
  published_by?: string
  published_at?: string | null
  suspended_at?: string | null
  suspended_reason?: string
  created_by?: string
  updated_by?: string
  created_at?: string
  updated_at?: string
  credentials: McpCredentialsSummary
  revisions?: McpProfileRevision[]
}

export type McpProfileRevision = {
  revision_id: string
  version_no: number
  action: string
  snapshot: Record<string, unknown>
  operator: string
  reason: string
  created_at: string
}

export type McpMeta = {
  transports: string[]
  auth_modes: string[]
  listing_statuses: string[]
  visible_clients: string[]
  tool_policy_keys: string[]
  global_allowed_domains: string[]
  transport_note: string
  credentials_note: string
}

export type McpProfileInput = {
  display_name: string
  description?: string
  category?: string
  transport_type: string
  endpoint_url: string
  auth_mode: string
  allowed_domains: string[]
  visible_clients: string[]
  allowed_tools: string[]
  tool_policy: Record<string, unknown>
}

export type McpTestResult = {
  ok: boolean
  code?: string
  message: string
  status_code?: number
  latency_ms?: number
  tested_at?: string
  profile_id?: string
}

function enc(value: string): string {
  return encodeURIComponent(value)
}

function reasonHeaders(reason: string): HeadersInit {
  return { 'X-Ops-Reason': encodeURIComponent(reason) }
}

export const opsMcpApi = {
  meta: (signal?: AbortSignal) =>
    request<McpMeta>('/api/ops/mcp/meta', { signal }),
  list: (params?: { listing_status?: string; safety_status?: string; q?: string }, signal?: AbortSignal) => {
    const query = new URLSearchParams()
    if (params?.listing_status) query.set('listing_status', params.listing_status)
    if (params?.safety_status) query.set('safety_status', params.safety_status)
    if (params?.q) query.set('q', params.q)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return request<{ items: McpProfile[]; total: number }>(`/api/ops/mcp/profiles${suffix}`, { signal })
  },
  detail: (profileId: string, signal?: AbortSignal) =>
    request<{ profile: McpProfile }>(`/api/ops/mcp/profiles/${enc(profileId)}`, { signal }),
  create: (payload: McpProfileInput & { connector_name?: string; headers?: Record<string, string>; env?: Record<string, string> }, reason: string) =>
    request<{ profile: McpProfile }>('/api/ops/mcp/profiles', {
      method: 'POST',
      json: payload,
      headers: reasonHeaders(reason),
    }),
  update: (profileId: string, payload: Partial<McpProfileInput> & { headers?: Record<string, string>; env?: Record<string, string> }, reason: string) =>
    request<{ profile: McpProfile }>(`/api/ops/mcp/profiles/${enc(profileId)}`, {
      method: 'PATCH',
      json: payload,
      headers: reasonHeaders(reason),
    }),
  writeCredentials: (profileId: string, payload: { headers?: Record<string, string>; env?: Record<string, string> }, reason: string) =>
    request<{ profile_id: string; credentials: McpCredentialsSummary }>(
      `/api/ops/mcp/profiles/${enc(profileId)}/credentials`,
      { method: 'POST', json: payload, headers: reasonHeaders(reason) },
    ),
  remove: (profileId: string, reason: string) =>
    request<{ detail: string; profile_id: string }>(`/api/ops/mcp/profiles/${enc(profileId)}`, {
      method: 'DELETE',
      headers: reasonHeaders(reason),
    }),
  test: (profileId: string, reason: string) =>
    request<McpTestResult>(`/api/ops/mcp/profiles/${enc(profileId)}/test`, {
      method: 'POST',
      headers: reasonHeaders(reason),
    }),
  publish: (profileId: string, reason: string) =>
    request<Record<string, unknown>>(`/api/ops/mcp/profiles/${enc(profileId)}/publish`, {
      method: 'POST',
      headers: reasonHeaders(reason),
    }),
  pause: (profileId: string, reason: string) =>
    request<Record<string, unknown>>(`/api/ops/mcp/profiles/${enc(profileId)}/pause`, {
      method: 'POST',
      headers: reasonHeaders(reason),
    }),
  resume: (profileId: string, reason: string) =>
    request<Record<string, unknown>>(`/api/ops/mcp/profiles/${enc(profileId)}/resume`, {
      method: 'POST',
      headers: reasonHeaders(reason),
    }),
  delist: (profileId: string, reason: string) =>
    request<Record<string, unknown>>(`/api/ops/mcp/profiles/${enc(profileId)}/delist`, {
      method: 'POST',
      headers: reasonHeaders(reason),
    }),
  emergencySuspend: (profileId: string, reason: string) =>
    request<Record<string, unknown>>(`/api/ops/mcp/profiles/${enc(profileId)}/emergency-suspend`, {
      method: 'POST',
      headers: reasonHeaders(reason),
    }),
  emergencyResume: (profileId: string, reason: string) =>
    request<Record<string, unknown>>(`/api/ops/mcp/profiles/${enc(profileId)}/emergency-resume`, {
      method: 'POST',
      headers: reasonHeaders(reason),
    }),
  revisions: (profileId: string, signal?: AbortSignal) =>
    request<{ items: McpProfileRevision[]; total: number }>(
      `/api/ops/mcp/profiles/${enc(profileId)}/revisions`,
      { signal },
    ),
}
