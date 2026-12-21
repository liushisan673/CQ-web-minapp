/** 控制台 API 数据类型（与 cangqing/services/console_api.py 响应对齐）。 */

export type EmployeeStatus = 'active' | 'offboarded' | 'suspended'

export interface Employee {
  employee_id: string
  name: string
  display_name: string
  pack_id: string
  pack_version: string
  status: EmployeeStatus
  /** 能力卡：主智能体据此判断何时委派（空则继承技能摘要） */
  capability?: string
  industry?: string | null
  tiers: string[]
  created_at?: string
  updated_at?: string
}

export interface EmployeeList {
  items: Employee[]
  total: number
}

/** 项目预置团队成员；capability 为项目覆盖（空=继承），effective_* 为最终值 */
export interface ProjectTeamMember {
  employee_id: string
  name: string
  role: string
  capability: string
  employee_capability?: string
  effective_capability?: string
  capability_source?: 'project' | 'employee' | 'skills' | 'fallback'
}

export interface EmployeeDetail {
  employee: Employee
  pack: Record<string, any>
  graph_def: Record<string, any>
  official: Record<string, any>
  official_keys: string[]
}

export interface ImportResult {
  employee: Employee
  official_keys: string[]
}

export interface LicenseStatus {
  sku: string
  seats: number
  max_employees: number
  modules: { matrix: boolean; factory: boolean; governance: boolean }
  expired: boolean
  source: string
  note: string
  employee_count: number
  remaining_seats: number
}

export interface ModelStatus {
  active_provider: string
  configured?: boolean
  provider?: string
  model?: string
  api_base?: string
  api_key_set?: boolean
  max_tokens?: number
  temperature?: number
  reasoning_effort?: string | null
  preset?: string | null
  config_path?: string | null
  error?: string
}

export interface SetupField {
  name: string
  label: string
  type: 'string' | 'secret' | 'number' | 'boolean'
  required: boolean
  placeholder?: string | null
  help?: string | null
  /** 高级/开发者配置：用户端表单不展示，仅运维/接口使用 */
  advanced?: boolean
}

export interface ChannelInfo {
  name: string
  display_name: string
  enabled: boolean
  setup: { fields: SetupField[]; notes?: string | null }
  dependencies: string[]
  credential_keys?: string[]
  /** 非敏感当前绑定（employee_id / project_id），供表单回显 */
  public_config?: Record<string, string>
  connect_kind?: 'qr' | 'credentials'
  connectable?: boolean
  official_url?: string | null
  connected?: boolean
  runtime_ready?: boolean
}

export interface ChannelAccount {
  id: string
  channel_name: string
  label: string
  employee_id: string
  owner_user_id?: string | null
  enabled: boolean
  mode?: 'app' | 'bot'
  visibility?: 'private' | 'shared'
  scope?: 'company' | 'department' | 'personal'
  department_id?: string
  unauth_reply?: string
  my_role?: 'admin' | 'owner' | 'manager' | 'member' | string
  permissions?: {
    role?: string
    can_use: boolean
    can_view: boolean
    can_operate: boolean
    can_manage: boolean
    can_manage_members: boolean
    can_connect?: boolean
  }
  credential_keys: string[]
  extra: Record<string, unknown>
  created_at?: string
  updated_at?: string
}

export interface ChannelAccountMember {
  account_id: string
  user_id: string
  role: 'owner' | 'manager' | 'member' | string
  granted_by?: string | null
  created_at?: string | null
}

export interface ChannelAccountGrant {
  id?: string
  account_id: string
  principal_type: 'user' | 'department' | string
  principal_id: string
  role: 'use' | 'manager' | 'owner' | string
  granted_by?: string | null
  created_at?: string | null
  updated_at?: string | null
  source?: string
}

export interface ChannelSessionItem {
  id: string
  employee_id: string
  channel: string
  chat_id: string
  user_id: string
  project_id?: string | null
  title?: string | null
  account_id?: string | null
  account_label?: string | null
  account_mode?: string | null
  chat_type?: string
  created_at?: string
  updated_at?: string
}

export interface ChannelIdentity {
  channel: string
  external_user_id: string
  user_id: string
  username?: string
  display_name: string
  external_union_id?: string
  created_at?: string
  updated_at?: string
}

export interface ChannelDepartmentBinding {
  channel: string
  external_dept_id: string
  department_id: string
  department_name?: string
  created_at?: string
  updated_at?: string
}

export interface ChannelExternalDepartment {
  channel: string
  external_dept_id: string
  external_parent_id?: string
  name: string
  status: 'active' | 'stale' | string
  last_synced_at?: string
  mapped?: boolean
  department_id?: string
  department_name?: string
}

export interface ChannelOrgSyncCounts {
  departments_fetched: number
  departments_matched: number
  departments_bound: number
  departments_created: number
  departments_unmapped: number
  departments_stale: number
  departments_moved: number
  members_fetched: number
  members_matched: number
  members_unmatched: number
  members_unresolved: number
  memberships_created: number
  memberships_updated: number
  memberships_removed: number
  memberships_stale_marked: number
}

export interface ChannelOrgSyncDepartmentPlan {
  external_dept_id: string
  external_parent_id: string
  name: string
  action: 'matched' | 'bind' | 'create' | 'unmapped' | string
  mapping_source: string
  department_id: string
  department_name: string
  parent_department_id?: string
  reason?: string
}

export interface ChannelOrgSyncUnmatchedMember {
  external_user_id: string
  name: string
  external_union_id?: string
  dept_ids: string[]
  reason: string
}

export interface ChannelOrgSyncResult {
  channel: string
  dry_run: boolean
  auto_create: boolean
  synced_at: string
  counts: ChannelOrgSyncCounts
  department_plan: ChannelOrgSyncDepartmentPlan[]
  unmatched_members: ChannelOrgSyncUnmatchedMember[]
  unresolved_members: Array<{
    user_id: string
    username: string
    display_name?: string
    reason: string
  }>
  stale_departments: Array<{
    external_dept_id: string
    name: string
    external_parent_id?: string
  }>
  moved_departments: Array<{
    external_dept_id: string
    name: string
    old_parent_id: string
    new_parent_id: string
  }>
  stale_memberships: Array<{
    user_id: string
    username: string
    dept_id: string
    removed: boolean
  }>
  errors: Array<{ scope: string; message: string; [key: string]: unknown }>
}

export interface ChannelDepartmentStatusResponse {
  items: ChannelDepartmentBinding[]
  external_departments?: ChannelExternalDepartment[]
  sync?: {
    last_synced_at?: string
    active?: number
    stale?: number
    mapped?: number
    unmapped?: number
    channels?: string[]
  }
}

export interface ChannelMessage {
  id: string
  channel_name: string
  account_id?: string | null
  chat_id: string
  content: string
  status: 'pending' | 'sending' | 'sent' | 'failed'
  attempts: number
  max_attempts: number
  last_error?: string | null
  source?: string
  created_at?: string
  sent_at?: string | null
}

export interface AppUser {
  id: string
  user_id?: string
  username?: string
  display_name: string
  dept: string
  status: string
}

export interface ChannelConnectPayload {
  session_id: string
  status: 'pending' | 'succeeded' | 'failed' | 'expired' | 'cancelled'
  qr_url?: string
  message?: string
  challenge?: string
  verification_failed?: boolean
  interval_ms?: number
  expires_at_ms?: number
  account?: string
  domain?: string
  app_id?: string
}

export interface ConnectorInfo {
  name: string
  command: string
  args: string[]
  cwd: string
  enabled: boolean
  timeout_seconds: number
  transport: 'stdio' | 'sse' | 'http' | string
  url: string
  calls_per_minute: number
  env_keys: string[]
  header_keys: string[]
  created_at?: string | null
  updated_at?: string | null
}

export interface ConnectorTool {
  name: string
  description: string
  input_schema: Record<string, unknown>
}

export interface ProjectInfo {
  id: string
  name: string
  description: string
  employee_id: string
  owner_id: string
  /** 当前登录用户在项目中的有效角色（全局 admin 为 owner）。 */
  role?: 'owner' | 'member' | 'viewer' | string
  workspace_dir: string
  status: string
  pinned_at?: string
  file_count: number
  session_count: number
  created_at?: string
  updated_at?: string
}

export interface ProjectSession {
  session_id: string
  employee_id: string
  title: string
  pinned_at?: string
  created_at?: string
  updated_at?: string
  /** 会话来源标签：web=苍擎，其余为外部渠道名（如 wecom/feishu/weixin） */
  channel?: string
  chat_id?: string
  account_id?: string
  chat_type?: string
  user_id?: string
  project_id?: string
}

export interface ProjectFilePendingChange {
  change_set_id: string
  file_id: string
  change_type: 'added' | 'modified' | 'deleted' | 'renamed' | string
  status: 'pending' | 'conflict' | string
  origin_type?: string
  origin_id?: string
  title?: string
  summary?: string
  old_path?: string | null
  new_path?: string | null
}

export interface ProjectFile {
  path: string
  size: number
  sha256: string
  content_type: string
  created_at?: string
  updated_at?: string
  file_id?: string
  revision_no?: number
  pending?: boolean
  pending_change_set_id?: string
  pending_change_type?: string
  pending_status?: string
  pending_changes?: ProjectFilePendingChange[]
  /** 项目大附件自动入库状态（仅后端返回，可选） */
  ingested?: boolean
  ingest_status?: 'indexing' | 'ready' | 'failed' | string
  chunk_count?: number
  ingest_error?: string
  truncated?: boolean
}

export interface ProjectMember {
  user_id: string
  role: 'owner' | 'member' | 'viewer' | string
  created_at?: string
}

export interface ProjectFileVersion {
  id: string
  version_id?: string
  path: string
  size: number
  sha256: string
  content_type: string
  created_at?: string
  file_id?: string | null
  revision_no?: number | null
  previous_path?: string | null
  change_type?: string
  deleted?: boolean
  source?: string
  summary?: string
  legacy_unlinked?: boolean
  is_current?: boolean
  cleaned?: boolean
  tags?: string[]
}

export interface ProjectChangeSet {
  id: string
  project_id?: string
  status: string
  open?: boolean
  origin_type?: string
  origin_id?: string
  origin_meta?: Record<string, any>
  session_id?: string
  employee_id?: string
  parent_change_set_id?: string | null
  children_change_set_ids?: string[]
  turn_key?: string
  title?: string
  summary?: string
  created_at?: string
  updated_at?: string
  reviewed_at?: string | null
  reviewed_by?: string | null
  file_count?: number
  stats?: { added: number; modified: number; deleted: number; renamed: number }
  items?: ProjectChangeItem[]
  reviews?: ProjectChangeReview[]
}

export interface ProjectChangeItem {
  id: string
  change_set_id?: string
  file_id: string
  change_type: 'added' | 'modified' | 'deleted' | 'renamed' | string
  old_path?: string | null
  new_path?: string | null
  base_sha?: string | null
  base_revision_no?: number
  new_sha?: string | null
  new_size?: number | null
  new_content_type?: string | null
  status: 'pending' | 'accepted' | 'rejected' | 'conflict' | 'superseded' | string
  conflict_reason?: string | null
  updated_at?: string
}

export interface ProjectChangeReview {
  id: string
  file_change_id?: string | null
  scope: string
  actor_type: string
  actor: string
  action: string
  reason_code?: string | null
  comment?: string
  created_at?: string
}

export interface ProjectDiffLine {
  type: 'add' | 'del' | 'same' | string
  id?: string
  old_line?: number | null
  new_line?: number | null
  text: string
}

export interface ProjectDiffHunk {
  id?: string
  old_start: number
  old_lines: number
  new_start: number
  new_lines: number
  lines: ProjectDiffLine[]
}

export interface StructuredDiffChange {
  id?: string
  type: string
  [key: string]: any
}

export interface StructuredDiff {
  format: string
  summary: string
  changes: StructuredDiffChange[]
  fallback?: boolean
  truncated?: boolean
}

export interface ProjectDiff {
  file_id?: string
  change_type: string
  old_path?: string | null
  new_path?: string | null
  binary: boolean
  added_lines?: number
  deleted_lines?: number
  hunks?: ProjectDiffHunk[]
  message?: string
  status?: string
  conflict_reason?: string | null
  structured?: StructuredDiff
  from_version?: {
    version_id: string
    revision_no?: number | null
    path?: string | null
    sha256?: string
    size?: number
    change_type?: string
    deleted?: boolean
  }
  to_version?: {
    version_id: string
    revision_no?: number | null
    path?: string | null
    sha256?: string
    size?: number
    change_type?: string
    deleted?: boolean
  }
}

export interface ProjectFileHistoryItem {
  file_id: string
  path: string
  live: boolean
  deleted: boolean
  revision_no?: number | null
  latest_revision_no?: number | null
  version_count: number
  latest_at: string
  latest_version_id?: string
  latest_change_type?: string
  latest_source?: string
  latest_actor?: string
  latest_summary?: string
  tags?: string[]
}

export interface ProjectTimelineEvent {
  kind: 'review' | 'revision' | 'version' | 'apply' | string
  id: string
  source_table?: string
  action: string
  actor?: string
  actor_type?: string
  summary?: string
  reason_code?: string | null
  scope?: string
  path?: string
  file_id?: string
  version_id?: string
  revision_id?: string
  apply_id?: string
  change_set_id?: string | null
  file_change_id?: string | null
  seq?: number
  revision_no?: number | null
  file_count?: number
  apply_status?: string
  recovery_state?: string
  created_at: string
}

export interface ProjectRevision {
  id: string
  seq: number
  source: string
  change_set_id?: string | null
  apply_id?: string | null
  parent_revision_id?: string | null
  actor?: string | null
  summary?: string
  file_count: number
  created_at?: string
}

export interface ProjectRevisionItem {
  file_id: string
  path: string
  sha256: string
  size: number
  content_type?: string
  file_revision_no: number
  version_id?: string | null
  cleaned?: boolean
  action?: string
}

export interface RestorePreview {
  project_id: string
  current_project_revision_seq?: number
  expected_project_revision_seq: number
  current_revision?: ProjectRevision | null
  target_revision: ProjectRevision
  counts: { add: number; overwrite: number; delete: number; unchanged: number }
  samples: Record<string, ProjectRevisionItem[]>
  blocked?: {
    path: string
    file_id?: string
    file_revision_no: number
    reason: string
    message: string
  }[]
  can_restore?: boolean
  usable_files?: number
}

export interface RollbackPreview {
  file_id: string
  is_deleted: boolean
  action: string
  expected_revision_no: number
  summary: string
  current: { path: string | null; revision_no: number | null; sha256: string | null; size: number }
  target: {
    version_id: string
    revision_no: number | null
    path: string
    size: number
    sha256: string
    content_type?: string
    change_type?: string
    deleted?: boolean
  }
}

export interface Skill {
  id: string
  employee_id: string
  name: string
  description: string
  instruction: string
  enabled: boolean
  scope: 'official' | 'custom' | 'user' | string
  version: string
  source: string
  token_estimate: number
  execution_type?: string
  execution_code?: string
  skill_dir?: string
  entrypoint?: string
  requirements?: string
  trust_level?: string
  install_status?: 'pending' | 'installed' | 'failed' | string
  installed_at?: string
  created_at?: string
  updated_at?: string
}

export interface SkillRunLimits {
  memory_mb?: number
  cpu_seconds?: number
  processes?: number
  network?: string
  cpus?: string
  enforced?: boolean
}

export interface SkillRunLog {
  id: string
  session_id?: string | null
  entrypoint: string
  args: string[]
  exit_code?: number | null
  duration_ms: number
  stdout: string
  stderr: string
  output_files: { path: string; size: number }[]
  status: string
  error: string
  created_at?: string
  executor?: string
  limit_reason?: string
  limits?: SkillRunLimits
}

export interface SkillRevision {
  id: string
  version: string
  name: string
  description: string
  instruction: string
  created_by: string
  created_at?: string
}

export interface SkillTestRun {
  id: string
  input: string
  output: string
  status: string
  error: string
  duration_ms: number
  created_at?: string
}

export interface SkillDependency {
  skill_id: string
  name: string
}

export interface SkillUserOverride {
  skill_id: string
  user_id: string
  enabled: boolean | null
  instruction: string | null
  updated_by?: string
  updated_at?: string
}

export interface MarketSkill {
  id: string
  name: string
  description: string
  instruction: string
  category: string
  version: string
  publisher: string
  status: string
  checksum: string
  source_employee?: string
  created_at?: string
  updated_at?: string
  sandbox_status?: string
  scan_result?: string
  signature_alg?: string
  review_status?: string
  execution_type?: string
  execution_code?: string
}

export interface SkillGeneration {
  id: string
  employee_id: string
  source_text: string
  name: string
  description: string
  instruction: string
  status: string
  error: string
  skill_id?: string
  created_by: string
  created_at?: string
}

export interface TeamTask {
  id: string
  title: string
  role: string
  employee_id: string
  depends_on: string
  status: 'pending' | 'running' | 'completed' | 'failed' | 'waiting_confirmation' | 'cancelled' | string
  result: string
  position: number
  session_id?: string | null
  interrupt?: Record<string, any>
  parent_task_id?: string | null
  depth?: number
  created_by?: 'planner' | 'agent' | string
  prompt?: string
}

export interface TeamRun {
  id: string
  project_id: string
  session_id?: string | null
  user_text: string
  supervisor_id: string
  specialist_ids: string[]
  status: 'running' | 'completed' | 'partial' | 'failed' | 'cancelled' | 'waiting_confirmation' | string
  result: string
  tasks: TeamTask[]
  handoffs?: TeamHandoff[]
  budget_tokens?: number
  max_parallel?: number
  used_tokens?: number
  created_at?: string
  updated_at?: string
}

export interface TeamHandoff {
  id: string
  from_task_id: string
  to_task_id: string
  from_employee_id: string
  to_employee_id: string
  content: string
  created_at?: string
}

export interface MessageAttachmentMeta {
  name: string
  mime_type?: string
  size?: number
}

export interface SessionMessageMeta {
  entry?: string
  channel?: string
  chat_type?: string
  sender_id?: string
  sender_name?: string
  account_id?: string
  message_type?: string
  attachments?: MessageAttachmentMeta[]
  [key: string]: unknown
}

export interface SessionMessage {
  id?: string
  role: 'user' | 'assistant' | 'system' | string
  content: string
  created_at?: string
  meta?: SessionMessageMeta
  process?: AuditEvent[]
  /** 一级执行链路内折叠的二级分段（每段对应一段中间输出及其步骤）。 */
  sections?: ProcessSection[]
}

export interface WebProvider {
  id: string
  name: string
  credential: string
}

export interface WebSettings {
  enabled: boolean
  provider: string
  base_url: string
  api_key_set: boolean
  use_jina_reader: boolean
  jina_api_key_set: boolean
  max_results: number
  timeout: number
  updated_at?: string
  providers: WebProvider[]
}

export interface UsageSummary {  token_usage: {
    prompt_tokens: number
    completion_tokens: number
    total_tokens: number
    model_calls: number
  }
  counts: {
    projects: number
    sessions: number
    employees: number
  }
}

export interface ChatResult {
  employee_id: string
  session_id: string
  status: 'completed' | 'interrupted'
  final_text: string | null
  /** Core 终态为 cancelled 时由 meta 透出；legacy 用顶层 cancelled。 */
  cancelled?: boolean
  interrupts: Array<Record<string, any>>
  event_ids: string[]
  event_count: number
  meta: Record<string, any>
}

export interface AuditEvent {
  event_id: string
  ts: string
  tenant_id: string
  employee_id: string
  session_id: string | null
  channel: string | null
  actor: string
  event_type: string
  payload_schema_ver: string
  payload: Record<string, any>
  redactions: string[]
}

export interface AuditPage {
  items: AuditEvent[]
  total: number
  limit: number
  offset: number
}

/** 执行链路二级分段：对应一段中间输出及其产生的步骤事件。 */
export interface ProcessSection {
  key: string
  title?: string
  events: AuditEvent[]
}

export interface AuditParams {
  session_id?: string
  employee_id?: string
  event_type?: string
  event_types?: string
  channel?: string
  actor?: string
  text?: string
  ts_from?: string
  ts_to?: string
  order?: 'asc' | 'desc'
  limit?: number
  offset?: number
  replay?: number
}

export interface KnowledgeHit {
  id: string
  score: number
  file?: string | null
  excerpt: string
}

export interface KnowledgeSearchResult {
  backend: string
  items: KnowledgeHit[]
  total: number
}

export interface KnowledgeSources {
  employee_id: string
  library?: string | null
  onboarding?: string | null
}

export interface KnowledgeFolder {
  id: string
  parent_id: string
  name: string
  depth: number
  created_at?: string | null
  updated_at?: string | null
}

export interface KnowledgeDocument {
  id: string
  filename: string
  source: string
  chars: number
  chunk_count?: number
  source_ref?: string
  project_id?: string
  source_path?: string
  folder_id?: string
  created_at?: string | null
  updated_at?: string | null
}

export interface KnowledgeDocumentsPage {
  items: KnowledgeDocument[]
  total: number
  page: number
  page_size: number
  all_total?: number
}

export interface KnowledgeDocumentDetail {
  id: string
  employee_id: string
  filename: string
  source: string
  folder_id?: string
  chars: number
  chunk_count?: number
  content: string
}

export interface RetrievalOption {
  id: string
  name: string
}

export interface RetrievalSettings {
  embedding: {
    provider: string
    model: string
    model_dir?: string
    max_tokens?: number
    base_url: string
    timeout: number
    providers: RetrievalOption[]
    active: string
  }
  vector: {
    backend: string
    url: string
    timeout: number
    backends: RetrievalOption[]
    active_backend: string
    healthy: boolean
  }
  hybrid: {
    enabled: boolean
  }
  rerank: {
    enabled: boolean
    api_url: string
    model: string
    timeout: number
    api_key_set: boolean
  }
  keyword: {
    healthy: boolean
    backend: string
    entries: number
  }
  reindex?: Array<{
    tenant_id: string
    collection: string
    backend: string
    embedding_model: string
    status: string
    indexed_docs: number
    indexed_chunks: number
    error: string
    updated_at: string
  }>
  updated_at: string
  needs_rebuild?: boolean
}

export interface RetrievalTestResult {
  embedding: { active: string; dim: number; ms: number }
  vector: { backend: string; healthy: boolean }
  keyword: { healthy: boolean; backend: string; entries: number }
  rerank: { enabled: boolean; configured: boolean; api_key_set: boolean }
}

export interface RoleGrantInfo {
  role_id: string
  name: string
  data_scope: string
  scope_type: 'company' | 'department' | string
  scope_id: string
  builtin?: boolean
  company_wide?: boolean
  department_ids?: string[]
  permissions?: string[]
}

export interface AuthUser {
  username: string
  role: 'admin' | 'member'
  tenant_id?: string
  can_manage: boolean
  user_id?: string
  display_name?: string
  department_id?: string
  department_name?: string
  departments?: UserDepartment[]
  permissions?: string[]
  roles?: RoleGrantInfo[]
  managed_departments?: Array<{ dept_id: string; name: string }>
}

export interface RoleInfo {
  role_id: string
  name: string
  description: string
  builtin: boolean
  data_scope: string
  permissions: string[]
}

export interface PermissionInfo {
  code: string
  name: string
  module: string
  description: string
}

export interface DataScopeOption {
  value: string
  label: string
}

export interface UserRoleGrant {
  role_id: string
  role_name: string
  scope_type: 'company' | 'department' | string
  scope_id: string
  granted_by?: string | null
  created_at?: string | null
  data_scope?: string
  builtin?: boolean
}

export interface UserRolesPayload {
  user_id: string
  username: string
  display_name?: string
  grants: UserRoleGrant[]
  roles: RoleGrantInfo[]
  permissions: string[]
  managed_departments: Array<{ dept_id: string; name: string }>
}

export interface ResourceGrantItem {
  resource_type: string
  resource_id: string
  resource_name: string
  role: string
  source: string
  status?: string
  channel_name?: string
  mode?: string
  visibility?: string
  created_at?: string | null
}

export interface UserOverview {
  user: DirectoryUser
  role_grants: UserRoleGrant[]
  roles: RoleGrantInfo[]
  permissions: string[]
  managed_departments: Array<{ dept_id: string; name: string }>
  resource_grants: {
    projects: ResourceGrantItem[]
    channels: ResourceGrantItem[]
    total: number
  }
  external_identities: {
    channel: Array<{
      channel: string
      external_user_id: string
      display_name: string
      external_union_id?: string
      updated_at?: string | null
    }>
    sso: Array<{
      provider: string
      subject: string
      username: string
      updated_at?: string | null
    }>
  }
  audit_history: Array<{
    ts?: string | null
    actor?: string
    action?: string
    target?: string
    detail?: Record<string, unknown>
  }>
}

export interface UserImportResult {
  detail: string
  dry_run: boolean
  errors: string[]
  departments: { created: number; updated: number }
  users: { created: number; skipped: number }
  members: number
  total_departments?: number
}

export interface UserDepartment {
  user_id?: string
  dept_id: string
  dept_name?: string
  is_primary: boolean
  position?: string
  is_leader?: boolean
}

export interface DirectoryUser {
  user_id: string
  username: string
  display_name?: string
  role: 'admin' | 'member'
  status: 'active' | 'disabled'
  source: 'database' | 'environment'
  editable: boolean
  deletable: boolean
  created_at?: string | null
  updated_at?: string | null
  locked_until?: string | null
  department_id?: string
  department_name?: string
  departments?: UserDepartment[]
  email?: string
  mobile?: string
  title?: string
}

export interface DepartmentMember {
  user_id: string
  username: string
  display_name?: string
  role: string
  status: string
  source: string
  dept_id: string
  dept_name: string
  is_primary: boolean
  position: string
  is_leader: boolean
  departments?: UserDepartment[]
}

export interface Department {
  dept_id: string
  parent_id: string
  name: string
  sort_order: number
  status: 'active' | 'disabled'
  external_id: string
  manager_user_id?: string
  manager_username?: string
  manager_display_name?: string
  member_count?: number
  created_at?: string | null
  updated_at?: string | null
  children?: Department[]
}

export interface AuthSession {
  id: string
  source: string
  user_agent: string
  created_at: string
  last_seen_at: string
  expires_at: string
  current: boolean
}

export interface Tenant {
  tenant_id: string
  name: string
  status: 'active' | 'suspended' | 'deleted'
  plan: string
  data_plane: 'shared' | 'dedicated'
  note: string
  created_at: string | null
  updated_at: string | null
  suspended_at: string | null
  deleted_at: string | null
  retention_until: string | null
}

export interface SsoProvider {
  id: string
  label: string
  type: 'oidc' | 'ldap'
}

export interface MeResponse {
  auth_enabled: boolean
  authenticated: boolean
  user: AuthUser | null
}

export interface LoginResponse {
  detail: string
  user: AuthUser
}

export interface ModelTemplate {
  id: string
  name: string
  protocol: string
  base_url: string
  models: string[]
  description: string
  category?: 'cloud' | 'private' | 'custom' | string
}

export interface ModelProvider {
  id: string
  name: string
  template_id: string
  protocol: string
  base_url: string
  api_key_set: boolean
  models: string[]
  default_model: string | null
  enabled: boolean
  is_default: boolean
  created_at?: string | null
  updated_at?: string | null
}

export interface ModelProviderInput {
  name: string
  template_id: string
  base_url: string
  api_key?: string
  models?: string[]
  default_model?: string | null
  enabled?: boolean
}

// ------------------------------------------------------------ G4 治理中心
export interface GovernanceSpan {
  id: string
  kind: string
  name: string
  status: string
  duration_ms: number
  tokens_in: number
  tokens_out: number
  error: string
  input_digest: string
  output_digest: string
  created_at: string
  meta?: Record<string, unknown>
}

export interface GovernanceTrace {
  id: string
  run_id: string
  session_id: string
  employee_id: string
  project_id: string
  channel: string
  model: string
  status: string
  started_at: string
  ended_at: string
  tokens_in: number
  tokens_out: number
  total_tokens: number
  cost: number
  error: string
  spans?: GovernanceSpan[]
}

export interface GovernanceDashboard {
  window_days: number
  runs: { total: number; success_rate: number; by_status: Record<string, number> }
  tokens: { in: number; out: number; total: number }
  cost: number
  latency_ms: { p50: number; p95: number; max: number }
  tools: {
    calls: number
    failed: number
    failure_rate: number
    top: { name: string; calls: number; failed: number; avg_ms: number }[]
  }
  reviews: {
    pending: number
    decided: number
    rejected: number
    reject_rate: number
    avg_wait_seconds: number
  }
  recent_traces: GovernanceTrace[]
}

export interface GovernanceReviewItem {
  id: string
  position: number
  question: string
  options: { label: string; value: string }[]
  allow_other: boolean
  multiple: boolean
  answer: { selected?: string[]; custom_text?: string }
}

export interface GovernanceReview {
  id: string
  kind: string
  title: string
  question: string
  options: { label: string; value: string }[]
  allow_other: boolean
  multiple: boolean
  status: string
  selected: string[]
  custom_text: string
  reviewer_id: string
  comment: string
  session_id: string
  employee_id: string
  source_type: string
  source_id: string
  source_meta: Record<string, unknown>
  created_by: string
  created_at: string
  decided_at: string
  expires_at: string
  items: GovernanceReviewItem[]
}

export interface GovernanceEvalCase {
  id: string
  dataset_id: string
  name: string
  input: string
  expected: string
  rubric: Record<string, unknown>
  tags: string[]
  source: string
}

export interface GovernanceEvalDataset {
  id: string
  name: string
  description: string
  target_type: string
  target_id: string
  gate_min_pass_rate: number
  created_by: string
  created_at: string
  updated_at: string
}

export interface GovernanceEvalResult {
  id: string
  case_id: string
  case_name: string
  status: string
  score: number
  passed: boolean
  latency_ms: number
  cost: number
  output: string
  judge_detail: Record<string, unknown>
  metrics: Record<string, number>
}

export interface GovernanceEvalRun {
  id: string
  dataset_id: string
  model: string
  prompt_version: string
  kb_version: string
  status: string
  total: number
  passed: number
  pass_rate: number
  avg_score: number
  avg_latency_ms: number
  total_cost: number
  baseline_run_id: string
  gate_passed: boolean
  gate_reason: string
  summary: Record<string, any>
  created_by: string
  created_at: string
  finished_at: string
  results?: GovernanceEvalResult[]
}

export interface ExternalSkillRecord {
  id: string
  provider: string
  external_id: string
  name: string
  description: string
  version: string
  source_url: string
  license: string
  checksum: string
  signature: string
  signature_alg: string
  package_bytes: number
  status: string
  scan_result: Record<string, any>
  installed_skill_id: string
  installed_employee_id: string
  review_id: string
  created_at: string
  updated_at: string
}
