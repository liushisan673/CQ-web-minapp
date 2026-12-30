import { request } from './client'

export type FilesMeta = {
  watermark_available: boolean
  watermark_pending_reason: string
  watermark_note: string
  scope_types: string[]
  client_types: string[]
  variables: Array<{ key: string; label: string }>
  style_schema: Record<string, Record<string, unknown>>
  supported_file_types: string[]
  file_policy_schema: Array<{ key: string; label: string; type: string; min?: number; max?: number }>
  storage: Record<string, unknown>
  vector: Record<string, unknown>
}

export type WatermarkVersion = {
  version_id: string
  policy_id: string
  version_no: number
  content_template: string
  style: Record<string, unknown>
  status: string
  effective_at?: string | null
  published_by?: string
  published_at?: string | null
  note?: string
  created_by?: string
  created_at?: string
}

export type WatermarkPolicy = {
  policy_id: string
  name: string
  scope_type: string
  scope_value: Record<string, unknown>
  client_types: string[]
  file_types: string[]
  priority: number
  status: string
  active_version_id: string
  created_by?: string
  updated_by?: string
  created_at?: string
  updated_at?: string
  active_version?: WatermarkVersion | null
  draft_version?: WatermarkVersion | null
  latest_version?: WatermarkVersion | null
  available?: boolean
  versions?: WatermarkVersion[]
}

export type WatermarkPreview = {
  available: boolean
  reason?: string
  preview_text: string
  sample_context?: Record<string, string>
  note: string
}

export type FilePolicyResponse = {
  schema: FilesMeta['file_policy_schema']
  values: Record<string, unknown>
  note?: string
}

export type ExportTask = {
  job_id: string
  job_type: string
  biz_key: string
  status: string
  attempts: number
  max_attempts: number
  last_error: string
  created_at: string
  updated_at: string
  dead_letter_reason?: string
  payload: Record<string, unknown>
}

export type StorageOverview = {
  available: boolean
  has_data: boolean
  totals: { file_count: number; total_bytes: number }
  counts: { project_files: number; knowledge_document_versions: number }
  by_content_type: Array<{ content_type: string; count: number; bytes: number }>
  by_month: Array<{ month: string; count: number; bytes: number }>
  watermark_applied_total: number
  export_tasks: {
    total: number
    succeeded: number
    failed: number
    dead_letter: number
    pending: number
    success_rate: number | null
  }
  storage: Record<string, unknown>
  vector: Record<string, unknown>
  note: string
}

function enc(value: string): string {
  return encodeURIComponent(value)
}

function reasonHeaders(reason: string): HeadersInit {
  return { 'X-Ops-Reason': encodeURIComponent(reason) }
}

export const filesOpsApi = {
  meta: (signal?: AbortSignal) =>
    request<FilesMeta>('/api/ops/files/meta', { signal }),

  listWatermarkPolicies: (params?: { status?: string; q?: string }, signal?: AbortSignal) => {
    const query = new URLSearchParams()
    if (params?.status) query.set('status', params.status)
    if (params?.q) query.set('q', params.q)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return request<{ items: WatermarkPolicy[]; total: number; available: boolean }>(
      `/api/ops/files/watermark-policies${suffix}`,
      { signal },
    )
  },
  getWatermarkPolicy: (policyId: string, signal?: AbortSignal) =>
    request<{ policy: WatermarkPolicy }>(`/api/ops/files/watermark-policies/${enc(policyId)}`, { signal }),
  createWatermarkPolicy: (
    payload: {
      name: string
      scope_type: string
      scope_value?: Record<string, unknown>
      client_types: string[]
      file_types: string[]
      priority: number
      content_template: string
      style: Record<string, unknown>
      note?: string
    },
    reason: string,
  ) =>
    request<{ policy: WatermarkPolicy }>('/api/ops/files/watermark-policies', {
      method: 'POST', json: payload, headers: reasonHeaders(reason),
    }),
  updateWatermarkPolicy: (
    policyId: string,
    payload: {
      name?: string
      scope_type?: string
      scope_value?: Record<string, unknown>
      client_types?: string[]
      file_types?: string[]
      priority?: number
      content_template?: string
      style?: Record<string, unknown>
      note?: string
    },
    reason: string,
  ) =>
    request<{ policy: WatermarkPolicy }>(`/api/ops/files/watermark-policies/${enc(policyId)}`, {
      method: 'PATCH', json: payload, headers: reasonHeaders(reason),
    }),
  previewWatermark: (
    policyId: string,
    payload: { content_template?: string; style?: Record<string, unknown> },
  ) =>
    request<WatermarkPreview>(`/api/ops/files/watermark-policies/${enc(policyId)}/preview`, {
      method: 'POST', json: payload,
    }),
  publishWatermark: (policyId: string, reason: string) =>
    request<{ policy: WatermarkPolicy; version_id: string; version_no: number }>(
      `/api/ops/files/watermark-policies/${enc(policyId)}/publish`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),
  rollbackWatermark: (policyId: string, versionId: string, reason: string) =>
    request<{ policy: WatermarkPolicy; version_id: string; version_no: number }>(
      `/api/ops/files/watermark-policies/${enc(policyId)}/rollback`,
      { method: 'POST', json: { version_id: versionId }, headers: reasonHeaders(reason) },
    ),
  disableWatermark: (policyId: string, reason: string) =>
    request<{ policy: WatermarkPolicy }>(`/api/ops/files/watermark-policies/${enc(policyId)}/disable`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  archiveWatermark: (policyId: string, reason: string) =>
    request<{ policy: WatermarkPolicy }>(`/api/ops/files/watermark-policies/${enc(policyId)}/archive`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  listVersions: (policyId: string, signal?: AbortSignal) =>
    request<{ items: WatermarkVersion[]; total: number }>(
      `/api/ops/files/watermark-policies/${enc(policyId)}/versions`,
      { signal },
    ),

  getFilePolicies: (signal?: AbortSignal) =>
    request<FilePolicyResponse>('/api/ops/files/policies', { signal }),
  updateFilePolicies: (values: Record<string, unknown>, reason: string) =>
    request<FilePolicyResponse>('/api/ops/files/policies', {
      method: 'PUT', json: { values }, headers: reasonHeaders(reason),
    }),

  listExportTasks: (params?: { status?: string; page?: number; page_size?: number }, signal?: AbortSignal) => {
    const query = new URLSearchParams()
    if (params?.status) query.set('status', params.status)
    if (params?.page) query.set('page', String(params.page))
    if (params?.page_size) query.set('page_size', String(params.page_size))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return request<{ items: ExportTask[]; total: number; page: number; page_size: number; note: string }>(
      `/api/ops/files/export-tasks${suffix}`,
      { signal },
    )
  },
  retryExportTask: (jobId: string, reason: string) =>
    request<{ job_id: string; status: string; retried: boolean }>(
      `/api/ops/files/export-tasks/${enc(jobId)}/retry`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),

  storageOverview: (signal?: AbortSignal) =>
    request<StorageOverview>('/api/ops/files/storage-overview', { signal }),
}
