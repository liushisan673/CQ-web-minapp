import { request } from './client'

/** O5 知识场景平台真实 API 封装（全部走 /api/ops/knowledge 与运营会话 Cookie）。 */

export type ApiPage = {
  limit: number
  next_cursor: string | null
  has_more: boolean
  total?: number
}

type Envelope<T> = { data: T; meta?: { request_id?: string } }

export type KnowledgeScene = {
  id: string
  scene_key: string
  name: string
  description: string
  icon: string
  status: 'draft' | 'active' | 'disabled' | 'archived' | string
  metadata_schema: Record<string, unknown>
  metadata_schema_version: number
  retrieval_config: Record<string, unknown>
  retrieval_config_version: number
  created_by: string
  updated_by: string
  created_at: string
  updated_at: string
  archived_at?: string | null
  base_count?: number
  document_count?: number
  ready_document_count?: number
  failed_document_count?: number
  active_agent_count?: number
  pending_job_count?: number
  retrieval_health?: string
  retrieval_health_reason?: string
}

export type KnowledgeBase = {
  id: string
  scene_id: string
  base_key: string
  name: string
  description: string
  base_type: string
  status: string
  retrieval_config?: unknown
  retrieval_config_version: number
  metadata: Record<string, unknown>
  document_count?: number
  ready_document_count?: number
  failed_document_count?: number
  pending_job_count?: number
  retrieval_health?: string
  retrieval_health_reason?: string
  created_at: string
  updated_at: string
}

export type KnowledgeVersion = {
  id: string
  document_id: string
  version_no: number
  file_name: string
  mime_type: string
  file_size: number
  content_sha256: string
  parser_name?: string | null
  parser_version?: string | null
  status: string
  source_info: Record<string, unknown>
  created_by: string
  created_at: string
  error_code?: string | null
  error_message?: string | null
}

export type KnowledgeDocument = {
  id: string
  scene_id: string
  knowledge_base_id: string
  document_key: string
  file_name: string
  source: string
  content_type: string
  mime_type: string
  metadata: Record<string, unknown>
  metadata_schema_version: number
  current_version_id: string | null
  current_version?: KnowledgeVersion | null
  status: string
  deleted_at?: string | null
  latest_ingest_status?: string
  latest_ingest_run_id?: string
  versions_count?: number
  latest_ingest_run?: KnowledgeIngestRun | null
  retrieval_health?: string
  created_at: string
  updated_at: string
}

export type KnowledgeIngestRun = {
  id: string
  scene_id: string
  knowledge_base_id: string
  document_id: string
  document_version_id: string
  job_id?: string | null
  status: string
  progress: number
  stage: string
  attempt: number
  chunk_count: number
  embedding_count: number
  vector_indexed_count: number
  fts_indexed_count: number
  retrieval_health: string
  error_code?: string | null
  error_message?: string | null
  created_at: string
  updated_at: string
  started_at?: string | null
  finished_at?: string | null
}

export type KnowledgeChunk = {
  chunk_id: string
  chunk_no: number
  kind: string
  heading_path: string
  locator: string
  text: string
  char_start: number
  char_end: number
  metadata: Record<string, unknown>
}

export type RetrievalSource = {
  scene_id: string
  knowledge_base_id: string
  document_id: string
  document_version_id: string
  file_name: string
  heading_path: string
  locator: string | null
  kind?: string
  chunk_no?: number
}

export type RetrievalResult = {
  chunk_id: string
  score: number
  text: string
  source: RetrievalSource
  metadata?: Record<string, unknown>
}

export type RetrievalHealth = {
  scene_id?: string
  knowledge_base_id?: string
  retrieval_health: string
  retrieval_mode: string
  reason?: string
  vector_available?: boolean
  fts_available?: boolean
  documents_ready?: number
  affected_kb_ids?: string[]
  last_success_at?: string | null
  last_checked_at?: string
  bases?: RetrievalHealth[]
}

export type RetrievalTestResult = {
  results: RetrievalResult[]
  retrieval_health: string
  retrieval_mode: string
  reason?: string
  warnings: string[]
  per_kb?: Array<Record<string, unknown>>
  trace?: Record<string, unknown>
  config_versions?: Record<string, unknown>
}

export type AgentBinding = {
  id: string
  scene_id: string
  employee_id: string
  employee_name?: string
  access_mode: string
  status: string
  retrieval_profile: Record<string, unknown>
  created_by: string
  created_at: string
  revoked_at?: string | null
  revoked_by?: string | null
}

export type ConfigHistoryItem = {
  version: number
  config: Record<string, unknown>
  created_by: string
  created_at: string
  change_reason: string
}

export type MetadataSchemaResponse = {
  scene_id: string
  schema: { fields: Array<Record<string, unknown>> }
  version: number
  history: ConfigHistoryItem[]
}

export type RetrievalConfigResponse = {
  scope_type: string
  scope_id: string
  scene_id: string
  knowledge_base_id: string
  overrides: Record<string, unknown>
  effective: Record<string, unknown>
  version: number
  layers: Record<string, unknown>
  history: ConfigHistoryItem[]
}

function reasonHeaders(reason?: string, extra?: Record<string, string>): Record<string, string> {
  const headers: Record<string, string> = { ...(extra ?? {}) }
  if (reason) headers['X-Ops-Reason'] = encodeURIComponent(reason)
  return headers
}

function enc(value: string): string {
  return encodeURIComponent(value)
}

async function data<T>(promise: Promise<Envelope<T>>): Promise<T> {
  const response = await promise
  return response.data
}

export const knowledgeApi = {
  // ------------------------------------------------------------ scenes
  async listScenes(params: { status?: string; q?: string; limit?: number; cursor?: string; sort?: string } = {}) {
    const query = new URLSearchParams()
    if (params.status) query.set('status', params.status)
    if (params.q) query.set('q', params.q)
    if (params.limit) query.set('limit', String(params.limit))
    if (params.cursor) query.set('cursor', params.cursor)
    if (params.sort) query.set('sort', params.sort)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<KnowledgeScene[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  getScene: (sceneId: string, signal?: AbortSignal) =>
    data<KnowledgeScene>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}`, { signal })),
  createScene: (payload: Record<string, unknown>) =>
    data<KnowledgeScene>(request('/api/ops/knowledge/scenes', { method: 'POST', json: payload })),
  updateScene: (sceneId: string, payload: Record<string, unknown>, reason?: string) =>
    data<KnowledgeScene>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}`, {
      method: 'PATCH', json: payload, headers: reasonHeaders(reason),
    })),
  activateScene: (sceneId: string, reason: string) =>
    data<KnowledgeScene>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/activate`, {
      method: 'POST', headers: reasonHeaders(reason),
    })),
  disableScene: (sceneId: string, reason: string) =>
    data<KnowledgeScene>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/disable`, {
      method: 'POST', headers: reasonHeaders(reason),
    })),
  archiveScene: (sceneId: string, reason?: string) =>
    data<KnowledgeScene>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/archive`, {
      method: 'POST', headers: reasonHeaders(reason),
    })),

  // ------------------------------------------------------------ config
  getMetadataSchema: (sceneId: string) =>
    data<MetadataSchemaResponse>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/metadata-schema`)),
  putMetadataSchema: (sceneId: string, schema: Record<string, unknown>, changeReason?: string) =>
    data<MetadataSchemaResponse>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/metadata-schema`, {
      method: 'PUT', json: { schema, change_reason: changeReason ?? '' },
    })),
  rollbackMetadataSchema: (sceneId: string, versionNo: number, changeReason?: string) =>
    data<MetadataSchemaResponse>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/metadata-schema/rollback`, {
      method: 'POST', json: { version_no: versionNo, change_reason: changeReason ?? '' },
    })),
  getRetrievalConfig: (sceneId: string, baseId?: string) => {
    const path = baseId
      ? `/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/retrieval-config`
      : `/api/ops/knowledge/scenes/${enc(sceneId)}/retrieval-config`
    return data<RetrievalConfigResponse>(request(path))
  },
  putRetrievalConfig: (sceneId: string, baseId: string | undefined, config: Record<string, unknown>) => {
    const path = baseId
      ? `/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/retrieval-config`
      : `/api/ops/knowledge/scenes/${enc(sceneId)}/retrieval-config`
    return data<RetrievalConfigResponse>(request(path, { method: 'PUT', json: { config } }))
  },
  rollbackRetrievalConfig: (sceneId: string, baseId: string | undefined, versionNo: number) => {
    const path = baseId
      ? `/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/retrieval-config/rollback`
      : `/api/ops/knowledge/scenes/${enc(sceneId)}/retrieval-config/rollback`
    return data<RetrievalConfigResponse>(request(path, {
      method: 'POST', json: { version_no: versionNo },
    }))
  },

  // ------------------------------------------------------------ bases
  async listBases(sceneId: string, params: { status?: string; q?: string; limit?: number; cursor?: string } = {}) {
    const query = new URLSearchParams()
    if (params.status) query.set('status', params.status)
    if (params.q) query.set('q', params.q)
    if (params.limit) query.set('limit', String(params.limit))
    if (params.cursor) query.set('cursor', params.cursor)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<KnowledgeBase[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/bases${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  getBase: (sceneId: string, baseId: string) =>
    data<KnowledgeBase>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}`)),
  createBase: (sceneId: string, payload: Record<string, unknown>) =>
    data<KnowledgeBase>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/bases`, {
      method: 'POST', json: payload,
    })),
  updateBase: (sceneId: string, baseId: string, payload: Record<string, unknown>) =>
    data<KnowledgeBase>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}`, {
      method: 'PATCH', json: payload,
    })),
  activateBase: (sceneId: string, baseId: string, reason: string) =>
    data<KnowledgeBase>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/activate`, {
      method: 'POST', headers: reasonHeaders(reason),
    })),
  disableBase: (sceneId: string, baseId: string, reason: string) =>
    data<KnowledgeBase>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/disable`, {
      method: 'POST', headers: reasonHeaders(reason),
    })),
  archiveBase: (sceneId: string, baseId: string, reason?: string) =>
    data<KnowledgeBase>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/archive`, {
      method: 'POST', headers: reasonHeaders(reason),
    })),
  rebuildBase: (sceneId: string, baseId: string) =>
    data<{ outbox_id: string; job_id: string; status: string }>(
      request(`/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/rebuild`, { method: 'POST' }),
    ),

  // ------------------------------------------------------------ documents
  uploadDocument: (
    sceneId: string, baseId: string, file: File,
    options: { source?: string; content_type?: string; metadata?: Record<string, unknown>; duplicate_mode?: string } = {},
  ) => {
    const form = new FormData()
    form.append('file', file)
    form.append('source', options.source || 'upload')
    form.append('content_type', options.content_type || '')
    form.append('metadata', JSON.stringify(options.metadata ?? {}))
    form.append('duplicate_mode', options.duplicate_mode || 'new_version')
    const idem = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`
    return data<{ document_id: string; version_id: string; ingest_run_id: string; status: string }>(
      request(`/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/documents`, {
        method: 'POST', body: form, headers: { 'Idempotency-Key': idem },
      }),
    )
  },
  async listDocuments(
    sceneId: string, baseId: string,
    params: { q?: string; status?: string; source?: string; content_type?: string; limit?: number; cursor?: string } = {},
  ) {
    const query = new URLSearchParams()
    if (params.q) query.set('q', params.q)
    if (params.status) query.set('status', params.status)
    if (params.source) query.set('source', params.source)
    if (params.content_type) query.set('content_type', params.content_type)
    if (params.limit) query.set('limit', String(params.limit))
    if (params.cursor) query.set('cursor', params.cursor)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<KnowledgeDocument[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/documents${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  getDocument: (sceneId: string, baseId: string, documentId: string) =>
    data<KnowledgeDocument>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/documents/${enc(documentId)}`,
    )),
  listVersions: (sceneId: string, baseId: string, documentId: string) =>
    data<{ document_id: string; versions: KnowledgeVersion[]; total: number }>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/documents/${enc(documentId)}/versions`,
    )),
  documentDownloadUrl: (sceneId: string, baseId: string, documentId: string, versionId: string) =>
    `/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/documents/${enc(documentId)}/versions/${enc(versionId)}/download`,
  async listChunks(sceneId: string, baseId: string, documentId: string, versionId: string, params: { limit?: number; cursor?: string } = {}) {
    const query = new URLSearchParams()
    if (params.limit) query.set('limit', String(params.limit))
    if (params.cursor) query.set('cursor', params.cursor)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<KnowledgeChunk[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/documents/${enc(documentId)}/versions/${enc(versionId)}/chunks${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  retryDocument: (sceneId: string, baseId: string, documentId: string) => {
    const idem = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`
    return data<{ document_id: string; version_id: string; ingest_run_id: string; status: string }>(
      request(`/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/documents/${enc(documentId)}/retry`, {
        method: 'POST', headers: { 'Idempotency-Key': idem },
      }),
    )
  },
  deleteDocument: (sceneId: string, baseId: string, documentId: string, reason: string) =>
    data<Record<string, unknown>>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/documents/${enc(documentId)}`, {
        method: 'DELETE', headers: reasonHeaders(reason),
      },
    )),

  // ------------------------------------------------------------ retrieval / health / jobs
  retrievalTest: (sceneId: string, payload: {
    query: string; knowledge_base_ids?: string[]; top_k?: number; filters?: Record<string, unknown>;
  }) =>
    data<RetrievalTestResult>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/retrieval-test`, {
      method: 'POST', json: payload,
    })),
  getSceneHealth: (sceneId: string) =>
    data<RetrievalHealth>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/health`)),
  async listJobs(sceneId: string, params: { status?: string; base_id?: string; limit?: number; cursor?: string } = {}) {
    const query = new URLSearchParams()
    if (params.status) query.set('status', params.status)
    if (params.base_id) query.set('base_id', params.base_id)
    if (params.limit) query.set('limit', String(params.limit))
    if (params.cursor) query.set('cursor', params.cursor)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<KnowledgeIngestRun[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/jobs${suffix}`,
    )
    return { items: response.data, page: response.page }
  },

  // ------------------------------------------------------------ agent bindings
  listAgentBindings: (sceneId: string) =>
    data<{ scene_id: string; items: AgentBinding[]; total: number }>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/agent-bindings`,
    )),
  createAgentBinding: (sceneId: string, payload: { employee_id: string; access_mode?: string; retrieval_profile?: Record<string, unknown> }, reason: string) =>
    data<AgentBinding>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/agent-bindings`, {
      method: 'POST', json: { ...payload, access_mode: payload.access_mode || 'read' }, headers: reasonHeaders(reason),
    })),
  revokeAgentBinding: (sceneId: string, bindingId: string, reason: string) =>
    data<AgentBinding>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/agent-bindings/${enc(bindingId)}`, {
      method: 'DELETE', headers: reasonHeaders(reason),
    })),
  getAgentKnowledgeScenes: (employeeId: string) =>
    data<{ employee_id: string; knowledge_access_mode: string; items: Array<Record<string, unknown>>; total: number }>(
      request(`/api/ops/knowledge/agents/${enc(employeeId)}/knowledge-scenes`),
    ),
  setAgentAccessMode: (employeeId: string, mode: string) =>
    data<{ employee_id: string; before: string; knowledge_access_mode: string }>(
      request(`/api/ops/agents/${enc(employeeId)}/knowledge-access-mode`, {
        method: 'PUT', json: { knowledge_access_mode: mode },
      }),
    ),
}

export default knowledgeApi
