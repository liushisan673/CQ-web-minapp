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
  scene_type?: 'education' | 'general' | string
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
  index_embedding_profile?: string
  previous_embedding_profile?: string
  has_previous_index?: boolean
  created_at: string
  updated_at: string
}

export type EmbeddingConfigResponse = {
  embedding: {
    provider: string
    model: string
    model_dir: string
    max_tokens: number
    dimension: number
    pooling: string
    query_prefix: string
    model_version: string
    providers: Array<{ id: string; name: string }>
    model_presets: Array<Record<string, unknown>>
  }
  current_profile: Record<string, unknown>
  parsing?: {
    max_pdf_pages: number
    max_chunks_per_doc: number
    parse_concurrency: number
    ocr_concurrency: number
    ocr_images_enabled: boolean
    ocr_page_min_chars: number
    ocr_dpi: number
    ocr_max_image_side: number
    ocr_suspected_filter: boolean
    ocr_image_min_width: number
    ocr_image_min_height: number
    ocr_image_min_edge_ratio: number
    memory_high_watermark_percent: number
    max_queue: number
    docx_heading_heuristic: boolean
  }
  parser: {
    pdf_engine: string
    pdf_native_min_chars: number
    ocr: Record<string, unknown>
    mineru: Record<string, unknown>
    ocr_images_enabled: boolean
    parsing?: Record<string, unknown>
  }
  updated_at?: string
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
  parser_result?: Record<string, unknown>
  error_code?: string | null
  error_message?: string | null
  created_at: string
  updated_at: string
  started_at?: string | null
  finished_at?: string | null
  total_pages: number
  processed_pages: number
  structured_ref?: string
  embedding_profile?: string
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
  chapter_path?: string
  locator: string | null
  kind?: string
  chunk_no?: number
  page_start?: number | null
  page_end?: number | null
  content_role?: string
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

export type KnowledgeDirectory = {
  id: string
  scene_id: string
  knowledge_base_id?: string
  parent_id: string
  name: string
  node_type: string
  order_index: number
  is_system: boolean
  metadata: Record<string, unknown>
  path?: string
  asset_count?: number
  children?: KnowledgeDirectory[]
}

export type KnowledgeAsset = {
  id: string
  asset_id: string
  scene_id: string
  knowledge_base_id: string
  asset_type: string
  source_type: string
  source_ref_type: string
  source_ref_id: string
  title: string
  description: string
  status: string
  review_status: string
  version: number
  metadata: Record<string, unknown>
  created_by: string
  updated_by: string
  created_at: string
  updated_at: string
  directories?: Array<{ id: string; name: string; path?: string }>
  document?: {
    id: string
    knowledge_base_id?: string
    document_key?: string
    file_name?: string
    status?: string
    current_version_id?: string
    metadata?: Record<string, unknown>
    created_at?: string
    updated_at?: string
  }
  version_info?: Record<string, unknown>
  chunk_count?: number
}

export type KnowledgeAssetDetail = KnowledgeAsset & {
  sources: Array<Record<string, unknown>>
  reviews: Array<{
    id: string
    action: string
    review_type: string
    status: string
    reviewer: string
    reason: string
    before: Record<string, unknown>
    after: Record<string, unknown>
    created_at: string
  }>
  relations: Array<{
    id: string
    from_asset_id: string
    to_asset_id: string
    relation_type: string
    direction?: string
    related_asset?: { id: string; title: string; asset_type: string; status: string } | null
    created_at: string
  }>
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
  rollbackBaseIndex: (sceneId: string, baseId: string) =>
    data<Record<string, unknown>>(
      request(`/api/ops/knowledge/scenes/${enc(sceneId)}/bases/${enc(baseId)}/index/rollback`, { method: 'POST' }),
    ),
  getEmbeddingConfig: () =>
    data<EmbeddingConfigResponse>(request('/api/ops/knowledge/embedding-config')),
  putEmbeddingConfig: (payload: Record<string, unknown>) =>
    data<EmbeddingConfigResponse>(request('/api/ops/knowledge/embedding-config', {
      method: 'PUT', json: payload,
    })),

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

  // ------------------------------------------------------------ WP12 assets & directories
  getDirectories: (sceneId: string, knowledgeBaseId = '') =>
    data<{ items: KnowledgeDirectory[]; total: number; unassigned_assets: number; scene_type?: string; knowledge_base_id?: string }>(
      request(`/api/ops/knowledge/scenes/${enc(sceneId)}/directories${knowledgeBaseId ? `?knowledge_base_id=${enc(knowledgeBaseId)}` : ''}`),
    ),
  createDirectory: (sceneId: string, payload: { name: string; knowledge_base_id?: string; parent_id?: string; node_type?: string; order_index?: number }) =>
    data<KnowledgeDirectory>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/directories`, {
      method: 'POST', json: payload,
    })),
  updateDirectory: (sceneId: string, directoryId: string, payload: { name?: string; parent_id?: string; node_type?: string; order_index?: number }, knowledgeBaseId = '') =>
    data<KnowledgeDirectory>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/directories/${enc(directoryId)}${knowledgeBaseId ? `?knowledge_base_id=${enc(knowledgeBaseId)}` : ''}`,
      { method: 'PATCH', json: payload },
    )),
  deleteDirectory: (sceneId: string, directoryId: string, reason: string, knowledgeBaseId = '') =>
    data<{ deleted: boolean; id: string }>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/directories/${enc(directoryId)}${knowledgeBaseId ? `?knowledge_base_id=${enc(knowledgeBaseId)}` : ''}`,
      { method: 'DELETE', headers: reasonHeaders(reason) },
    )),
  linkDirectoryAsset: (sceneId: string, directoryId: string, assetId: string, knowledgeBaseId = '') =>
    data<Record<string, unknown>>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/directories/${enc(directoryId)}/assets${knowledgeBaseId ? `?knowledge_base_id=${enc(knowledgeBaseId)}` : ''}`,
      { method: 'POST', json: { asset_id: assetId } },
    )),
  unlinkDirectoryAsset: (sceneId: string, directoryId: string, assetId: string, knowledgeBaseId = '') =>
    data<Record<string, unknown>>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/directories/${enc(directoryId)}/assets/${enc(assetId)}${knowledgeBaseId ? `?knowledge_base_id=${enc(knowledgeBaseId)}` : ''}`,
      { method: 'DELETE' },
    )),
  async listAssets(
    sceneId: string,
    params: { knowledge_base_id?: string; asset_type?: string; status?: string; review_status?: string; directory_id?: string; q?: string; limit?: number; offset?: number } = {},
  ) {
    const query = new URLSearchParams()
    if (params.knowledge_base_id) query.set('knowledge_base_id', params.knowledge_base_id)
    if (params.asset_type) query.set('asset_type', params.asset_type)
    if (params.status) query.set('status', params.status)
    if (params.review_status) query.set('review_status', params.review_status)
    if (params.directory_id) query.set('directory_id', params.directory_id)
    if (params.q) query.set('q', params.q)
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<KnowledgeAsset[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/assets${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  createAsset: (sceneId: string, payload: Record<string, unknown>) =>
    data<KnowledgeAsset>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/assets`, {
      method: 'POST', json: payload,
    })),
  getAsset: (sceneId: string, assetId: string, knowledgeBaseId = '') =>
    data<KnowledgeAssetDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/assets/${enc(assetId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
    )),
  updateAsset: (sceneId: string, assetId: string, payload: Record<string, unknown>, knowledgeBaseId = '') =>
    data<KnowledgeAsset>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/assets/${enc(assetId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'PATCH', json: payload },
    )),
  reviewAsset: (sceneId: string, assetId: string, payload: { action: string; reason?: string; review_type?: string; comment?: string }, reason?: string, knowledgeBaseId = '') =>
    data<Record<string, unknown>>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/assets/${enc(assetId)}/reviews${knowledgeBaseId ? `?knowledge_base_id=${enc(knowledgeBaseId)}` : ''}`,
      { method: 'POST', json: payload, headers: reasonHeaders(reason || payload.reason || '') },
    )),
  addAssetRelation: (sceneId: string, assetId: string, payload: { to_asset_id: string; relation_type?: string }, knowledgeBaseId = '') =>
    data<Record<string, unknown>>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/assets/${enc(assetId)}/relations${knowledgeBaseId ? `?knowledge_base_id=${enc(knowledgeBaseId)}` : ''}`,
      { method: 'POST', json: payload },
    )),
  deleteAssetRelation: (sceneId: string, assetId: string, relationId: string, knowledgeBaseId = '') =>
    data<Record<string, unknown>>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/assets/${enc(assetId)}/relations/${enc(relationId)}${knowledgeBaseId ? `?knowledge_base_id=${enc(knowledgeBaseId)}` : ''}`,
      { method: 'DELETE' },
    )),

  // ------------------------------------------------------------ WP13 标准知识
  async listSceneDocuments(
    sceneId: string,
    params: { q?: string; status?: string; knowledge_base_id?: string; limit?: number; offset?: number } = {},
  ) {
    const query = new URLSearchParams()
    if (params.q) query.set('q', params.q)
    if (params.status) query.set('status', params.status)
    if (params.knowledge_base_id) query.set('knowledge_base_id', params.knowledge_base_id)
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<KnowledgeSceneDocumentSummary[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/documents${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  async listStandards(
    sceneId: string,
    params: {
      standard_type?: string; status?: string; review_status?: string
      document_id?: string; q?: string; effective?: string; limit?: number; offset?: number
    } = {},
  ) {
    const query = new URLSearchParams()
    if (params.standard_type) query.set('standard_type', params.standard_type)
    if (params.status) query.set('status', params.status)
    if (params.review_status) query.set('review_status', params.review_status)
    if (params.document_id) query.set('document_id', params.document_id)
    if (params.q) query.set('q', params.q)
    if (params.effective) query.set('effective', params.effective)
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<KnowledgeStandard[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/standards${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  createStandard: (sceneId: string, payload: Record<string, unknown>) =>
    data<KnowledgeStandardDetail>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/standards`, {
      method: 'POST', json: payload,
    })),
  getStandard: (sceneId: string, standardId: string) =>
    data<KnowledgeStandardDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/standards/${enc(standardId)}`,
    )),
  updateStandard: (sceneId: string, standardId: string, payload: Record<string, unknown>) =>
    data<KnowledgeStandardDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/standards/${enc(standardId)}`,
      { method: 'PATCH', json: payload },
    )),
  standardAction: (
    sceneId: string, standardId: string,
    payload: { action: string; document_id?: string; scope?: Record<string, unknown>; effective_from?: string; effective_to?: string; title?: string; summary?: string },
    reason: string,
  ) =>
    data<KnowledgeStandardDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/standards/${enc(standardId)}/actions`,
      { method: 'POST', json: { ...payload, reason }, headers: reasonHeaders(reason) },
    )),

  // ------------------------------------------------------------ WP13 教材目录与章节
  getTextbookTree: (sceneId: string) =>
    data<TextbookTreeResponse>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/textbooks/tree`)),
  classifySceneDocuments: (sceneId: string, payload: { force?: boolean } = {}) =>
    data<Record<string, unknown>>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/documents/classify`, {
      method: 'POST', json: payload,
    })),
  classifyDocument: (
    sceneId: string, documentId: string,
    payload: { mode?: 'auto' | 'manual'; directory_id?: string; force?: boolean },
  ) =>
    data<Record<string, unknown>>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/documents/${enc(documentId)}/classify`,
      { method: 'POST', json: payload },
    )),
  listDocumentChapters: (sceneId: string, documentId: string, versionId?: string) => {
    const query = versionId ? `?version_id=${enc(versionId)}` : ''
    return data<ChapterTreeResponse>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/documents/${enc(documentId)}/chapters${query}`,
    ))
  },
  rebuildChapters: (sceneId: string, documentId: string, versionId?: string) =>
    data<Record<string, unknown>>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/documents/${enc(documentId)}/chapters/rebuild`,
      { method: 'POST', json: versionId ? { version_id: versionId } : {} },
    )),

  // ------------------------------------------------------------ WP13 质量治理
  getQualitySummary: (sceneId: string) =>
    data<QualitySummary>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/quality/summary`)),
  getQualityConfig: () =>
    data<QualityConfig>(request('/api/ops/knowledge/quality/config')),
  putQualityConfig: (payload: Record<string, unknown>, reason: string) =>
    data<QualityConfig>(request('/api/ops/knowledge/quality/config', {
      method: 'PUT', json: payload, headers: reasonHeaders(reason),
    })),
  async listQualityRuns(sceneId: string, params: { status?: string; limit?: number; offset?: number } = {}) {
    const query = new URLSearchParams()
    if (params.status) query.set('status', params.status)
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<QualityRun[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/quality/checks${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  createQualityCheck: (sceneId: string) =>
    data<QualityRun>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/quality/checks`, {
      method: 'POST',
    })),
  getQualityCheck: (sceneId: string, runId: string) =>
    data<QualityRun>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/quality/checks/${enc(runId)}`,
    )),
  async listQualityIssues(
    sceneId: string,
    params: {
      status?: string; issue_type?: string; severity?: string
      document_id?: string; q?: string; limit?: number; offset?: number
    } = {},
  ) {
    const query = new URLSearchParams()
    if (params.status) query.set('status', params.status)
    if (params.issue_type) query.set('issue_type', params.issue_type)
    if (params.severity) query.set('severity', params.severity)
    if (params.document_id) query.set('document_id', params.document_id)
    if (params.q) query.set('q', params.q)
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<QualityIssue[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/quality/issues${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  getQualityIssue: (sceneId: string, issueId: string) =>
    data<QualityIssueDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/quality/issues/${enc(issueId)}`,
    )),
  disposeQualityIssue: (
    sceneId: string, issueId: string,
    payload: { action: string; note?: string }, reason: string,
  ) =>
    data<QualityIssueDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/quality/issues/${enc(issueId)}/dispose`,
      { method: 'POST', json: { ...payload, reason }, headers: reasonHeaders(reason) },
    )),

  // ------------------------------------------------------------ WP14 图片素材库
  async listImages(
    sceneId: string,
    params: {
      q?: string; image_type?: string; stage?: string; grade?: string
      subject?: string; textbook_version?: string; source_type?: string
      status?: string; review_status?: string; document_id?: string
      knowledge_base_id?: string; limit?: number; offset?: number
    } = {},
  ) {
    const query = new URLSearchParams()
    for (const key of [
      'q', 'image_type', 'stage', 'grade', 'subject', 'textbook_version',
      'source_type', 'status', 'review_status', 'document_id', 'knowledge_base_id',
    ] as const) {
      if (params[key]) query.set(key, params[key] as string)
    }
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<KnowledgeImageAsset[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/images${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  getImageFacets: (sceneId: string, knowledgeBaseId = '') =>
    data<ImageFacets>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/images/facets${knowledgeBaseId ? `?knowledge_base_id=${enc(knowledgeBaseId)}` : ''}`,
    )),
  uploadImage: (
    sceneId: string,
    payload: {
      file: File; title?: string; description?: string; image_type?: string
      stage?: string; grade?: string; subject?: string; textbook_version?: string
      chapter_path?: string; knowledge_points?: string; tags?: string
      license_type?: string; source_note?: string; knowledge_base_id?: string
      metadata?: Record<string, unknown>
    },
  ) => {
    const form = new FormData()
    form.append('file', payload.file)
    for (const key of [
      'title', 'description', 'image_type', 'stage', 'grade', 'subject',
      'textbook_version', 'chapter_path', 'knowledge_points', 'tags',
      'license_type', 'source_note', 'knowledge_base_id',
    ] as const) {
      if (payload[key]) form.append(key, payload[key] as string)
    }
    if (payload.metadata) form.append('metadata', JSON.stringify(payload.metadata))
    return data<KnowledgeImageDetail & { deduplicated?: boolean; source_added?: boolean }>(
      request(`/api/ops/knowledge/scenes/${enc(sceneId)}/images`, {
        method: 'POST', body: form,
      }),
    )
  },
  getImage: (sceneId: string, imageId: string, knowledgeBaseId = '') =>
    data<KnowledgeImageDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/images/${enc(imageId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
    )),
  updateImage: (sceneId: string, imageId: string, payload: Record<string, unknown>, knowledgeBaseId = '') =>
    data<KnowledgeImageDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/images/${enc(imageId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'PATCH', json: payload },
    )),
  imageAction: (
    sceneId: string, imageId: string,
    payload: { action: string; reason?: string }, reason: string, knowledgeBaseId = '',
  ) =>
    data<KnowledgeImageDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/images/${enc(imageId)}/actions?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'POST', json: { ...payload, reason }, headers: reasonHeaders(reason) },
    )),
  batchReviewImages: (
    sceneId: string,
    payload: { image_ids: string[]; action: string; knowledge_base_id?: string },
    reason: string,
  ) =>
    data<{ action: string; total: number; succeeded: number; failed: number; results: Array<Record<string, unknown>> }>(
      request(`/api/ops/knowledge/scenes/${enc(sceneId)}/images/review`, {
        method: 'POST', json: { ...payload, reason }, headers: reasonHeaders(reason),
      }),
    ),
  processImage: (sceneId: string, imageId: string, knowledgeBaseId = '') =>
    data<{ image_id: string; job_id: string; status: string }>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/images/${enc(imageId)}/process?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'POST' },
    )),
  extractDocumentImages: (sceneId: string, documentId: string) =>
    data<{ document_id: string; job_id: string; status: string }>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/documents/${enc(documentId)}/images/extract`,
      { method: 'POST' },
    )),
  getImageConfig: () =>
    data<ImageProcessingConfig>(request('/api/ops/knowledge/images/config')),
  putImageConfig: (payload: Record<string, unknown>, reason: string) =>
    data<ImageProcessingConfig>(request('/api/ops/knowledge/images/config', {
      method: 'PUT', json: payload, headers: reasonHeaders(reason),
    })),
  imageContentUrl: (sceneId: string, imageId: string, knowledgeBaseId = '') =>
    `/api/ops/knowledge/scenes/${enc(sceneId)}/images/${enc(imageId)}/content?knowledge_base_id=${enc(knowledgeBaseId)}`,

  // ------------------------------------------------------------ WP15 试题与试卷库
  getExamConfig: () =>
    data<ExamConfig>(request('/api/ops/knowledge/exams/config')),
  putExamConfig: (payload: Record<string, unknown>, reason: string) =>
    data<ExamConfig>(request('/api/ops/knowledge/exams/config', {
      method: 'PUT', json: payload, headers: reasonHeaders(reason),
    })),
  async listPapers(
    sceneId: string,
    params: {
      q?: string; year?: string; region?: string; exam_type?: string
      subject?: string; stage?: string; grade?: string; status?: string
      review_status?: string; knowledge_base_id?: string; limit?: number; offset?: number
    } = {},
  ) {
    const query = new URLSearchParams()
    for (const key of [
      'q', 'year', 'region', 'exam_type', 'subject', 'stage', 'grade', 'status', 'review_status', 'knowledge_base_id',
    ] as const) {
      if (params[key]) query.set(key, params[key] as string)
    }
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<KnowledgeExamPaper[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/papers${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  getPaperFacets: (sceneId: string, knowledgeBaseId = '') =>
    data<ExamFacets>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/papers/facets?knowledge_base_id=${enc(knowledgeBaseId)}`)),
  createPaper: (sceneId: string, payload: Record<string, unknown>) =>
    data<KnowledgeExamPaperDetail>(request(`/api/ops/knowledge/scenes/${enc(sceneId)}/papers`, {
      method: 'POST', json: payload,
    })),
  getPaper: (sceneId: string, paperId: string, knowledgeBaseId = '') =>
    data<KnowledgeExamPaperDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/papers/${enc(paperId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
    )),
  updatePaper: (sceneId: string, paperId: string, payload: Record<string, unknown>, knowledgeBaseId = '') =>
    data<KnowledgeExamPaperDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/papers/${enc(paperId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'PATCH', json: payload },
    )),
  uploadPaperFile: (sceneId: string, paperId: string, file: File, knowledgeBaseId = '') => {
    const form = new FormData()
    form.append('file', file)
    form.append('knowledge_base_id', knowledgeBaseId)
    return data<KnowledgeExamPaperDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/papers/${enc(paperId)}/file`,
      { method: 'POST', body: form },
    ))
  },
  paperAction: (
    sceneId: string, paperId: string,
    payload: { action: string; reason?: string }, reason: string, knowledgeBaseId = '',
  ) =>
    data<KnowledgeExamPaperDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/papers/${enc(paperId)}/actions?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'POST', json: { ...payload, reason }, headers: reasonHeaders(reason) },
    )),
  autoExtractPaper: (sceneId: string, paperId: string, knowledgeBaseId = '') =>
    data<ExamAutoExtractStatus>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/papers/${enc(paperId)}/auto-extract?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'POST' },
    )),
  paperFileUrl: (sceneId: string, paperId: string, knowledgeBaseId = '') =>
    `/api/ops/knowledge/scenes/${enc(sceneId)}/papers/${enc(paperId)}/file?knowledge_base_id=${enc(knowledgeBaseId)}`,
  async listQuestions(
    sceneId: string,
    params: {
      q?: string; paper_id?: string; standalone?: boolean
      question_type?: string; difficulty?: string; status?: string
      review_status?: string; knowledge_point?: string; knowledge_base_id?: string
      limit?: number; offset?: number
    } = {},
  ) {
    const query = new URLSearchParams()
    for (const key of [
      'q', 'paper_id', 'question_type', 'difficulty', 'status', 'review_status', 'knowledge_point', 'knowledge_base_id',
    ] as const) {
      if (params[key]) query.set(key, params[key] as string)
    }
    if (params.standalone) query.set('standalone', '1')
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<KnowledgeExamQuestion[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/questions${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  createQuestion: (sceneId: string, payload: Record<string, unknown>) =>
    data<KnowledgeExamQuestionDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/questions`,
      { method: 'POST', json: payload },
    )),
  importQuestions: (sceneId: string, payload: Record<string, unknown>, reason: string) =>
    data<ExamImportResult>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/questions/import`,
      { method: 'POST', json: payload, headers: reasonHeaders(reason) },
    )),
  getQuestion: (sceneId: string, questionId: string, knowledgeBaseId = '') =>
    data<KnowledgeExamQuestionDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/questions/${enc(questionId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
    )),
  updateQuestion: (sceneId: string, questionId: string, payload: Record<string, unknown>, knowledgeBaseId = '') =>
    data<KnowledgeExamQuestionDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/questions/${enc(questionId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'PATCH', json: payload },
    )),
  questionAction: (
    sceneId: string, questionId: string,
    payload: { action: string; reason?: string }, reason: string, knowledgeBaseId = '',
  ) =>
    data<KnowledgeExamQuestionDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/questions/${enc(questionId)}/actions?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'POST', json: { ...payload, reason }, headers: reasonHeaders(reason) },
    )),

  // ------------------------------------------------------------ WP16 知识图谱
  getGraphConfig: () =>
    data<GraphConfig>(request('/api/ops/knowledge/graph/config')),
  putGraphConfig: (payload: Record<string, unknown>, reason: string) =>
    data<GraphConfig>(request('/api/ops/knowledge/graph/config', {
      method: 'PUT', json: payload, headers: reasonHeaders(reason),
    })),
  async listGraphEntities(
    sceneId: string,
    params: {
      q?: string; entity_type?: string; status?: string; review_status?: string
      source_kind?: string; manual_locked?: string; merged_into?: string
      only_published?: boolean; knowledge_base_id?: string; limit?: number; offset?: number
    } = {},
  ) {
    const query = new URLSearchParams()
    for (const key of [
      'q', 'entity_type', 'status', 'review_status', 'source_kind', 'manual_locked', 'merged_into', 'knowledge_base_id',
    ] as const) {
      if (params[key]) query.set(key, params[key] as string)
    }
    if (params.only_published) query.set('only_published', '1')
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<GraphEntity[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/entities${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  getGraphEntity: (sceneId: string, entityId: string, knowledgeBaseId = '') =>
    data<GraphEntityDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/entities/${enc(entityId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
    )),
  createGraphEntity: (sceneId: string, payload: Record<string, unknown>) =>
    data<GraphEntityDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/entities`,
      { method: 'POST', json: payload },
    )),
  updateGraphEntity: (sceneId: string, entityId: string, payload: Record<string, unknown>, knowledgeBaseId = '') =>
    data<GraphEntityDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/entities/${enc(entityId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'PATCH', json: payload },
    )),
  graphEntityAction: (
    sceneId: string, entityId: string,
    payload: { action: string; reason?: string }, reason: string, knowledgeBaseId = '',
  ) =>
    data<GraphEntityDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/entities/${enc(entityId)}/actions?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'POST', json: { ...payload, reason }, headers: reasonHeaders(reason) },
    )),
  async listGraphRelations(
    sceneId: string,
    params: {
      q?: string; relation_type?: string; status?: string; review_status?: string
      source_kind?: string; manual_locked?: string; entity_id?: string
      only_published?: boolean; knowledge_base_id?: string; limit?: number; offset?: number
    } = {},
  ) {
    const query = new URLSearchParams()
    for (const key of [
      'q', 'relation_type', 'status', 'review_status', 'source_kind',
      'manual_locked', 'entity_id', 'knowledge_base_id',
    ] as const) {
      if (params[key]) query.set(key, params[key] as string)
    }
    if (params.only_published) query.set('only_published', '1')
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<GraphRelation[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/relations${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  getGraphRelation: (sceneId: string, relationId: string, knowledgeBaseId = '') =>
    data<GraphRelationDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/relations/${enc(relationId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
    )),
  createGraphRelation: (sceneId: string, payload: Record<string, unknown>) =>
    data<GraphRelationDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/relations`,
      { method: 'POST', json: payload },
    )),
  updateGraphRelation: (sceneId: string, relationId: string, payload: Record<string, unknown>, knowledgeBaseId = '') =>
    data<GraphRelationDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/relations/${enc(relationId)}?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'PATCH', json: payload },
    )),
  graphRelationAction: (
    sceneId: string, relationId: string,
    payload: { action: string; reason?: string }, reason: string, knowledgeBaseId = '',
  ) =>
    data<GraphRelationDetail>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/relations/${enc(relationId)}/actions?knowledge_base_id=${enc(knowledgeBaseId)}`,
      { method: 'POST', json: { ...payload, reason }, headers: reasonHeaders(reason) },
    )),
  addGraphEvidence: (sceneId: string, payload: Record<string, unknown>) =>
    data<GraphEvidence>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/evidence`,
      { method: 'POST', json: payload },
    )),
  mergeGraphEntities: (
    sceneId: string,
    payload: { target_entity_id: string; source_entity_ids: string[]; reason?: string; knowledge_base_id?: string },
    reason: string,
  ) =>
    data<GraphMergeResult>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/merge`,
      { method: 'POST', json: { ...payload, reason }, headers: reasonHeaders(reason) },
    )),
  splitGraphEntity: (
    sceneId: string,
    payload: Record<string, unknown>,
    reason: string,
  ) =>
    data<GraphSplitResult>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/split`,
      { method: 'POST', json: { ...payload, reason }, headers: reasonHeaders(reason) },
    )),
  queryGraph: (
    sceneId: string,
    params: {
      q?: string; entity_type?: string; relation_type?: string; status?: string
      source_kind?: string; only_published?: boolean; knowledge_base_id?: string; limit?: number
    } = {},
  ) => {
    const query = new URLSearchParams()
    for (const key of ['q', 'entity_type', 'relation_type', 'status', 'source_kind', 'knowledge_base_id'] as const) {
      if (params[key]) query.set(key, params[key] as string)
    }
    if (params.only_published) query.set('only_published', '1')
    if (params.limit) query.set('limit', String(params.limit))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return data<GraphQueryResult>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/query${suffix}`,
    ))
  },
  getGraphNeighborhood: (
    sceneId: string, entityId: string,
    params: { depth?: number; only_published?: boolean; relation_types?: string; limit?: number; knowledge_base_id?: string } = {},
  ) => {
    const query = new URLSearchParams()
    if (params.depth) query.set('depth', String(params.depth))
    if (params.only_published) query.set('only_published', '1')
    if (params.relation_types) query.set('relation_types', params.relation_types)
    if (params.knowledge_base_id) query.set('knowledge_base_id', params.knowledge_base_id)
    if (params.limit) query.set('limit', String(params.limit))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return data<GraphNeighborhood>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/neighborhood/${enc(entityId)}${suffix}`,
    ))
  },
  triggerGraphExtract: (sceneId: string, payload: Record<string, unknown>) =>
    data<GraphExtractTrigger>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/extract`,
      { method: 'POST', json: payload },
    )),
  listGraphExtracts: (sceneId: string, limit = 20, knowledgeBaseId = '') =>
    data<GraphExtractJob[]>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/extracts?limit=${limit}&knowledge_base_id=${enc(knowledgeBaseId)}`,
    )),
  buildGraphStructure: (sceneId: string, payload: Record<string, unknown> = {}) =>
    data<GraphStructureBuildResult>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/build-structure`,
      { method: 'POST', json: payload },
    )),
  batchGraphAction: (
    sceneId: string,
    payload: Record<string, unknown>,
    reason: string,
  ) =>
    data<GraphBatchActionResult>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/graph/batch-action`,
      { method: 'POST', json: { ...payload, reason }, headers: reasonHeaders(reason) },
    )),

  // ------------------------------------------------------------ WP17 统一资产调用
  getAssetHubMeta: () =>
    data<AssetHubMeta>(request('/api/ops/knowledge/asset-hub/meta')),
  async listAssetCalls(
    sceneId: string,
    params: {
      employee_id?: string; status?: string; tool?: string; action?: string
      kind?: string; limit?: number; offset?: number
    } = {},
  ) {
    const query = new URLSearchParams()
    for (const key of ['employee_id', 'status', 'tool', 'action', 'kind'] as const) {
      if (params[key]) query.set(key, params[key] as string)
    }
    if (params.limit) query.set('limit', String(params.limit))
    if (params.offset) query.set('offset', String(params.offset))
    const suffix = query.toString() ? `?${query.toString()}` : ''
    const response = await request<Envelope<AssetCallLog[]> & { page: ApiPage }>(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/asset-calls${suffix}`,
    )
    return { items: response.data, page: response.page }
  },
  updateBindingAssetAuth: (
    sceneId: string, bindingId: string, assetAuth: AssetAuthConfig, reason: string,
  ) =>
    data<AgentBinding>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/agent-bindings/${enc(bindingId)}/asset-auth`,
      { method: 'PUT', json: { asset_auth: assetAuth, reason }, headers: reasonHeaders(reason) },
    )),

  // ------------------------------------------------------------ WP18 调用质量评估与导出预览
  getAssetEvalConfig: () =>
    data<AssetEvalConfig>(request('/api/ops/knowledge/asset-hub/eval-config')),
  putAssetEvalConfig: (payload: Record<string, unknown>, reason: string) =>
    data<AssetEvalConfig>(request('/api/ops/knowledge/asset-hub/eval-config', {
      method: 'PUT', json: payload, headers: reasonHeaders(reason),
    })),
  getAssetCallQuality: (
    sceneId: string,
    params: { days?: number; employee_id?: string; kind?: string; tool?: string; action?: string } = {},
  ) => {
    const query = new URLSearchParams()
    if (params.days) query.set('days', String(params.days))
    for (const key of ['employee_id', 'kind', 'tool', 'action'] as const) {
      if (params[key]) query.set(key, params[key] as string)
    }
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return data<AssetCallQuality>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/asset-calls/quality${suffix}`,
    ))
  },
  previewAssetExport: (sceneId: string, payload: Record<string, unknown>) =>
    data<AssetExportPreview>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/asset-export/preview`,
      { method: 'POST', json: payload },
    )),
  exportAssets: (sceneId: string, payload: Record<string, unknown>, reason: string) =>
    data<AssetExportResult>(request(
      `/api/ops/knowledge/scenes/${enc(sceneId)}/asset-export`,
      { method: 'POST', json: payload, headers: reasonHeaders(reason) },
    )),
}

// ------------------------------------------------------------ WP13 types
export type KnowledgeSceneDocumentSummary = {
  id: string
  document_id: string
  knowledge_base_id: string
  knowledge_base_name: string
  file_name: string
  status: string
  current_version_id: string
  metadata: Record<string, unknown>
  asset_id: string
  updated_at: string
  created_at: string
}

export type StandardScope = {
  stages?: string[]
  grades?: string[]
  subjects?: string[]
  agents?: string[]
  knowledge_base_ids?: string[]
  textbook_versions?: string[]
  note?: string
}

export type KnowledgeStandard = {
  id: string
  scene_id: string
  knowledge_base_id: string
  lineage_id: string
  asset_id: string
  document_id: string
  standard_type: string
  title: string
  summary: string
  scope: StandardScope
  effective_from: string
  effective_to: string
  version: number
  status: string
  review_status: string
  effective_status: string
  is_effective: boolean
  metadata: Record<string, unknown>
  created_by: string
  updated_by: string
  created_at: string
  updated_at: string
  document?: {
    id: string
    knowledge_base_id: string
    knowledge_base_name?: string
    file_name: string
    status: string
    current_version_id: string
    metadata: Record<string, unknown>
    chapter_count: number
  }
}

export type KnowledgeStandardDetail = KnowledgeStandard & {
  versions: KnowledgeStandard[]
  reviews: Array<{
    id: string
    action: string
    status: string
    reviewer: string
    reason: string
    before: Record<string, unknown>
    after: Record<string, unknown>
    created_at: string
  }>
  sources: Array<{
    id: string
    source_type: string
    source_ref_type: string
    source_ref_id: string
    source_version_id: string
    extractor: string
    confidence: number
    created_at: string
  }>
}

export type TextbookAsset = {
  asset_id: string
  asset_type: string
  title: string
  status: string
  review_status: string
  document_id: string
  document?: {
    id: string
    knowledge_base_id: string
    file_name: string
    status: string
    current_version_id: string
    updated_at: string
  } | null
  chapter_count: number
  metadata: Record<string, unknown>
  updated_at: string
}

export type TextbookNode = {
  id: string
  knowledge_base_id: string
  knowledge_base_name?: string
  name: string
  node_type: string
  parent_id: string
  order_index: number
  is_system: boolean
  metadata: Record<string, unknown>
  path: string
  asset_count: number
  assets?: TextbookAsset[]
  children: TextbookNode[]
}

export type TextbookTreeResponse = {
  scene_id: string
  items: TextbookNode[]
  totals: {
    stages: number
    grades: number
    subjects: number
    textbooks: number
    documents_total: number
    documents_classified: number
    documents_unclassified: number
  }
}

export type DocumentChapter = {
  id: string
  document_id: string
  document_version_id: string
  parent_id: string
  chapter_path: string
  level: number
  title: string
  page_start: number
  page_end: number
  order_index: number
  block_count: number
  children: DocumentChapter[]
}

export type ChapterTreeResponse = {
  document_id: string
  document_version_id: string
  items: DocumentChapter[]
  flat: DocumentChapter[]
  total: number
  max_level: number
}

export type QualityRule = {
  enabled: boolean
  severity: string
  min_chunk_chars?: number
  min_chapters?: number
  min_attribution_ratio?: number
  ignore_patterns?: string[]
  min_confidence?: number
  max_low_confidence_ratio?: number
  min_blocks?: number
  min_ratio?: number
}

export type QualityConfig = {
  enabled: boolean
  rules: Record<string, QualityRule>
  meta?: { updated_by?: string; updated_reason?: string; updated_at?: string }
}

export type QualityRun = {
  id: string
  scene_id: string
  status: string
  job_id: string
  triggered_by: string
  rules_snapshot: Record<string, unknown>
  stats: Record<string, unknown>
  error_code: string
  error_message: string
  started_at: string | null
  finished_at: string | null
  created_at: string
  updated_at: string
}

export type QualityIssue = {
  id: string
  scene_id: string
  run_id: string
  asset_id: string
  document_id: string
  document_version_id: string
  issue_type: string
  fingerprint: string
  severity: string
  status: string
  title: string
  detail: string
  evidence: Record<string, unknown>
  rule_id: string
  created_by: string
  created_at: string
  updated_at: string
  resolved_by: string
  resolved_at: string | null
  resolution_note: string
}

export type QualityIssueDetail = QualityIssue & {
  document?: {
    id: string
    knowledge_base_id: string
    file_name: string
    status: string
    current_version_id: string
  }
  reviews: Array<{
    id: string
    action: string
    status: string
    reviewer: string
    reason: string
    before: Record<string, unknown>
    after: Record<string, unknown>
    created_at: string
  }>
}

export type QualitySummary = {
  scene_id: string
  config: QualityConfig
  documents_total: number
  run_count: number
  latest_run: QualityRun | null
  has_runs: boolean
  issues: {
    total: number
    active: number
    by_status: Record<string, number>
    by_type: Record<string, number>
    by_severity: Record<string, number>
  }
  has_issues: boolean
}

// ------------------------------------------------------------ WP14 types
export type KnowledgeImageAsset = {
  id: string
  image_id: string
  scene_id: string
  knowledge_base_id?: string
  asset_id: string
  storage_backend: string
  blob_key: string
  sha256: string
  mime_type: string
  file_size: number
  width: number
  height: number
  file_name: string
  title: string
  description: string
  image_type: string
  stage: string
  grade: string
  subject: string
  textbook_version: string
  chapter_path: string
  knowledge_points: string[]
  tags: string[]
  source_type: string
  source_document_id: string
  source_version_id: string
  source_page: number
  source_bbox: Record<string, unknown>
  source_file_name: string
  caption: string
  extraction_method: string
  extractor_version: string
  ocr_text: string
  description_source: string
  license_type: string
  source_note: string
  status: string
  review_status: string
  metadata: Record<string, unknown>
  created_by: string
  updated_by: string
  created_at: string
  updated_at: string
  content_url?: string
}

export type KnowledgeImageDetail = KnowledgeImageAsset & {
  sources: Array<{
    id: string
    source_type: string
    source_ref_type: string
    source_ref_id: string
    source_version_id: string
    page_start: number
    page_end: number
    chapter_path: string
    locator: string
    bbox: Record<string, unknown>
    quote: string
    extractor: string
    extractor_version: string
    confidence: number
    created_at: string
  }>
  reviews: Array<{
    id: string
    action: string
    status: string
    reviewer: string
    reason: string
    before: Record<string, unknown>
    after: Record<string, unknown>
    created_at: string
  }>
  relations: Array<{
    id: string
    from_asset_id: string
    to_asset_id: string
    relation_type: string
    direction: string
    related_asset?: { id: string; title: string; asset_type: string; status: string } | null
    created_at: string
  }>
  cited_by_count: number
  deduplicated?: boolean
  source_added?: boolean
}

export type ImageFacetNode = {
  name: string
  count: number
  children?: ImageFacetNode[]
}

export type ImageFacets = {
  scene_id: string
  hierarchy: ImageFacetNode[]
  image_types: Array<{ name: string; count: number }>
  source_types: Array<{ name: string; count: number }>
  statuses: Array<{ name: string; count: number }>
  review_statuses: Array<{ name: string; count: number }>
  totals: {
    images: number
    total_size: number
    manual_uploads: number
    extracted: number
    published: number
  }
}

export type ImageProcessingConfig = {
  ocr_enabled: boolean
  description_enabled: boolean
  classify_enabled: boolean
  provider: string
  model: string
  meta?: { updated_by?: string; updated_reason?: string; updated_at?: string }
}

// ------------------------------------------------------------ WP15 types
export type ExamEnumOption = { value: string; label: string }

export type ExamImportConfig = {
  max_questions: number
  max_file_size_mb: number
  allowed_extensions: string[]
  auto_extract_enabled: boolean
  auto_extract_note: string
}

export type ExamConfig = {
  question_types: ExamEnumOption[]
  difficulties: ExamEnumOption[]
  subjects: string[]
  exam_types: ExamEnumOption[]
  import: ExamImportConfig
  meta?: { updated_by?: string; updated_reason?: string; updated_at?: string }
}

export type ExamAutoExtractStatus = {
  available: boolean
  status: string
  auto_extract_enabled?: boolean
  note: string
}

export type KnowledgeExamReview = {
  id: string
  asset_id: string
  asset_type: string
  review_type: string
  action: string
  status: string
  reviewer: string
  reason: string
  before: Record<string, unknown>
  after: Record<string, unknown>
  created_at: string
}

export type KnowledgeExamSource = {
  id: string
  asset_id: string
  source_type: string
  source_ref_type: string
  source_ref_id: string
  source_version_id: string
  page_start: number
  page_end: number
  chapter_path: string
  locator: string
  bbox: Record<string, unknown>
  quote: string
  extractor: string
  extractor_version: string
  confidence: number
  created_at: string
}

export type KnowledgeExamImageRef = {
  image_id: string
  asset_id: string
  title: string
  file_name: string
  image_type: string
  status: string
  mime_type: string
  width: number
  height: number
  content_url: string
}

export type KnowledgeExamKnowledgePointRef = {
  id: string
  title: string
  asset_type: string
  status: string
  exists: boolean
}

export type KnowledgeQuestionOption = { key: string; text: string }

export type KnowledgeExamQuestion = {
  id: string
  question_id: string
  scene_id: string
  asset_id: string
  knowledge_base_id: string
  paper_id: string
  question_no: string
  question_type: string
  stem: string
  options: KnowledgeQuestionOption[]
  answer: string
  analysis: string
  has_answer: boolean
  has_analysis: boolean
  difficulty: string
  knowledge_point_ids: string[]
  score: number
  source_page: number
  source_page_end: number
  source_bbox: Record<string, unknown>
  source_text: string
  source_paper_id: string
  source_version_id: string
  license_type: string
  source_note: string
  status: string
  review_status: string
  metadata: Record<string, unknown>
  created_by: string
  updated_by: string
  created_at: string
  updated_at: string
  paper_title?: string
}

export type KnowledgeExamQuestionDetail = KnowledgeExamQuestion & {
  sources: KnowledgeExamSource[]
  reviews: KnowledgeExamReview[]
  images: KnowledgeExamImageRef[]
  knowledge_points: KnowledgeExamKnowledgePointRef[]
  paper: {
    id: string
    title: string
    year: number
    region: string
    exam_type: string
    subject: string
  } | null
}

export type KnowledgeExamPaper = {
  id: string
  paper_id: string
  scene_id: string
  asset_id: string
  knowledge_base_id: string
  title: string
  year: number
  region: string
  exam_type: string
  subject: string
  stage: string
  grade: string
  source_type: string
  source_file_name: string
  source_storage_backend: string
  source_sha256: string
  source_mime_type: string
  source_file_size: number
  source_version_id: string
  has_source_file: boolean
  license_type: string
  source_note: string
  status: string
  review_status: string
  metadata: Record<string, unknown>
  created_by: string
  updated_by: string
  created_at: string
  updated_at: string
  question_count?: number
  file_url?: string
}

export type KnowledgeExamPaperDetail = KnowledgeExamPaper & {
  sources: KnowledgeExamSource[]
  reviews: KnowledgeExamReview[]
  questions: KnowledgeExamQuestion[]
  question_count: number
  auto_extract: ExamAutoExtractStatus
  file_url: string
}

export type ExamFacetNode = {
  name: string
  value?: string
  count: number
  children?: ExamFacetNode[]
}

export type ExamFacets = {
  scene_id: string
  hierarchy: ExamFacetNode[]
  statuses: Array<{ name: string; count: number }>
  review_statuses: Array<{ name: string; count: number }>
  question_types: Array<{ name: string; count: number }>
  difficulties: Array<{ name: string; count: number }>
  totals: {
    papers: number
    published_papers: number
    draft_papers: number
    archived_papers: number
    papers_with_source_file: number
    questions: number
    standalone_questions: number
    published_questions: number
    questions_missing_answer: number
    questions_missing_analysis: number
  }
}

export type ExamImportResult = {
  paper_id: string
  mode: string
  total: number
  created: number
  updated: number
  skipped: number
  failed: number
  created_ids: string[]
  updated_ids: string[]
  skipped_ids: string[]
  items: Array<Record<string, unknown>>
}

// ------------------------------------------------------------ WP16 types
export type GraphEnumOption = { value: string; label: string }

export type GraphConfig = {
  enabled: boolean
  provider: string
  model: string
  prompt_template: string
  max_entities: number
  max_relations: number
  min_confidence: number
  entity_types: GraphEnumOption[]
  relation_types: GraphEnumOption[]
  auto_extract_note: string
  meta?: { updated_by?: string; updated_reason?: string; updated_at?: string }
}

export type GraphEvidence = {
  id: string
  evidence_id: string
  scene_id: string
  entity_id: string
  relation_id: string
  source_asset_id: string
  source_type: string
  source_version_id: string
  page_start: number
  page_end: number
  chapter_path: string
  locator: string
  bbox: Record<string, unknown>
  quote: string
  extractor: string
  extractor_version: string
  confidence: number
  metadata: Record<string, unknown>
  created_by: string
  created_at: string
}

export type GraphReview = {
  id: string
  asset_id: string
  asset_type: string
  review_type: string
  action: string
  status: string
  reviewer: string
  reason: string
  before: Record<string, unknown>
  after: Record<string, unknown>
  created_at: string
}

export type GraphEntitySummary = {
  id: string
  knowledge_base_id?: string
  name: string
  entity_type: string
  canonical_key?: string
  status: string
  review_status?: string
  source_kind?: string
  manual_locked?: boolean
  confidence?: number
}

export type GraphEntity = {
  id: string
  knowledge_base_id?: string
  entity_id: string
  scene_id: string
  asset_id: string
  entity_type: string
  name: string
  canonical_key: string
  aliases: string[]
  properties: Record<string, unknown>
  status: string
  review_status: string
  source_kind: string
  manual_locked: boolean
  confidence: number
  version: number
  merged_into: string
  metadata: Record<string, unknown>
  created_by: string
  updated_by: string
  created_at: string
  updated_at: string
  relation_count?: number
}

export type GraphRelation = {
  id: string
  knowledge_base_id?: string
  relation_id: string
  scene_id: string
  source_entity_id: string
  target_entity_id: string
  relation_type: string
  properties: Record<string, unknown>
  status: string
  review_status: string
  source_kind: string
  manual_locked: boolean
  confidence: number
  version: number
  metadata: Record<string, unknown>
  created_by: string
  updated_by: string
  created_at: string
  updated_at: string
  evidence_count?: number
  source_entity?: GraphEntitySummary | null
  target_entity?: GraphEntitySummary | null
  other_entity?: GraphEntitySummary | null
  direction?: string
}

export type GraphEntityDetail = GraphEntity & {
  evidence: GraphEvidence[]
  reviews: GraphReview[]
  relations: GraphRelation[]
  merged_from: GraphEntitySummary[]
}

export type GraphRelationDetail = GraphRelation & {
  source_entity?: GraphEntitySummary | null
  target_entity?: GraphEntitySummary | null
  evidence: GraphEvidence[]
  reviews: GraphReview[]
}

export type GraphQueryResult = {
  scene_id: string
  entities: GraphEntity[]
  relations: GraphRelation[]
  total_entities: number
  total_relations: number
}

export type GraphNeighborhood = {
  scene_id: string
  entity_id: string
  depth: number
  nodes: GraphEntitySummary[]
  edges: GraphRelation[]
  node_count: number
  edge_count: number
}

export type GraphExtractTrigger = {
  job_id: string
  job_type: string
  status: string
  biz_key: string
  provider: string
  model: string
}

export type GraphExtractJob = {
  job_id: string
  job_type: string
  biz_key: string
  status: string
  attempts: number
  max_attempts: number
  last_error: string
  created_at: string
  updated_at: string
  payload: {
    idempotency_key?: string
    instructions?: string
    source_asset_ids?: string[]
    max_entities?: number
    max_relations?: number
    knowledge_base_id?: string
  }
}

export type GraphStructureBuildResult = {
  scene_id: string
  documents: number
  chapters_created: number
  chapters_skipped: number
  knowledge_points_created: number
  knowledge_points_skipped: number
  entities_created: number
  entities_skipped: number
  relations_created: number
  relations_skipped: number
  evidence_created: number
  skipped_documents: Array<{ document_id: string; reason: string }>
  limits: Record<string, unknown>
}

export type GraphBatchActionResult = {
  scene_id: string
  kind: string
  action: string
  total: number
  succeeded: number
  failed: number
  skipped: number
  results: Array<Record<string, unknown>>
}

export type GraphMergeResult = GraphEntityDetail & {
  merge_summary: {
    target_entity_id: string
    source_entity_ids: string[]
    relations_moved: number
    relations_archived: number
    questions_updated: number
    asset_relations_updated: number
  }
}

export type GraphSplitResult = {
  entity: GraphEntityDetail
  source: GraphEntityDetail
  migrated_relation_ids: string[]
}

// ------------------------------------------------------------ WP17 types
export type AssetAuthConfig = {
  types: string[]
  image_ids: string[]
  paper_ids: string[]
  question_ids: string[]
  standard_ids: string[]
  document_ids: string[]
  knowledge_point_ids: string[]
  export_enabled: boolean
}

export type AssetHubMeta = {
  kinds: string[]
  default_asset_types: string[]
  allowlist_keys: Record<string, string>
  export_formats: string[]
  pdf_status: string
  pdf_note: string
  permission_note: string
}

export type AssetCallLog = {
  id: string
  scene_id: string
  employee_id: string
  user_id: string
  session_id: string
  tool: string
  action: string
  kind: string
  asset_id: string
  query: string
  status: string
  error_code: string
  hit_count: number
  denied_count: number
  duration_ms: number
  sources: Array<Record<string, unknown>>
  created_at: string
}

// ------------------------------------------------------------ WP18 types
export type AssetEvalConfig = {
  window_days: number
  min_calls_for_eval: number
  denial_rate_warning: number
  error_rate_warning: number
  avg_duration_warning_ms: number
  p95_duration_warning_ms: number
  note: string
  meta?: { updated_by?: string; updated_reason?: string; updated_at?: string }
}

export type AssetQualityTotals = {
  calls: number
  ok: number
  denied: number
  error: number
  hit_count: number
  denied_count: number
  success_rate: number
  denial_rate: number
  error_rate: number
  avg_duration_ms: number
  p50_duration_ms: number
  p95_duration_ms: number
  max_duration_ms: number
}

export type AssetQualityGroup = {
  name?: string
  employee_id?: string
  tool?: string
  action?: string
  calls: number
  ok: number
  denied: number
  error: number
  hit_count: number
  denied_count?: number
  success_rate: number
  denial_rate: number
  error_rate: number
  avg_duration_ms: number
}

export type AssetQualityTrendPoint = {
  date: string
  calls: number
  ok: number
  denied: number
  error: number
  hit_count: number
  avg_duration_ms: number
}

export type AssetEvaluationReason = {
  code: string
  message: string
  value: number
  threshold: number
}

export type AssetCallQuality = {
  scene_id: string
  has_data: boolean
  window: {
    days: number
    since: string
    until: string
    employee_id?: string
    kind?: string
    tool?: string
    action?: string
  }
  totals: AssetQualityTotals
  by_kind: AssetQualityGroup[]
  by_tool: AssetQualityGroup[]
  by_employee: AssetQualityGroup[]
  trend: AssetQualityTrendPoint[]
  denial_reasons: Array<{ error_code: string; count: number }>
  evaluation: {
    status: string
    reasons: AssetEvaluationReason[]
    min_calls_for_eval: number
    thresholds: {
      denial_rate_warning: number
      error_rate_warning: number
      avg_duration_warning_ms: number
      p95_duration_warning_ms: number
    }
    note: string
  }
  config: AssetEvalConfig
}

export type AssetPreviewBlock = Record<string, unknown> & { type: string }

export type AssetExportPreview = {
  ok: boolean
  preview: boolean
  format: string
  title: string
  filename: string
  path: string
  size: number
  sha256: string
  blocks_count: number
  preview_blocks: AssetPreviewBlock[]
  embedded_images: Array<{ image_id: string; asset_id: string; sha256: string; size: number }>
  skipped_images: Array<{ image_id: string; reason: string }>
  warnings: string[]
  sources: Array<Record<string, unknown>>
  pdf_status: string
  pdf_note: string
}

export type AssetExportResult = {
  ok: boolean
  format: string
  title: string
  path: string
  project_id: string
  size: number
  sha256: string
  change_set_id: string
  pending_review: boolean
  blocks_count: number
  embedded_images: Array<{ image_id: string; asset_id: string; sha256: string; size: number }>
  skipped_images: Array<{ image_id: string; reason: string }>
  warnings: string[]
  sources: Array<Record<string, unknown>>
}

export default knowledgeApi
