/** 消费端计费自助接口（W4 B5-1/B5-2/B5-3；仅 /api/billing/* 非运营路径，只认登录会话）。 */
import { request } from '../utils/request';

export type BillingMode = 'off' | 'shadow' | 'enforce';

export interface BillingAccountResponse {
  enabled: boolean;
  billing_mode?: BillingMode;
  detail?: string;
  account_status?: string;
  wallet_status?: string;
  available_micro?: number;
  frozen_micro?: number;
  balance_micro?: number;
  lifetime_topup_micro?: number;
  lifetime_consumed_micro?: number;
  lifetime_refund_micro?: number;
  lifetime_compensation_micro?: number;
  status?: string;
  updated_at?: string;
}

export interface BillingBalanceResponse {
  enabled: boolean;
  billing_mode?: BillingMode;
  detail?: string;
  available_micro?: number;
  frozen_micro?: number;
  balance_micro?: number;
  status?: string;
  expiring_soon?: { lot_id: string; remaining_micro: number; expires_at: string } | null;
}

export interface BillingLot {
  lot_id: string;
  source: string;
  granted_micro: number;
  remaining_micro: number;
  frozen_micro: number;
  consumed_micro: number;
  expired_micro: number;
  expires_at: string;
  status: string;
  created_at: string;
}

export interface BillingTransaction {
  tx_id: string;
  type: string;
  amount_micro: number;
  available_delta_micro: number;
  frozen_delta_micro: number;
  balance_after_micro: number;
  frozen_after_micro: number;
  ref_type: string;
  ref_id: string;
  reason: string;
  created_at: string;
}

export interface BillingUsageEvent {
  usage_event_id: string;
  context_id: string;
  event_type: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  reasoning_tokens: number;
  total_tokens: number;
  chargeable: boolean;
  amount_micro: number;
  billing_mode: string;
  error_kind: string;
  created_at: string;
}

export interface BillingRunBill {
  enabled: boolean;
  context_id?: string;
  billing_mode?: string;
  status?: string;
  reserved_micro?: number;
  actual_micro?: number;
  consumed_micro?: number;
  shortfall_micro?: number;
  pricing_version_id?: string;
  created_at?: string;
  settled_at?: string;
  chargeable_events?: number;
  accrued_micro?: number;
  settled_micro?: number;
  unpaid_micro?: number;
  detail?: string;
}

export interface BillingPackage {
  package_id: string;
  code: string;
  version: number;
  name: string;
  type: string;
  description: string;
  price_cents: number;
  currency: string;
  credits_micro: number;
  validity_days: number;
  member_days: number;
  purchase_limit: number;
  purchase_limit_window_days: number;
  benefits: Record<string, unknown>;
  applicable_clients: string[];
  sort_order: number;
  status: string;
}

export interface BillingOrder {
  order_id: string;
  out_trade_no: string;
  client_type: string;
  channel: string;
  package_id: string;
  package_snapshot: Record<string, unknown>;
  amount_cents: number;
  currency: string;
  status: string;
  created_at: string;
  paid_at: string;
  fulfilled_at: string;
  closed_at: string;
  updated_at: string;
}

export interface BillingPayResult {
  status: string;
  order_id: string;
  out_trade_no: string;
  transaction_id: string;
  channel: string;
  amount_cents: number;
  pay_params: Record<string, unknown>;
}

export interface BillingPaymentInfo {
  transaction_id: string;
  order_id: string;
  channel: string;
  amount_cents: number;
  payment_status: string;
  order_status: string;
  fulfilled_at: string;
  created_at: string;
  updated_at: string;
  credit_arrival: string;
}

export interface BillingRefund {
  refund_id: string;
  refund_no: string;
  out_refund_no: string;
  order_id: string;
  amount_cents: number;
  status: string;
  review_status?: string;
  payment_refund_status: string;
  credit_reclaim_status: string;
  credit_reclaim_expected_micro: number;
  credit_reclaim_actual_micro: number;
  credit_reclaim_skipped_micro: number;
  reason: string;
  review_reason?: string;
  reviewed_by: string;
  reviewed_at: string;
  origin?: string;
  expires_at?: string;
  closed_at?: string;
  close_reason?: string;
  channel_error_code?: string;
  channel_error_message?: string;
  credit_reclaim_error?: string;
  created_at: string;
  updated_at: string;
  completed_at: string;
  can_cancel?: boolean;
}

export interface BillingMemberResponse {
  enabled: boolean;
  billing_mode?: string;
  detail?: string;
  is_member?: boolean;
  expires_at?: string;
  package_code?: string;
  auto_renew?: boolean;
  subscriptions?: Array<Record<string, unknown>>;
  packages?: BillingPackage[];
}

export interface BillingCheckinStatus {
  enabled: boolean;
  detail?: string;
  checkin_date?: string;
  checked_in?: boolean;
  reward_micro?: number;
  is_member?: boolean;
}

export interface BillingCheckinRecord {
  checkin_id: string;
  checkin_date: string;
  reward_micro: number;
  is_member: boolean;
  created_at: string;
}

export interface BillingCreateRefundResult {
  status: string;
  refund?: BillingRefund;
  detail?: string;
  code?: string;
  max_refundable_cents?: number;
  estimate_note?: string;
}

export function getBillingAccount(): Promise<BillingAccountResponse> {
  return request<BillingAccountResponse>('/api/billing/account');
}

export function getBillingBalance(): Promise<BillingBalanceResponse> {
  return request<BillingBalanceResponse>('/api/billing/balance');
}

export function getBillingLots(page = 1, pageSize = 20): Promise<{ enabled: boolean; items: BillingLot[]; total: number }> {
  return request(`/api/billing/lots?page=${page}&page_size=${pageSize}`);
}

export function getBillingTransactions(page = 1, pageSize = 20): Promise<{ enabled: boolean; items: BillingTransaction[]; total: number }> {
  return request(`/api/billing/transactions?page=${page}&page_size=${pageSize}`);
}

export function getBillingUsage(page = 1, pageSize = 20): Promise<{ enabled: boolean; items: BillingUsageEvent[]; total: number }> {
  return request(`/api/billing/usage?page=${page}&page_size=${pageSize}`);
}

export function getBillingRunBill(contextId: string): Promise<BillingRunBill> {
  return request<BillingRunBill>(`/api/billing/runs/${encodeURIComponent(contextId)}`);
}

export function getBillingPackages(client: 'web' | 'miniapp' = 'miniapp'): Promise<{ enabled: boolean; billing_mode?: string; items: BillingPackage[] }> {
  return request(`/api/billing/packages?client=${client}`);
}

export function createBillingOrder(packageId: string, clientType: 'web' | 'miniapp' = 'miniapp', channel?: string): Promise<{ status: string; order?: BillingOrder; detail?: string; code?: string }> {
  const data: Record<string, unknown> = { package_id: packageId, client_type: clientType };
  if (channel) {
    data.channel = channel;
  }
  return request('/api/billing/orders', { method: 'POST', data });
}

export function listBillingOrders(page = 1, pageSize = 20, status?: string): Promise<{ enabled: boolean; items: BillingOrder[]; total: number }> {
  const query = status ? `&status=${encodeURIComponent(status)}` : '';
  return request(`/api/billing/orders?page=${page}&page_size=${pageSize}${query}`);
}

export function getBillingOrder(orderId: string): Promise<{ order: BillingOrder; payments: Array<Record<string, unknown>>; refunds: BillingRefund[] }> {
  return request(`/api/billing/orders/${encodeURIComponent(orderId)}`);
}

export function payBillingOrder(orderId: string, channel?: string): Promise<BillingPayResult> {
  return request<BillingPayResult>(`/api/billing/orders/${encodeURIComponent(orderId)}/pay`, {
    method: 'POST',
    data: { channel: channel || '' },
  });
}

export function getBillingPayment(transactionId: string): Promise<BillingPaymentInfo> {
  return request<BillingPaymentInfo>(`/api/billing/payments/${encodeURIComponent(transactionId)}`);
}

export function cancelBillingOrder(orderId: string): Promise<{ status: string; order_id: string }> {
  return request(`/api/billing/orders/${encodeURIComponent(orderId)}/cancel`, { method: 'POST', data: {} });
}

export function sendMockBillingCallback(payload: Record<string, unknown>): Promise<{ code?: string; duplicate?: boolean; fulfilled?: boolean; order_id?: string }> {
  return request('/api/billing/payments/callback/mock', { method: 'POST', data: payload });
}

export function listBillingRefunds(page = 1, pageSize = 20): Promise<{ enabled: boolean; items: BillingRefund[]; total: number }> {
  return request(`/api/billing/refunds?page=${page}&page_size=${pageSize}`);
}

export function createBillingRefund(orderId: string, reason: string): Promise<BillingCreateRefundResult> {
  return request<BillingCreateRefundResult>('/api/billing/refunds', {
    method: 'POST',
    data: { order_id: orderId, reason },
  });
}

export function cancelBillingRefund(refundId: string, reason = ''): Promise<{ status: string; detail?: string; code?: string }> {
  return request(`/api/billing/refunds/${encodeURIComponent(refundId)}/cancel`, {
    method: 'POST',
    data: { reason },
  });
}

export function getBillingMember(): Promise<BillingMemberResponse> {
  return request<BillingMemberResponse>('/api/billing/member');
}

export function getBillingCheckinStatus(): Promise<BillingCheckinStatus> {
  return request<BillingCheckinStatus>('/api/billing/checkin');
}

export function postBillingCheckin(): Promise<{ status?: string; checkin_date?: string; reward_micro?: number; is_member?: boolean; already_checked_in?: boolean; detail?: string }> {
  return request('/api/billing/checkin', { method: 'POST', data: {} });
}

export function listBillingCheckins(page = 1, pageSize = 20): Promise<{ enabled: boolean; items: BillingCheckinRecord[]; total: number }> {
  return request(`/api/billing/checkins?page=${page}&page_size=${pageSize}`);
}
