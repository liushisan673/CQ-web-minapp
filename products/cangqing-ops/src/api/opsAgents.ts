import { request } from './client'

export type AgentStatus = 'active' | 'offboarded' | 'suspended' | string

export type OpsAgent = {
  employee_id: string
  name: string
  display_name?: string
  pack_id?: string
  pack_version?: string
  status: AgentStatus
  capability?: string
  industry?: string
  tiers?: string[]
  created_at?: string | null
  updated_at?: string | null
}

export type OpsAgentListResponse = {
  items: OpsAgent[]
  total?: number
}

export type OpsAgentDetail = {
  employee: OpsAgent
  pack?: Record<string, unknown>
  graph_def?: Record<string, unknown>
  official?: Record<string, unknown>
  official_keys?: string[]
}

export type OpsSkill = {
  id: string
  employee_id?: string
  name: string
  description?: string
  instruction: string
  enabled: boolean
  scope?: string
  version?: string
  source?: string
  token_estimate?: number
  created_at?: string
  updated_at?: string
  execution_type?: string
  execution_code?: string
  skill_dir?: string
  entrypoint?: string
  requirements?: string
  trust_level?: string
  install_status?: string
  installed_at?: string
}

export type OpsSkillRevision = {
  id: string
  version?: string
  name?: string
  description?: string
  instruction?: string
  created_by?: string
  created_at?: string
}

export type OpsSkillTestRun = {
  id?: string
  skill_id?: string
  input?: string
  output?: string
  status?: string
  error?: string
  duration_ms?: number
  created_at?: string
}

export type OpsAgentProfile = {
  employee_id: string
  listing_status: string
  safety_status: string
  active_version_id?: string
  published_at?: string | null
  suspended_at?: string | null
  suspended_reason?: string
  created_at?: string
  updated_at?: string
  summary?: string
  visible_clients?: string[]
  route_visibility_meta?: Record<string, unknown>
  updated_by?: string
}

export type OpsAgentProfileMetaInput = {
  summary?: string
  visible_clients?: string[]
  route_visibility_meta?: Record<string, unknown>
}

export type OpsSkillGeneration = {
  id?: string
  generation_id?: string
  status?: string
  name?: string
  source_text?: string
  created_at?: string
  [key: string]: unknown
}

export type OpsSkillMarketItem = {
  id?: string
  market_id?: string
  name?: string
  description?: string
  category?: string
  status?: string
  [key: string]: unknown
}

export type OpsSkillImportResult = {
  detail?: string
  created?: OpsSkill[]
  skipped?: string[]
  errors?: string[]
}

export type CreateAgentPayload = {
  employee_id: string
  name: string
  industry?: string
  capability?: string
  system_prompt: string
  onboarding?: string
  taboos?: string[]
}

export type SkillPayload = {
  name: string
  description?: string
  instruction: string
  scope?: string
  execution_type?: string
  execution_code?: string
}

function reasonHeaders(reason?: string): HeadersInit | undefined {
  if (!reason) return undefined
  // HTTP 头只允许 ASCII：原因先 URL 编码，后端审计时解码
  return { 'X-Ops-Reason': encodeURIComponent(reason) }
}

function enc(value: string): string {
  return encodeURIComponent(value)
}

/** 运营端内部智能体（复用 kernel 员工/技能能力）。 */
export const opsAgentsApi = {
  list: (signal?: AbortSignal) =>
    request<OpsAgentListResponse>('/api/ops/agents', { signal }),

  detail: (employeeId: string, signal?: AbortSignal) =>
    request<OpsAgentDetail>(`/api/ops/agents/${enc(employeeId)}`, { signal }),

  knowledgeAgents: (signal?: AbortSignal) =>
    request<OpsAgentListResponse>('/api/ops/knowledge/agents', { signal }),

  knowledgeOverview: (employeeId: string, signal?: AbortSignal) =>
    request<{
      folders: { items: Array<{ id: string; name: string }> }
      documents: { items: Array<{ id: string; filename: string; folder_id?: string }>; total: number }
    }>(
      `/api/ops/agents/${enc(employeeId)}/knowledge-overview`, { signal },
    ),

  create: (payload: CreateAgentPayload, reason?: string) =>
    request<{ employee: OpsAgent; official_keys?: string[] }>('/api/ops/agents', {
      method: 'POST',
      json: payload,
      headers: reasonHeaders(reason),
    }),

  importPack: (file: File, employeeId?: string, reason?: string) => {
    const form = new FormData()
    form.append('file', file)
    if (employeeId?.trim()) form.append('employee_id', employeeId.trim())
    return request<{ employee: OpsAgent; official_keys?: string[] }>(
      '/api/ops/agents/import',
      {
        method: 'POST',
        body: form,
        headers: reasonHeaders(reason),
      },
    )
  },

  updateCapability: (employeeId: string, capability: string, reason?: string) =>
    request<{ employee: OpsAgent }>(`/api/ops/agents/${enc(employeeId)}`, {
      method: 'PATCH',
      json: { capability },
      headers: reasonHeaders(reason),
    }),

  updatePrompt: (
    employeeId: string,
    payload: { system_prompt: string; onboarding: string },
    reason?: string,
  ) =>
    request<{ employee: OpsAgent; official?: Record<string, unknown> }>(
      `/api/ops/agents/${enc(employeeId)}/prompt`,
      {
        method: 'PUT',
        json: payload,
        headers: reasonHeaders(reason),
      },
    ),

  updateStatus: (employeeId: string, status: string, reason?: string) =>
    request<{ employee: OpsAgent }>(`/api/ops/agents/${enc(employeeId)}/status`, {
      method: 'POST',
      json: { status },
      headers: reasonHeaders(reason),
    }),

  listSkills: (employeeId: string, signal?: AbortSignal) =>
    request<{ items: OpsSkill[] }>(`/api/ops/agents/${enc(employeeId)}/skills`, { signal }),

  createSkill: (employeeId: string, payload: SkillPayload, reason?: string) =>
    request<{ detail?: string; skill: OpsSkill }>(
      `/api/ops/agents/${enc(employeeId)}/skills`,
      {
        method: 'POST',
        json: payload,
        headers: reasonHeaders(reason),
      },
    ),

  updateSkill: (
    employeeId: string,
    skillId: string,
    payload: SkillPayload,
    reason?: string,
  ) =>
    request<{ detail?: string; skill: OpsSkill }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}`,
      {
        method: 'PUT',
        json: payload,
        headers: reasonHeaders(reason),
      },
    ),

  deleteSkill: (employeeId: string, skillId: string, reason?: string) =>
    request<{ detail?: string }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}`,
      { method: 'DELETE', headers: reasonHeaders(reason) },
    ),

  enableSkill: (employeeId: string, skillId: string, reason?: string) =>
    request<{ detail?: string; skill: OpsSkill }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}/enable`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),

  disableSkill: (employeeId: string, skillId: string, reason?: string) =>
    request<{ detail?: string; skill: OpsSkill }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}/disable`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),

  revisions: (employeeId: string, skillId: string, signal?: AbortSignal) =>
    request<{ items: OpsSkillRevision[] }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}/revisions`,
      { signal },
    ),

  rollbackSkill: (
    employeeId: string,
    skillId: string,
    revisionId: string,
    reason?: string,
  ) =>
    request<{ detail?: string; skill: OpsSkill }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}/rollback`,
      {
        method: 'POST',
        json: { revision_id: revisionId },
        headers: reasonHeaders(reason),
      },
    ),

  testSkill: (employeeId: string, skillId: string, input: string, reason?: string) =>
    request<{ detail?: string; run: OpsSkillTestRun }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}/test`,
      {
        method: 'POST',
        json: { input },
        headers: reasonHeaders(reason),
      },
    ),

  testRuns: (employeeId: string, skillId: string, signal?: AbortSignal) =>
    request<{ items: OpsSkillTestRun[] }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}/test-runs`,
      { signal },
    ),

  importSkills: (employeeId: string, file: File, reason?: string) => {
    const form = new FormData()
    form.append('file', file)
    return request<OpsSkillImportResult>(
      `/api/ops/agents/${enc(employeeId)}/skills/import`,
      {
        method: 'POST',
        body: form,
        headers: reasonHeaders(reason),
      },
    )
  },

  // ----------------------------------------------- O4 治理与版本（T-10）
  profile: (employeeId: string, signal?: AbortSignal) =>
    request<OpsAgentProfile>(`/api/ops/agents/${enc(employeeId)}/profile`, { signal }),

  updateProfile: (employeeId: string, payload: OpsAgentProfileMetaInput, reason: string) =>
    request<{ employee_id: string; updated: boolean }>(
      `/api/ops/agents/${enc(employeeId)}/profile`,
      { method: 'PATCH', json: payload, headers: reasonHeaders(reason) },
    ),

  publishVersion: (employeeId: string, listingStatus: string, reason: string) =>
    request<{ employee_id: string; version_id: string; version_no?: number; listing_status: string; safety_status: string }>(
      `/api/ops/agents/${enc(employeeId)}/publish-version`,
      { method: 'POST', json: { listing_status: listingStatus }, headers: reasonHeaders(reason) },
    ),

  emergencySuspend: (employeeId: string, reason: string) =>
    request<{ employee_id: string; safety_status: string }>(
      `/api/ops/agents/${enc(employeeId)}/emergency-suspend`,
      { method: 'POST', json: { reason }, headers: reasonHeaders(reason) },
    ),

  emergencyResume: (employeeId: string, reason: string) =>
    request<{ employee_id: string; safety_status: string }>(
      `/api/ops/agents/${enc(employeeId)}/emergency-resume`,
      { method: 'POST', json: { reason }, headers: reasonHeaders(reason) },
    ),

  // ----------------------------------------------- O4 技能高级能力
  skillMarket: (signal?: AbortSignal) =>
    request<{ items: OpsSkillMarketItem[] }>('/api/ops/skills/market', { signal }),

  installMarketSkill: (employeeId: string, marketId: string, reason: string) =>
    request<{ detail?: string; skill: OpsSkill }>(
      `/api/ops/agents/${enc(employeeId)}/skills/market/install`,
      { method: 'POST', json: { market_id: marketId }, headers: reasonHeaders(reason) },
    ),

  generateSkill: (employeeId: string, sourceText: string, reason: string) =>
    request<{ generation: OpsSkillGeneration }>(
      `/api/ops/agents/${enc(employeeId)}/skills/generate`,
      { method: 'POST', json: { source_text: sourceText }, headers: reasonHeaders(reason) },
    ),

  generations: (employeeId: string, signal?: AbortSignal) =>
    request<{ items: OpsSkillGeneration[] }>(
      `/api/ops/agents/${enc(employeeId)}/skills/generations`,
      { signal },
    ),

  approveGeneration: (employeeId: string, generationId: string, reason: string) =>
    request<{ detail?: string; generation: OpsSkillGeneration }>(
      `/api/ops/agents/${enc(employeeId)}/skills/generations/${enc(generationId)}/approve`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),

  rejectGeneration: (employeeId: string, generationId: string, reason: string) =>
    request<{ detail?: string; generation: OpsSkillGeneration }>(
      `/api/ops/agents/${enc(employeeId)}/skills/generations/${enc(generationId)}/reject`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),

  skillDependencies: (employeeId: string, skillId: string, signal?: AbortSignal) =>
    request<{ items: Record<string, unknown>[] }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}/dependencies`,
      { signal },
    ),

  updateSkillDependencies: (employeeId: string, skillId: string, dependsOn: string[], reason: string) =>
    request<{ detail?: string; items: Record<string, unknown>[] }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}/dependencies`,
      { method: 'PUT', json: { depends_on: dependsOn }, headers: reasonHeaders(reason) },
    ),

  skillOverrides: (employeeId: string, skillId: string, signal?: AbortSignal) =>
    request<{ items: Record<string, unknown>[] }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}/overrides`,
      { signal },
    ),

  updateSkillOverride: (
    employeeId: string,
    skillId: string,
    payload: { user_id: string; enabled?: boolean | null; instruction?: string | null },
    reason: string,
  ) =>
    request<{ detail?: string; items?: Record<string, unknown>[] }>(
      `/api/ops/agents/${enc(employeeId)}/skills/${enc(skillId)}/overrides`,
      { method: 'PUT', json: payload, headers: reasonHeaders(reason) },
    ),
}


export type AgentKnowledgeDocument = {
  id: string
  filename: string
  folder_id?: string | null
  ingest_status?: string
  content_type?: string
  size_bytes?: number
  created_at?: string
  updated_at?: string
  error?: string
}

export type AgentKnowledgeFolder = { id: string; name: string; parent_id?: string | null }

export const agentKnowledgeApi = {
  documents: (employeeId: string, signal?: AbortSignal) =>
    request<{ items: AgentKnowledgeDocument[]; total: number }>(
      `/api/ops/agents/${enc(employeeId)}/knowledge/documents?page=1&page_size=200`, { signal },
    ),
  detail: (employeeId: string, documentId: string, signal?: AbortSignal) =>
    request<Record<string, unknown>>(
      `/api/ops/agents/${enc(employeeId)}/knowledge/documents/${enc(documentId)}`, { signal },
    ),
  downloadUrl: (employeeId: string, documentId: string) =>
    `/api/ops/agents/${enc(employeeId)}/knowledge/documents/${enc(documentId)}/download`,
  createFolder: (employeeId: string, name: string, parentId?: string) =>
    request<{ folder: AgentKnowledgeFolder; items: AgentKnowledgeFolder[] }>(`/api/ops/agents/${enc(employeeId)}/knowledge/folders`, {
      method: 'POST', json: { employee_id: employeeId, name, parent_id: parentId || null },
    }),
  upload: (employeeId: string, file: File, folderId?: string) => {
    const form = new FormData()
    form.append('file', file)
    form.append('employee_id', employeeId)
    if (folderId) form.append('folder_id', folderId)
    return request<Record<string, unknown>>(
      `/api/ops/agents/${enc(employeeId)}/knowledge/upload`, { method: 'POST', body: form },
    )
  },
  move: (employeeId: string, documentId: string, folderId?: string) =>
    request<Record<string, unknown>>(
      `/api/ops/agents/${enc(employeeId)}/knowledge/documents/${enc(documentId)}/move`,
      { method: 'POST', json: { employee_id: employeeId, folder_id: folderId || null } },
    ),
  removeDocument: (employeeId: string, documentId: string) =>
    request<{ detail?: string }>(
      `/api/ops/agents/${enc(employeeId)}/knowledge/documents/${enc(documentId)}`, { method: 'DELETE' },
    ),
  removeFolder: (employeeId: string, folderId: string) =>
    request<{ detail?: string }>(
      `/api/ops/agents/${enc(employeeId)}/knowledge/folders/${enc(folderId)}`, { method: 'DELETE' },
    ),
  rebuild: (employeeId: string) =>
    request<Record<string, unknown>>(`/api/ops/agents/${enc(employeeId)}/knowledge/rebuild`, { method: 'POST', json: { employee_id: employeeId } }),
  retrieval: (employeeId: string, signal?: AbortSignal) =>
    request<Record<string, unknown>>('/api/ops/agents/' + enc(employeeId) + '/knowledge/retrieval', { signal }),
  saveRetrieval: (employeeId: string, payload: Record<string, unknown>) =>
    request<Record<string, unknown>>('/api/ops/agents/' + enc(employeeId) + '/knowledge/retrieval', { method: 'PUT', json: payload }),
  testRetrieval: (employeeId: string, query: string) =>
    request<Record<string, unknown>>(`/api/ops/agents/${enc(employeeId)}/knowledge/retrieval/test`, { method: 'POST', json: { text: query } }),
}


export type O5KnowledgeScene = {
  scene_id: string; name: string; description: string; status: string;
  knowledge_base_count: number; agent_count: number;
}
export type O5KnowledgeBase = {
  knowledge_base_id: string; name: string; description: string;
  storage_scope: 'employee_legacy'; owner_employee_id: string; status: string;
  document_count?: number; indexed_document_count?: number;
}
export const o5KnowledgeApi = {
  syncAgents: () => request<{ synced: number; scene_name: string }>('/api/ops/knowledge/sync-agents', { method: 'POST' }),
  scenes: (signal?: AbortSignal) => request<{ items: O5KnowledgeScene[] }>('/api/ops/knowledge/scenes', { signal }),
  createScene: (payload: { name: string; description?: string }) =>
    request<O5KnowledgeScene>('/api/ops/knowledge/scenes', { method: 'POST', json: payload }),
  scene: (sceneId: string, signal?: AbortSignal) =>
    request<{ scene: O5KnowledgeScene; knowledge_bases: O5KnowledgeBase[]; agents: Array<{ employee_id: string; knowledge_access_mode: 'legacy' | 'scene' | 'hybrid'; status: string }> }>(`/api/ops/knowledge/scenes/${enc(sceneId)}`, { signal }),
  knowledgeBases: (signal?: AbortSignal) => request<{ items: O5KnowledgeBase[] }>('/api/ops/knowledge/bases', { signal }),
  createKnowledgeBase: (payload: { name: string; description?: string; storage_scope: 'employee_legacy' | 'dedicated'; owner_employee_id?: string }) =>
    request<O5KnowledgeBase>('/api/ops/knowledge/bases', { method: 'POST', json: payload }),
  setSceneKnowledgeBases: (sceneId: string, knowledge_base_ids: string[]) =>
    request<{ scene_id: string; knowledge_base_ids: string[] }>(`/api/ops/knowledge/scenes/${enc(sceneId)}/knowledge-bases`, { method: 'PUT', json: { knowledge_base_ids } }),
  setSceneStatus: (sceneId: string, status: 'draft' | 'active' | 'archived') =>
    request<{ scene_id: string; status: string }>(`/api/ops/knowledge/scenes/${enc(sceneId)}/status`, { method: 'PUT', json: { status } }),
  setSceneAgents: (sceneId: string, agents: Array<{ employee_id: string; knowledge_access_mode: 'legacy' | 'scene' | 'hybrid' }>) =>
    request<{ scene_id: string; agents: Array<{ employee_id: string; knowledge_access_mode: string }> }>(`/api/ops/knowledge/scenes/${enc(sceneId)}/agents`, { method: 'PUT', json: { agents } }),
}
