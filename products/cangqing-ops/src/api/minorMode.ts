/**
 * 运营端 O2 未成年人模式配置结构接口（`/api/ops/minor-mode/*`）。
 * - P-01 未确认前：`available=false`、`rules={}`、仅结构/未开通态；不硬编码规则、不绕过限制；
 * - 写操作（PATCH/POST）仍带 `X-Ops-Reason` 与 `Idempotency-Key`，由后端在 P-01 未确认时 409 拒绝。
 */
import { request } from './client'

export type MinorModePolicy = {
  policy_id: string
  status: string
  rules: Record<string, unknown>
  change_summary: string
  version: number
  p01_confirmed: boolean
  created_by: string
  updated_by: string
  created_at: string
  updated_at: string
  available: boolean
  notice: string
  configurable_fields: string[]
}

export type MinorModeVersion = {
  version_id: string
  version: number
  rules: Record<string, unknown>
  change_summary: string
  published_by: string
  published_at: string
}

export type MinorModeVersionsResponse = {
  empty: boolean
  items: MinorModeVersion[]
  notice: string
}

export type MinorModeWriteOptions = { reason: string; idempotencyKey?: string }

function writeHeaders(options: MinorModeWriteOptions): HeadersInit {
  const headers: Record<string, string> = {
    'X-Ops-Reason': encodeURIComponent(options.reason),
  }
  if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey
  return headers
}

export const minorModeApi = {
  policy: (signal?: AbortSignal) =>
    request<MinorModePolicy>('/api/ops/minor-mode/policy', { signal }),

  versions: (signal?: AbortSignal) =>
    request<MinorModeVersionsResponse>('/api/ops/minor-mode/versions', { signal }),

  patchPolicy: (payload: Record<string, unknown>, options: MinorModeWriteOptions) =>
    request<{ detail?: string; code?: string; policy?: MinorModePolicy }>(
      '/api/ops/minor-mode/policy',
      { method: 'PATCH', json: payload, headers: writeHeaders(options) },
    ),

  publish: (payload: Record<string, unknown>, options: MinorModeWriteOptions) =>
    request<{ detail?: string; code?: string }>('/api/ops/minor-mode/publish', {
      method: 'POST',
      json: payload,
      headers: writeHeaders(options),
    }),
}
