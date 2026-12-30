/**
 * 运营端 O2 用户反馈接口（`/api/ops/feedback*`）。
 * - 读 `ops.feedback.read`，处理 `ops.feedback.manage`；补偿联动另需 `billing.account.adjust`
 *   （实际由后端校验，前端按权限显隐）；
 * - PATCH 携带 `X-Ops-Reason` + `Idempotency-Key`，乐观锁 `version` 冲突返回 409。
 */
import { request } from './client'

export type FeedbackStatus = 'pending' | 'in_progress' | 'resolved' | 'rejected'

export type FeedbackItem = {
  feedback_id: string
  tenant_id: string
  user_id: string
  client_type: string
  category: string
  content: string
  contact_masked: string
  status: FeedbackStatus
  version: number
  assignee_id: string
  handling_note: string
  compensation_tx_id: string
  created_at: string
  updated_at: string
  handled_at: string | null
}

export type FeedbackDetail = FeedbackItem & {
  allowed_transitions: FeedbackStatus[]
}

export type FeedbackListResponse = {
  total: number
  page: number
  page_size: number
  statuses: FeedbackStatus[]
  categories: string[]
  items: FeedbackItem[]
}

export type FeedbackFilters = {
  q?: string
  status?: FeedbackStatus
  category?: string
  client?: string
  created_from?: string
  created_to?: string
  page?: number
  page_size?: number
}

export type FeedbackPatchPayload = {
  version: number
  status?: FeedbackStatus
  handling_note?: string
  compensation_micro?: number
  compensation_reason?: string
}

export type CompensationResult = {
  status: string
  lot_id?: string
  amount_micro?: number
  detail?: string
  [key: string]: unknown
}

export type FeedbackPatchResponse = {
  detail: string
  feedback: FeedbackItem
  compensation: CompensationResult | null
  allowed_transitions: FeedbackStatus[]
  duplicate?: boolean
}

export type FeedbackWriteOptions = { reason: string; idempotencyKey?: string }

function toQuery(filters: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(filters)) {
    if (value === undefined || value === null || value === '') continue
    search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

function writeHeaders(options: FeedbackWriteOptions): HeadersInit {
  const headers: Record<string, string> = {
    'X-Ops-Reason': encodeURIComponent(options.reason),
  }
  if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey
  return headers
}

export const feedbackApi = {
  list: (filters: FeedbackFilters = {}, signal?: AbortSignal) =>
    request<FeedbackListResponse>(`/api/ops/feedback${toQuery(filters)}`, { signal }),

  detail: (feedbackId: string, signal?: AbortSignal) =>
    request<FeedbackDetail>(`/api/ops/feedback/${encodeURIComponent(feedbackId)}`, { signal }),

  patch: (feedbackId: string, payload: FeedbackPatchPayload, options: FeedbackWriteOptions) =>
    request<FeedbackPatchResponse>(`/api/ops/feedback/${encodeURIComponent(feedbackId)}`, {
      method: 'PATCH',
      json: payload,
      headers: writeHeaders(options),
    }),
}
