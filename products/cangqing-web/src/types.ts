/** 知题 AI Web 网页端接口类型（与 products/cangqing/service 真实响应对齐）。 */

export interface GradeOption {
  value: string
  label: string
}

export interface AuthUser {
  username: string
  role: 'admin' | 'member'
  can_manage?: boolean
  user_id?: string
  display_name?: string
  grade?: string
  grade_label?: string
  grade_bound?: boolean
  masked_phone?: string
  phone_bound?: boolean
  password_usable?: boolean
  wechat_bound?: boolean
  wechat_identity_count?: number
  deletion_pending?: boolean
  deletion_requested_at?: string | null
  deletion_effective_at?: string | null
  account_status?: string
}

export interface MeResponse {
  auth_enabled: boolean
  authenticated: boolean
  user: AuthUser | null
  needs_grade?: boolean
}

export interface LoginResponse {
  detail: string
  user: AuthUser
  needs_grade?: boolean
}

export interface AuthSession {
  id: string
  source: string
  user_agent: string
  created_at: string
  last_seen_at: string
  expires_at: string
  current: boolean
  client_type?: string
  device_info?: string
  session_ids?: string[]
  session_count?: number
  device_label?: string
  device_type?: string
  os_name?: string
  os_version?: string
  browser_name?: string
  browser_version?: string
}

export interface WechatIdentity {
  identity_id: string
  provider: string
  provider_type: 'miniapp' | 'web' | string
  nickname: string
  avatar_url?: string
  openid_masked: string
  bound_at: string
  can_unbind: boolean
}

export interface PrivacyDocument {
  doc_id?: string
  doc_type: string
  version: string
  title: string
  content: string
  content_format?: string
  effective_at: string
  status?: string
  published_at?: string | null
}

export interface PrivacyConsent {
  consent_id: string
  doc_type: string
  doc_version: string
  client_type: string
  accepted_at: string
  action: string
}

export interface UserDevice {
  device_id: string
  client_type: string
  device_type?: string
  device_model?: string
  os_name?: string
  os_version?: string
  browser_name?: string
  browser_version?: string
  app_version?: string
  first_seen_at: string
  last_seen_at: string
  status: string
  consent_version?: string
  device_label?: string
}

export interface DeleteRequestResult {
  detail: string
  deletion_requested_at: string
  deletion_effective_at: string
  cooling_off_days: number
  status: string
}

export interface ConsumerProfile {
  user_id: string
  username: string
  display_name: string
  grade: string
  grade_label: string
  grade_bound: boolean
  grade_options: GradeOption[]
  updated_at?: string | null
  // 计费中心就绪后由后端返回；缺失时界面展示「暂未开通」且不显示会员标志
  points?: number | null
  is_member?: boolean
  member_label?: string | null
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

export interface ProjectInfo {
  id: string
  name: string
  description: string
  employee_id: string
  owner_id: string
  role?: 'owner' | 'member' | 'viewer' | string
  workspace_dir: string
  status: string
  project_kind?: 'default' | 'standard' | string
  is_default?: boolean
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
  channel?: string
  project_id?: string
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
  ingest_status?: 'indexing' | 'ready' | 'failed' | string
  chunk_count?: number
  truncated?: boolean
}

/** 输出文件历史版本（GET /api/consumer/projects/{id}/files/versions）。 */
export interface ProjectFileVersion {
  id?: string
  version_id?: string
  path: string
  size: number
  sha256?: string
  content_type?: string
  created_at?: string
  file_id?: string
  revision_no?: number
  previous_path?: string | null
  deleted?: boolean
  change_type?: string
  source?: string
  summary?: string
  is_current?: boolean
}

/** 回收站条目（GET /api/consumer/trash；到期时间以服务端返回为准）。 */
export interface TrashEntry {
  id: string
  entry_type: 'project' | 'session' | 'file' | string
  ref_id: string
  project_id: string
  title: string
  deleted_at: string
  purge_at: string
  remaining_seconds: number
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
  message_type?: string
  attachments?: MessageAttachmentMeta[]
  round_id?: string
  turn?: number
  intermediate?: boolean
  [key: string]: unknown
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

export interface ProcessSection {
  key: string
  title?: string
  events: AuditEvent[]
}

export interface SessionMessage {
  id?: string
  role: 'user' | 'assistant' | 'system' | string
  content: string
  created_at?: string
  meta?: SessionMessageMeta
  process?: AuditEvent[]
  sections?: ProcessSection[]
}

export interface ChatResult {
  status: 'completed' | 'interrupted' | 'cancelled' | 'failed'
  final_text?: string | null
  cancelled?: boolean
  interrupts: Array<Record<string, any>>
  meta: Record<string, any>
}

export interface SetupField {
  name: string
  label: string
  type: 'string' | 'secret' | 'number' | 'boolean'
  required: boolean
  placeholder?: string | null
  help?: string | null
  advanced?: boolean
}

export interface ChannelInfo {
  name: string
  display_name: string
  enabled: boolean
  setup: { fields: SetupField[]; notes?: string | null }
  dependencies: string[]
  credential_keys?: string[]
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
  unauth_reply?: string
  my_role?: 'admin' | 'owner' | 'manager' | 'member' | string
  permissions?: {
    role?: string
    can_use?: boolean
    can_view?: boolean
    can_operate?: boolean
    can_manage?: boolean
    can_manage_members?: boolean
    can_connect?: boolean
  }
  credential_keys?: string[]
  extra?: Record<string, unknown>
  created_at?: string
  updated_at?: string
}

export interface ChannelConnectPayload {
  session_id?: string
  status: 'pending' | 'succeeded' | 'failed' | 'expired' | 'cancelled' | string
  qr_url?: string
  message?: string
  challenge?: string
  verification_failed?: boolean
  interval_ms?: number
  expires_at_ms?: number
  account?: string
}

export interface ScheduleItem {
  id: string
  name: string
  project_id: string
  project_name?: string
  employee_id?: string | null
  employee_name?: string
  prompt: string
  cron: string
  cron_text?: string
  timezone: string
  enabled: boolean
  next_run_at?: string | null
  last_run_at?: string | null
  last_status?: string | null
  last_error?: string | null
  created_at?: string
  updated_at?: string
}

export interface ScheduleRun {
  id: string
  schedule_id: string
  session_id?: string
  status: string
  started_at?: string
  finished_at?: string | null
  error?: string | null
}

/** 消息中心（B4）：站内公告与个人通知分开展示，与小程序共用 notification_read_state */
export interface AnnouncementItem {
  announcement_id: string
  title: string
  body: string
  content_format?: 'markdown' | 'plain'
  level: 'info' | 'notice' | 'warning'
  clients?: string[]
  pinned: boolean
  popup_enabled: boolean
  start_at?: string | null
  end_at?: string | null
  published_at?: string | null
  is_read: boolean
  read_at?: string | null
}

export interface NotificationItem {
  notification_id: string
  type: string
  title: string
  body: string
  content_format?: 'markdown' | 'plain'
  level: string
  link?: string
  related_ref?: string
  mandatory?: boolean
  is_read: boolean
  read_at?: string | null
  created_at: string
  expires_at?: string | null
}

export interface UnreadCountResponse {
  notifications_unread: number
  announcements_unread: number
  total_unread: number
}

// ------------------------------------------------------------ W4 计费中心（B5-1/B5-2/B5-3）
export type BillingMode = 'off' | 'shadow' | 'enforce'

export interface BillingAccount {
  enabled: boolean
  billing_mode?: BillingMode
  detail?: string
  account_status?: string
  wallet_status?: string
  available_micro?: number
  frozen_micro?: number
  balance_micro?: number
  lifetime_topup_micro?: number
  lifetime_consumed_micro?: number
  lifetime_refund_micro?: number
  lifetime_compensation_micro?: number
  status?: string
  updated_at?: string
}

export interface BillingBalance {
  enabled: boolean
  billing_mode?: BillingMode
  detail?: string
  available_micro?: number
  frozen_micro?: number
  balance_micro?: number
  status?: string
  expiring_soon?: { lot_id: string; remaining_micro: number; expires_at: string } | null
}

export interface BillingLot {
  lot_id: string
  source: string
  granted_micro: number
  remaining_micro: number
  frozen_micro: number
  consumed_micro: number
  expired_micro: number
  expires_at: string
  status: string
  created_at: string
}

export interface BillingTransaction {
  tx_id: string
  type: string
  amount_micro: number
  available_delta_micro: number
  frozen_delta_micro: number
  balance_after_micro: number
  frozen_after_micro: number
  ref_type: string
  ref_id: string
  reason: string
  created_at: string
}

export interface BillingUsageEvent {
  usage_event_id: string
  context_id: string
  event_type: string
  model: string
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  reasoning_tokens: number
  total_tokens: number
  chargeable: boolean
  amount_micro: number
  billing_mode: string
  error_kind: string
  created_at: string
}

export interface BillingRunBill {
  enabled: boolean
  context_id?: string
  billing_mode?: string
  status?: string
  reserved_micro?: number
  actual_micro?: number
  consumed_micro?: number
  shortfall_micro?: number
  pricing_version_id?: string
  created_at?: string
  settled_at?: string
  chargeable_events?: number
  accrued_micro?: number
  settled_micro?: number
  unpaid_micro?: number
  detail?: string
}

export interface BillingPackage {
  package_id: string
  code: string
  version: number
  name: string
  type: 'member' | 'credits' | string
  description: string
  price_cents: number
  currency: string
  credits_micro: number
  validity_days: number
  member_days: number
  purchase_limit: number
  purchase_limit_window_days: number
  benefits: Record<string, unknown>
  applicable_clients: string[]
  sort_order: number
  status: string
  created_at: string
  updated_at: string
}

export interface BillingOrder {
  order_id: string
  out_trade_no: string
  client_type: string
  channel: string
  package_id: string
  package_snapshot: Record<string, any>
  amount_cents: number
  currency: string
  status: string
  created_at: string
  paid_at: string
  fulfilled_at: string
  closed_at: string
  updated_at: string
}

export interface BillingPaymentInfo {
  transaction_id: string
  order_id: string
  channel: string
  amount_cents: number
  payment_status: string
  order_status: string
  fulfilled_at: string
  created_at: string
  updated_at: string
  credit_arrival: string
}

export interface BillingPayResult {
  status: string
  order_id: string
  out_trade_no: string
  transaction_id: string
  channel: string
  amount_cents: number
  pay_params: Record<string, any>
}

export interface BillingRefund {
  refund_id: string
  refund_no: string
  out_refund_no: string
  order_id: string
  amount_cents: number
  status: string
  review_status?: string
  payment_refund_status: string
  credit_reclaim_status: string
  credit_reclaim_expected_micro: number
  credit_reclaim_actual_micro: number
  credit_reclaim_skipped_micro: number
  reason: string
  review_reason?: string
  reviewed_by: string
  reviewed_at: string
  origin?: string
  expires_at?: string
  closed_at?: string
  close_reason?: string
  channel_error_code?: string
  channel_error_message?: string
  credit_reclaim_error?: string
  created_at: string
  updated_at: string
  completed_at: string
  can_cancel?: boolean
}

export interface BillingMember {
  enabled: boolean
  billing_mode?: string
  detail?: string
  is_member?: boolean
  expires_at?: string
  package_code?: string
  auto_renew?: boolean
  subscriptions?: Array<Record<string, any>>
  packages?: BillingPackage[]
}

export interface BillingCheckinStatus {
  enabled: boolean
  detail?: string
  checkin_date?: string
  checked_in?: boolean
  reward_micro?: number
  is_member?: boolean
}

export interface BillingCheckinRecord {
  checkin_id: string
  checkin_date: string
  reward_micro: number
  is_member: boolean
  created_at: string
}
