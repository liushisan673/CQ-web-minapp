/**
 * 运营端 O3 计费运营接口（全部 `/api/billing/ops/*`）。
 * - 仅以独立运营会话 Cookie 访问；写操作统一携带 `X-Ops-Reason`（URL 编码）；
 * - 一次性 `X-Ops-Reauth` 由 client.ts 的 reauth 处理器自动补齐，幂等键由 client.ts 自动生成（可显式覆盖）；
 * - 定价管理（价格版本/模型倍率/资源定价）与对账外部导入为测试版接口；报表接口尚未实现，对应页面显示「暂未开通」。
 */
import { request } from './client'

export type BillingMode = 'off' | 'shadow' | 'enforce'
export type ClientType = 'web' | 'miniapp'

function toQuery(filters: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(filters)) {
    if (value === undefined || value === null || value === '') continue
    search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

function reasonHeaders(reason?: string): HeadersInit | undefined {
  if (!reason) return undefined
  return { 'X-Ops-Reason': encodeURIComponent(reason) }
}

function enc(value: string): string {
  return encodeURIComponent(value)
}

// ------------------------------------------------------------------ 套餐
export type BillingPackage = {
  package_id: string
  code: string
  version: number
  name: string
  type: 'member' | 'credits'
  description: string
  price_cents: number
  currency: string
  credits_micro: number
  validity_days: number
  member_days: number
  purchase_limit: number
  purchase_limit_window_days: number
  benefits: Record<string, unknown>
  applicable_clients: ClientType[]
  sort_order: number
  status: 'draft' | 'on_sale' | 'off_sale'
  created_by: string
  created_at: string
  updated_at: string
}

export type PackageInput = {
  code: string
  name: string
  type: 'member' | 'credits'
  description?: string
  price_cents: number
  currency?: string
  credits_micro?: number
  validity_days?: number
  member_days?: number
  purchase_limit?: number
  purchase_limit_window_days?: number
  benefits?: Record<string, unknown>
  applicable_clients?: ClientType[]
  sort_order?: number
}

export type PackagePatch = Partial<Omit<PackageInput, 'code'>>

export type PackageListResponse = {
  items: BillingPackage[]
  total: number
  page: number
  page_size: number
}

// ------------------------------------------------------------------ 规则/模拟
export type BillingRuleItem = {
  rule_key: string
  configured: boolean
  value: unknown
}

export type BillingRuleListResponse = {
  billing_mode: BillingMode
  available_keys: string[]
  rules: BillingRuleItem[]
}

export type BillingModeSource = 'locked_env' | 'db' | 'env' | 'default' | string

export type BillingModeStatus = {
  billing_mode: BillingMode
  source: BillingModeSource
  env_mode: BillingMode
  db_mode: BillingMode | ''
  locked: boolean
  lock_env: string
  available_modes: BillingMode[]
  rule_key?: string
}

export type SimulateInput = {
  model: string
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  reasoning_tokens: number
}

export type SimulateResponse = {
  available: boolean
  dry_run?: boolean
  writes_ledger?: boolean
  pricing_version_id?: string
  version_no?: number
  model?: string
  multipliers?: Record<string, number>
  normalized_tokens?: number
  token_breakdown?: Record<string, number>
  rounding_mode?: string
  estimated_credits_micro?: number
  code?: string
  detail?: string
}

// ------------------------------------------------------------------ 渠道
export type PaymentChannel = {
  channel: string
  name: string
  enabled: boolean
  available: boolean
  merchant_scope: string
  schema: { type?: string; fields?: string[] }
  config_configured: boolean
  change_log: Array<{
    at?: string
    by?: string
    reason?: string
    change_note?: string
    changes?: Array<Record<string, unknown>>
  }>
  updated_by: string
  updated_at: string
  note: string
}

export type ChannelPutInput = {
  enabled?: boolean
  config?: Record<string, string>
  change_note?: string
}

// ------------------------------------------------------------------ 账户
export type BillingAccountListItem = {
  account_id: string
  masked_user_id: string
  status: string
  created_at: string
  wallet_id: string
  available_micro: number
  frozen_micro: number
  wallet_status: string
}

export type BillingAccountDetail = {
  account: {
    account_id: string
    masked_user_id: string
    status: string
    created_at: string
  }
  wallet: null | {
    wallet_id: string
    available_micro: number
    frozen_micro: number
    lifetime_topup_micro: number
    lifetime_consumed_micro: number
    status: string
  }
  lots: Array<{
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
  }>
  transactions: Array<{
    tx_id: string
    type: string
    amount_micro: number
    available_delta_micro: number
    frozen_delta_micro: number
    balance_after_micro: number
    created_at: string
  }>
  reservations: Array<{
    reservation_id: string
    context_id: string
    amount_micro: number
    outstanding_micro: number
    status: string
    created_at: string
  }>
}

export type CreditAdjustResult = {
  status: string
  detail?: string
  lot_id?: string
  amount_micro?: number
  available_micro?: number
  frozen_micro?: number
}

// ------------------------------------------------------------------ 订单/支付
export type OrderStatus =
  | 'created'
  | 'pending_payment'
  | 'paid'
  | 'fulfilled'
  | 'closed'
  | 'partially_refunded'
  | 'refunded'

export type OrderPackageSnapshot = {
  package_id?: string
  code?: string
  version?: number
  name?: string
  type?: string
  price_cents?: number
  currency?: string
  credits_micro?: number
  validity_days?: number
  member_days?: number
  benefits?: Record<string, unknown>
}

export type Order = {
  order_id: string
  out_trade_no: string
  client_type: ClientType
  channel: string
  package_id: string
  package_snapshot: OrderPackageSnapshot
  amount_cents: number
  currency: string
  status: OrderStatus
  merchant_scope: string
  created_at: string
  paid_at: string
  fulfilled_at: string
  closed_at: string
  updated_at: string
  masked_user_id?: string
}

export type OrderPayment = {
  transaction_id: string
  channel: string
  channel_trade_no: string
  amount_cents: number
  status: string
  created_at: string
  updated_at: string
}

export type OrderRefund = {
  refund_id: string
  refund_no: string
  out_refund_no: string
  order_id: string
  payment_transaction_id: string
  amount_cents: number
  status: string
  review_status: string
  payment_refund_status: string
  credit_reclaim_status: string
  credit_reclaim_expected_micro: number
  credit_reclaim_actual_micro: number
  credit_reclaim_skipped_micro: number
  credit_reclaim_tx_id?: string
  credit_reclaim_error?: string
  reason: string
  review_reason?: string
  reviewed_by: string
  reviewed_at: string
  executed_by?: string
  executed_at?: string
  execute_reason?: string
  origin?: string
  initiator?: string
  expires_at?: string
  closed_at?: string
  close_reason?: string
  freeze_id?: string
  channel?: string
  channel_refund_no?: string
  channel_refund_status?: string
  channel_error_code?: string
  channel_error_message?: string
  channel_error_recoverable?: boolean
  query_attempts?: number
  recovery_attempts?: number
  last_recovery_error?: string
  recovery_exhausted?: boolean
  calc_base_granted_micro?: number
  calc_base_remaining_micro?: number
  calc_gift_remaining_micro?: number
  calc_paid_cents?: number
  calc_refundable_cents?: number
  calc_digest?: string
  calc_snapshot?: Record<string, unknown>
  created_at: string
  updated_at: string
  completed_at: string
  masked_user_id?: string
}

export type OrderDetail = {
  order: Order
  payments: OrderPayment[]
  refunds: OrderRefund[]
  fulfillment: null | {
    status: string
    attempts: number
    last_error: string
    updated_at: string
  }
}

export type PaymentDetailResponse = {
  transaction: {
    transaction_id: string
    order_id: string
    channel: string
    channel_trade_no: string
    amount_cents: number
    status: string
    created_at: string
    updated_at: string
    order_out_trade_no: string
    order_amount_cents: number
    order_status: string
  }
  callbacks: Array<{
    callback_id: string
    verify_result: string
    processed: boolean
    created_at: string
  }>
}

export type ReplayFulfillmentResult = {
  status: string
  order_id?: string
  credits_micro?: number
  member_days?: number
  billing_mode?: string
}

export type QueryChannelResult = {
  order_id: string
  order_status: string
  channel: string
  channel_query_supported: boolean
  transaction: null | { transaction_id: string; status: string }
  detail: string
}

// ------------------------------------------------------------------ 退款
export type Refund = OrderRefund

export type RefundReviewResult = {
  status: string
  refund_id?: string
  payment_refund_status?: string
  credit_reclaim_status?: string
  review_status?: string
  axis?: string
  detail?: string
  refund?: Refund
  preview?: RefundPreview
}

export type RefundPreview = {
  status: string
  detail?: string
  order_id: string
  order_status: string
  paid_cents: number
  already_refunded_cents?: number
  paid_left_cents?: number
  base_granted_micro: number
  base_remaining_micro: number
  gift_remaining_micro: number
  refundable_cents: number
  reclaim_expected_micro: number
  digest: string
  lot_id?: string
  gift_lot_id?: string
  active_refund_id?: string
  active_refund_status?: string
  order?: {
    order_id: string
    out_trade_no: string
    status: string
    amount_cents: number
    currency: string
    channel: string
    package_snapshot?: OrderPackageSnapshot
    paid_at?: string
    created_at?: string
    user_id?: string
    account_id?: string
  }
}

export type RefundEvent = {
  event_id: string
  event_type: string
  from_status: string
  to_status: string
  actor: string
  reason: string
  detail: Record<string, unknown>
  created_at: string
}

export type RefundTracking = {
  order: null | {
    order_id: string
    out_trade_no: string
    buyer_user_id: string
    account_id: string
    channel: string
    amount_cents: number
    currency: string
    status: string
    package_snapshot: OrderPackageSnapshot
    created_at: string
    paid_at: string
    fulfilled_at: string
  }
  payment: null | {
    transaction_id: string
    channel: string
    channel_trade_no: string
    amount_cents: number
    status: string
    created_at: string
    updated_at?: string
  }
  freeze: null | {
    freeze_id: string
    refund_id: string
    order_id: string
    wallet_id: string
    lot_id: string
    base_micro: number
    status: string
    created_at: string
    updated_at: string
    released_at: string
    reclaimed_at: string
  }
  base_lot: null | Record<string, unknown>
  gift_lot: null | Record<string, unknown>
  calc_basis: {
    formula: string
    paid_cents: number
    base_granted_micro: number
    base_remaining_micro: number
    gift_remaining_micro: number
    refundable_cents: number
    digest: string
    snapshot: Record<string, unknown>
  }
  consumption_allocations: Array<{
    allocation_id: string
    lot_id: string
    order_id: string
    tx_id: string
    ref_type: string
    ref_id: string
    amount_micro: number
    created_at: string
    lot_source: string
    credit_kind: string
  }>
  reservation_lots: Array<{
    reservation_id: string
    lot_id: string
    amount_micro: number
    settled_micro: number
    released_micro: number
    created_at: string
  }>
  events: RefundEvent[]
}

export type RefundDetailResponse = {
  refund: Refund
  tracking: RefundTracking
  expires_at: string
  application_ttl_days: number
}

export type DeadLetterTask = {
  source_type: 'background_job' | 'billing_outbox'
  source_id: string
  task_type: string
  biz_key: string
  payload: Record<string, unknown>
  status: string
  attempts: number
  max_attempts: number
  last_error: string
  dead_letter_reason?: string
  dead_letter_at?: string
  created_at: string
  updated_at: string
  acknowledged?: null | { reason: string; handled_by: string; handled_at: string }
  refund?: Refund
  events?: Array<{
    event_id: string
    from_status: string
    to_status: string
    attempts: number
    worker: string
    detail: string
    created_at: string
  }>
}

// ------------------------------------------------------------------ 对账
export type ReconciliationBatch = {
  reconciliation_id: string
  batch_no: string
  status: string
  source: string
  imported_count: number
  matched_count: number
  diff_count: number
  summary: Record<string, unknown>
  created_by: string
  created_at: string
  closed_at: string
}

export type ReconciliationDiff = {
  diff_id: string
  order_id: string
  payment_transaction_id: string
  diff_type: string
  expected: Record<string, unknown>
  actual: Record<string, unknown>
  status: string
  resolution: string
  resolved_by: string
  created_at: string
  updated_at: string
}

// ------------------------------------------------------------------ 定价（测试版）
export type RoundingMode = 'ceil' | 'round' | 'floor'
export type PricingVersionStatus = 'draft' | 'active' | 'archived'

export type PricingVersion = {
  pricing_version_id: string
  version_no: number
  base_tokens_per_credit: number
  rounding_mode: RoundingMode | string
  status: PricingVersionStatus | string
  effective_at: string
  created_by: string
  created_at: string
  model_count: number
  resource_count: number
}

export type ModelPricing = {
  model_pricing_id: string
  pricing_version_id: string
  model_name: string
  input_multiplier: string
  output_multiplier: string
  cache_read_multiplier: string
  cache_write_multiplier: string
  reasoning_multiplier: string
  cost_input_micro: number
  cost_output_micro: number
  created_at: string
}

export type ResourcePricing = {
  resource_pricing_id: string
  pricing_version_id: string
  resource_key: string
  unit_price_micro: number
  created_at: string
}

export type PricingVersionListResponse = {
  items: PricingVersion[]
  active_version_id: string
  total: number
}

export type PricingVersionDetail = {
  pricing_version: PricingVersion
  models: ModelPricing[]
  resources: ResourcePricing[]
}

export type ModelPricingInput = {
  model_name: string
  input_multiplier: string
  output_multiplier: string
  cache_read_multiplier: string
  cache_write_multiplier: string
  reasoning_multiplier: string
  cost_input_micro: number
  cost_output_micro: number
}

export type ReconciliationImportInput = {
  reconciliation_id?: string
  batch_no?: string
  source?: string
  format?: 'json' | 'csv'
  rows?: Array<Record<string, unknown>>
  text?: string
  note?: string
  include_missing_local?: boolean
}

export type ReconciliationImportResult = {
  status: string
  reconciliation_id: string
  batch_no: string
  imported_count: number
  matched_count: number
  diff_count: number
  new_diffs: number
  note?: string
}

// ------------------------------------------------------------------ 审计
export type BillingAuditItem = {
  audit_id: string
  action: string
  target_type: string
  target_id: string
  actor_name: string
  reason: string
  result: string
  before: Record<string, unknown>
  after: Record<string, unknown>
  created_at: string
}

export type BillingAuditListResponse = {
  items: BillingAuditItem[]
  total: number
  page: number
  page_size: number
}

// ================================================================== API
export const billingOpsApi = {
  // 套餐
  listPackages: (filters: { status?: string; code?: string; page?: number; page_size?: number } = {}, signal?: AbortSignal) =>
    request<PackageListResponse>(`/api/billing/ops/packages${toQuery(filters)}`, { signal }),
  getPackage: (packageId: string, signal?: AbortSignal) =>
    request<{ package: BillingPackage }>(`/api/billing/ops/packages/${enc(packageId)}`, { signal }),
  createPackage: (payload: PackageInput, reason: string) =>
    request<{ package: BillingPackage }>('/api/billing/ops/packages', {
      method: 'POST', json: payload, headers: reasonHeaders(reason),
    }),
  updatePackage: (packageId: string, payload: PackagePatch, reason: string) =>
    request<{ package: BillingPackage }>(`/api/billing/ops/packages/${enc(packageId)}`, {
      method: 'PATCH', json: payload, headers: reasonHeaders(reason),
    }),
  publishPackage: (packageId: string, reason: string) =>
    request<{ package_id: string; status: string }>(`/api/billing/ops/packages/${enc(packageId)}/publish`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  unpublishPackage: (packageId: string, reason: string) =>
    request<{ package_id: string; status: string }>(`/api/billing/ops/packages/${enc(packageId)}/unpublish`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  newPackageVersion: (packageId: string, reason: string) =>
    request<{ package: BillingPackage }>(`/api/billing/ops/packages/${enc(packageId)}/new-version`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),

  // 规则与模拟
  listRules: (signal?: AbortSignal) =>
    request<BillingRuleListResponse>('/api/billing/ops/rules', { signal }),
  getBillingMode: (signal?: AbortSignal) =>
    request<BillingModeStatus>('/api/billing/ops/mode', { signal }),
  updateBillingMode: (mode: BillingMode, reason: string) =>
    request<BillingModeStatus>('/api/billing/ops/mode', {
      method: 'PUT', json: { mode, reason }, headers: reasonHeaders(reason),
    }),
  updateRule: (ruleKey: string, value: unknown, reason: string) =>
    request<{ rule_key: string; value: unknown; updated: boolean }>(`/api/billing/ops/rules/${enc(ruleKey)}`, {
      method: 'PUT', json: { value }, headers: reasonHeaders(reason),
    }),
  simulate: (payload: SimulateInput, signal?: AbortSignal) =>
    request<SimulateResponse>('/api/billing/ops/simulate', { method: 'POST', json: payload, signal }),

  // 渠道
  listChannels: (signal?: AbortSignal) =>
    request<{ channels: PaymentChannel[] }>('/api/billing/ops/payment-channels', { signal }),
  updateChannel: (channel: string, payload: ChannelPutInput, reason: string) =>
    request<{ channel: string; enabled: boolean; available: boolean; config_configured: boolean }>(
      `/api/billing/ops/payment-channels/${enc(channel)}`,
      { method: 'PUT', json: payload, headers: reasonHeaders(reason) },
    ),
  enableChannel: (channel: string, reason: string) =>
    request<{ channel: string; enabled: boolean; available: boolean }>(
      `/api/billing/ops/payment-channels/${enc(channel)}/enable`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),
  disableChannel: (channel: string, reason: string) =>
    request<{ channel: string; enabled: boolean; available: boolean }>(
      `/api/billing/ops/payment-channels/${enc(channel)}/disable`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),
  testChannel: (channel: string) =>
    request<{ channel: string; ok: boolean; available: boolean; detail: string }>(
      `/api/billing/ops/payment-channels/${enc(channel)}/test`, { method: 'POST' },
    ),

  // 账户
  listAccounts: (filters: { keyword?: string; status?: string; page?: number; page_size?: number } = {}, signal?: AbortSignal) =>
    request<{ items: BillingAccountListItem[]; total: number; page: number; page_size: number }>(
      `/api/billing/ops/accounts${toQuery(filters)}`, { signal },
    ),
  getAccount: (accountId: string, signal?: AbortSignal) =>
    request<BillingAccountDetail>(`/api/billing/ops/accounts/${enc(accountId)}`, { signal }),
  grantCredits: (accountId: string, payload: { amount_micro: number; source: string; source_ref?: string; expires_at?: string; reason: string }, reason: string) =>
    request<CreditAdjustResult>(`/api/billing/ops/accounts/${enc(accountId)}/grant`, {
      method: 'POST', json: payload, headers: reasonHeaders(reason),
    }),
  adjustCredits: (accountId: string, payload: { type: 'grant' | 'deduct' | 'compensate'; amount_micro: number; reason: string }, reason: string) =>
    request<CreditAdjustResult>(`/api/billing/ops/accounts/${enc(accountId)}/adjust`, {
      method: 'POST', json: payload, headers: reasonHeaders(reason),
    }),

  // 订单与支付
  listOrders: (filters: { user_id?: string; status?: string; channel?: string; order_id?: string; page?: number; page_size?: number } = {}, signal?: AbortSignal) =>
    request<{ items: Order[]; total: number; page: number; page_size: number }>(
      `/api/billing/ops/orders${toQuery(filters)}`, { signal },
    ),
  getOrder: (orderId: string, signal?: AbortSignal) =>
    request<OrderDetail>(`/api/billing/ops/orders/${enc(orderId)}`, { signal }),
  replayFulfillment: (orderId: string, reason: string) =>
    request<ReplayFulfillmentResult>(`/api/billing/ops/orders/${enc(orderId)}/replay-fulfillment`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  closeOrder: (orderId: string, reason: string) =>
    request<{ order_id: string; status: string }>(`/api/billing/ops/orders/${enc(orderId)}/close`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  queryChannel: (orderId: string) =>
    request<QueryChannelResult>(`/api/billing/ops/orders/${enc(orderId)}/query-channel`, {
      method: 'POST',
    }),
  getPayment: (transactionId: string, signal?: AbortSignal) =>
    request<PaymentDetailResponse>(`/api/billing/ops/payments/${enc(transactionId)}`, { signal }),

  // 退款
  listRefunds: (filters: {
    status?: string
    review_status?: string
    payment_refund_status?: string
    credit_reclaim_status?: string
    origin?: string
    user_id?: string
    order_id?: string
    page?: number
    page_size?: number
  } = {}, signal?: AbortSignal) =>
    request<{ items: Refund[]; total: number; page: number; page_size: number }>(
      `/api/billing/ops/refunds${toQuery(filters)}`, { signal },
    ),
  previewRefund: (orderId: string, signal?: AbortSignal) =>
    request<RefundPreview>(`/api/billing/ops/refunds/preview${toQuery({ order_id: orderId })}`, { signal }),
  initiateRefund: (payload: { order_id: string; reason: string; preview_digest: string }, reason: string) =>
    request<RefundReviewResult>('/api/billing/ops/refunds', {
      method: 'POST', json: payload, headers: reasonHeaders(reason),
    }),
  getRefund: (refundId: string, signal?: AbortSignal) =>
    request<RefundDetailResponse>(`/api/billing/ops/refunds/${enc(refundId)}`, { signal }),
  getRefundEvents: (refundId: string, signal?: AbortSignal) =>
    request<{ refund_id: string; events: RefundEvent[] }>(
      `/api/billing/ops/refunds/${enc(refundId)}/events`, { signal },
    ),
  approveRefund: (refundId: string, reason: string) =>
    request<RefundReviewResult>(`/api/billing/ops/refunds/${enc(refundId)}/approve`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  rejectRefund: (refundId: string, reason: string) =>
    request<RefundReviewResult>(`/api/billing/ops/refunds/${enc(refundId)}/reject`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  executeRefund: (refundId: string, reason: string, previewDigest?: string) =>
    request<RefundReviewResult>(`/api/billing/ops/refunds/${enc(refundId)}/execute`, {
      method: 'POST',
      json: previewDigest ? { preview_digest: previewDigest } : {},
      headers: reasonHeaders(reason),
    }),
  retryRefund: (refundId: string, reason: string) =>
    request<RefundReviewResult>(`/api/billing/ops/refunds/${enc(refundId)}/retry`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),
  cancelRefund: (refundId: string, reason: string) =>
    request<RefundReviewResult>(`/api/billing/ops/refunds/${enc(refundId)}/cancel`, {
      method: 'POST', headers: reasonHeaders(reason),
    }),

  // 死信任务
  listDeadLetters: (filters: { source_type?: string; status?: string; page?: number; page_size?: number } = {}, signal?: AbortSignal) =>
    request<{ items: DeadLetterTask[]; total: number; page: number; page_size: number }>(
      `/api/billing/ops/dead-letters${toQuery(filters)}`, { signal },
    ),
  getDeadLetter: (sourceType: string, sourceId: string, signal?: AbortSignal) =>
    request<{ task: DeadLetterTask }>(
      `/api/billing/ops/dead-letters/${enc(sourceType)}/${enc(sourceId)}`, { signal },
    ),
  retryDeadLetter: (sourceType: string, sourceId: string, reason: string) =>
    request<{ status: string; detail?: string; task?: DeadLetterTask }>(
      `/api/billing/ops/dead-letters/${enc(sourceType)}/${enc(sourceId)}/retry`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),
  ackDeadLetter: (sourceType: string, sourceId: string, payload: { reason: string }, reason: string) =>
    request<{ status: string; detail?: string }>(
      `/api/billing/ops/dead-letters/${enc(sourceType)}/${enc(sourceId)}/ack`,
      { method: 'POST', json: payload, headers: reasonHeaders(reason) },
    ),

  // 对账
  listReconciliations: (filters: { page?: number; page_size?: number } = {}, signal?: AbortSignal) =>
    request<{ items: ReconciliationBatch[]; total: number; page: number; page_size: number }>(
      `/api/billing/ops/reconciliation${toQuery(filters)}`, { signal },
    ),
  createReconciliation: (payload: { batch_no?: string }, reason: string) =>
    request<{ reconciliation_id: string; batch_no: string; status: string }>('/api/billing/ops/reconciliation', {
      method: 'POST', json: payload, headers: reasonHeaders(reason),
    }),
  getReconciliation: (reconciliationId: string, signal?: AbortSignal) =>
    request<{ batch: ReconciliationBatch }>(`/api/billing/ops/reconciliation/${enc(reconciliationId)}`, { signal }),
  runReconciliation: (reconciliationId: string, reason: string) =>
    request<{ status: string; reconciliation_id: string; matched_count: number; diff_count: number }>(
      `/api/billing/ops/reconciliation/${enc(reconciliationId)}/run`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),
  closeReconciliation: (reconciliationId: string, reason: string) =>
    request<{ reconciliation_id: string; status: string }>(
      `/api/billing/ops/reconciliation/${enc(reconciliationId)}/close`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),
  listDiffs: (reconciliationId: string, filters: { status?: string; page?: number; page_size?: number } = {}, signal?: AbortSignal) =>
    request<{ items: ReconciliationDiff[]; total: number; page: number; page_size: number }>(
      `/api/billing/ops/reconciliation/${enc(reconciliationId)}/diffs${toQuery(filters)}`, { signal },
    ),
  resolveDiff: (
    diffId: string,
    payload: { resolution: 'mark_resolved' | 'manual_adjust'; adjust_type?: 'grant' | 'deduct'; amount_micro?: number; note?: string },
    reason: string,
  ) =>
    request<{ diff_id: string; status: string; resolution: string; adjust: CreditAdjustResult | null }>(
      `/api/billing/ops/reconciliation/diffs/${enc(diffId)}/resolve`,
      { method: 'POST', json: payload, headers: reasonHeaders(reason) },
    ),
  reconciliationImport: (payload: ReconciliationImportInput, reason: string) =>
    request<ReconciliationImportResult>('/api/billing/ops/reconciliation/import', {
      method: 'POST', json: payload, headers: reasonHeaders(reason),
    }),

  // 定价（测试版接口：价格版本/模型倍率/资源定价）
  listPricingVersions: (signal?: AbortSignal) =>
    request<PricingVersionListResponse>('/api/billing/ops/pricing-versions', { signal }),
  getPricingVersion: (versionId: string, signal?: AbortSignal) =>
    request<PricingVersionDetail>(`/api/billing/ops/pricing-versions/${enc(versionId)}`, { signal }),
  createPricingVersion: (payload: { base_tokens_per_credit: number; rounding_mode: RoundingMode }, reason: string) =>
    request<{ pricing_version: PricingVersion }>('/api/billing/ops/pricing-versions', {
      method: 'POST', json: payload, headers: reasonHeaders(reason),
    }),
  updatePricingVersion: (
    versionId: string,
    payload: { base_tokens_per_credit?: number; rounding_mode?: RoundingMode; effective_at?: string },
    reason: string,
  ) =>
    request<{ pricing_version: PricingVersion }>(`/api/billing/ops/pricing-versions/${enc(versionId)}`, {
      method: 'PATCH', json: payload, headers: reasonHeaders(reason),
    }),
  publishPricingVersion: (versionId: string, payload: { effective_at?: string }, reason: string) =>
    request<{ pricing_version_id: string; status: string; version_no: number; effective_at: string }>(
      `/api/billing/ops/pricing-versions/${enc(versionId)}/publish`,
      { method: 'POST', json: payload, headers: reasonHeaders(reason) },
    ),
  archivePricingVersion: (versionId: string, reason: string) =>
    request<{ pricing_version_id: string; status: string }>(
      `/api/billing/ops/pricing-versions/${enc(versionId)}/archive`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),
  copyPricingVersion: (versionId: string, reason: string) =>
    request<{ pricing_version: PricingVersion }>(
      `/api/billing/ops/pricing-versions/${enc(versionId)}/copy`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),
  upsertModelPricing: (versionId: string, payload: ModelPricingInput, reason: string) =>
    request<{ model: ModelPricing }>(`/api/billing/ops/pricing-versions/${enc(versionId)}/models`, {
      method: 'PUT', json: payload, headers: reasonHeaders(reason),
    }),
  deleteModelPricing: (versionId: string, modelName: string, reason: string) =>
    request<{ deleted: boolean; model_name: string }>(
      `/api/billing/ops/pricing-versions/${enc(versionId)}/models${toQuery({ model_name: modelName })}`,
      { method: 'DELETE', headers: reasonHeaders(reason) },
    ),
  upsertResourcePricing: (versionId: string, payload: { resource_key: string; unit_price_micro: number }, reason: string) =>
    request<{ resource: ResourcePricing }>(`/api/billing/ops/pricing-versions/${enc(versionId)}/resources`, {
      method: 'PUT', json: payload, headers: reasonHeaders(reason),
    }),
  deleteResourcePricing: (versionId: string, resourceKey: string, reason: string) =>
    request<{ deleted: boolean; resource_key: string }>(
      `/api/billing/ops/pricing-versions/${enc(versionId)}/resources${toQuery({ resource_key: resourceKey })}`,
      { method: 'DELETE', headers: reasonHeaders(reason) },
    ),
  listModelOptions: (signal?: AbortSignal) =>
    request<{ items: Array<{ model_name: string }>; sources: string[]; note: string }>(
      '/api/billing/ops/model-options', { signal },
    ),

  // 计费审计（只读）
  listAudit: (filters: { action?: string; page?: number; page_size?: number } = {}, signal?: AbortSignal) =>
    request<BillingAuditListResponse>(`/api/billing/ops/audit${toQuery(filters)}`, { signal }),
}

export { enc as encodeBillingId, reasonHeaders as billingReasonHeaders }
