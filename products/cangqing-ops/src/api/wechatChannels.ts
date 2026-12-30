import { request } from './client'

export type WechatChannelCredentials = {
  app_secret: boolean
  token: boolean
  aes_key: boolean
  updated_at: string
  updated_by: string
}

export type WechatChannel = {
  channel_id: string
  channel_type: string
  name: string
  provider_id: string
  app_id: string
  callback_url: string
  status: 'draft' | 'enabled' | 'disabled' | string
  version: number
  created_by?: string
  updated_by?: string
  created_at?: string
  updated_at?: string
  credentials: WechatChannelCredentials
  available: boolean
  qualification_ready: boolean
  unavailable_reason: string
  changes?: Array<{
    audit_id: string
    operator: string
    action: string
    reason: string
    result: string
    created_at: string
  }>
}

export type WechatChannelMeta = {
  channel_types: string[]
  credential_fields: string[]
  statuses: string[]
  qualification_ready: boolean
  qualification_note: string
  separation_note: string
  callback_path_template: string
}

export type WechatChannelInput = {
  name: string
  provider_id?: string
  app_id: string
  credentials?: { app_secret?: string; token?: string; aes_key?: string }
}

export type WechatChannelTestResult = {
  channel_id: string
  ok: boolean
  scope: string
  checks: Record<string, boolean>
  available: boolean
  unavailable_reason: string
  message: string
  tested_at: string
}

export type WechatChannelStatusSummary = {
  channel_id: string
  status: string
  available: boolean
  qualification_ready: boolean
  unavailable_reason: string
  active_bindings: number
  inbound_total: number
  inbound_by_status: Record<string, number>
  inbound_by_msg_type: Record<string, number>
  last_inbound_at: string
  outbox_by_status: Record<string, number>
  note: string
}

function enc(value: string): string {
  return encodeURIComponent(value)
}

function reasonHeaders(reason: string): HeadersInit {
  return { 'X-Ops-Reason': encodeURIComponent(reason) }
}

export const wechatChannelsApi = {
  meta: (signal?: AbortSignal) =>
    request<WechatChannelMeta>('/api/ops/wechat-channels/meta', { signal }),
  list: (params?: { status?: string; q?: string }, signal?: AbortSignal) => {
    const query = new URLSearchParams()
    if (params?.status) query.set('status', params.status)
    if (params?.q) query.set('q', params.q)
    const suffix = query.toString() ? `?${query.toString()}` : ''
    return request<{ items: WechatChannel[]; total: number }>(`/api/ops/wechat-channels${suffix}`, { signal })
  },
  detail: (channelId: string, signal?: AbortSignal) =>
    request<{ channel: WechatChannel }>(`/api/ops/wechat-channels/${enc(channelId)}`, { signal }),
  create: (payload: WechatChannelInput, reason: string) =>
    request<{ channel: WechatChannel }>('/api/ops/wechat-channels', {
      method: 'POST',
      json: payload,
      headers: reasonHeaders(reason),
    }),
  update: (channelId: string, payload: Partial<WechatChannelInput>, reason: string) =>
    request<{ channel: WechatChannel }>(`/api/ops/wechat-channels/${enc(channelId)}`, {
      method: 'PATCH',
      json: payload,
      headers: reasonHeaders(reason),
    }),
  writeCredentials: (channelId: string, credentials: { app_secret?: string; token?: string; aes_key?: string }, reason: string) =>
    request<{ channel_id: string; credentials: WechatChannelCredentials; version: number }>(
      `/api/ops/wechat-channels/${enc(channelId)}/credentials`,
      { method: 'POST', json: { credentials }, headers: reasonHeaders(reason) },
    ),
  remove: (channelId: string, reason: string) =>
    request<{ detail: string; channel_id: string }>(`/api/ops/wechat-channels/${enc(channelId)}`, {
      method: 'DELETE',
      headers: reasonHeaders(reason),
    }),
  test: (channelId: string, reason: string) =>
    request<WechatChannelTestResult>(`/api/ops/wechat-channels/${enc(channelId)}/test`, {
      method: 'POST',
      headers: reasonHeaders(reason),
    }),
  enable: (channelId: string, reason: string) =>
    request<{ channel: WechatChannel }>(`/api/ops/wechat-channels/${enc(channelId)}/enable`, {
      method: 'POST',
      headers: reasonHeaders(reason),
    }),
  disable: (channelId: string, reason: string) =>
    request<{ channel: WechatChannel }>(`/api/ops/wechat-channels/${enc(channelId)}/disable`, {
      method: 'POST',
      headers: reasonHeaders(reason),
    }),
  statusSummary: (channelId: string, signal?: AbortSignal) =>
    request<WechatChannelStatusSummary>(`/api/ops/wechat-channels/${enc(channelId)}/status-summary`, { signal }),
}
