/**
 * 运营端 O6 模型管理接口（全部 /api/ops/models*）。
 * 凭证/API Key 只写不回显；写操作统一带 X-Ops-Reason（URL 编码）。
 */
import { request } from './client'

export type ModelTemplate = {
  id: string
  name: string
  protocol: string
  base_url: string
  models: string[]
  description: string
  category?: 'cloud' | 'private' | 'custom' | string
}

export type ModelProvider = {
  id: string
  name: string
  template_id: string
  protocol: string
  base_url: string
  api_key_set: boolean
  models: string[]
  disabled_models?: string[]
  default_model: string | null
  enabled: boolean
  is_default: boolean
  created_at?: string | null
  updated_at?: string | null
}

export type ModelProviderInput = {
  name: string
  template_id: string
  base_url: string
  api_key?: string
  models?: string[]
  default_model?: string | null
  enabled?: boolean
}

export type ModelDiscoverResponse = {
  models: string[]
  total: number
}

export type ModelTestResponse = {
  ok: boolean
  models: string[]
  message?: string
}

function reasonHeaders(reason?: string): HeadersInit | undefined {
  if (!reason) return undefined
  return { 'X-Ops-Reason': encodeURIComponent(reason) }
}

function enc(value: string): string {
  return encodeURIComponent(value)
}

export const opsModelsApi = {
  listTemplates: (signal?: AbortSignal) =>
    request<{ items: ModelTemplate[]; total: number }>('/api/ops/models/templates', { signal }),
  listProviders: (signal?: AbortSignal) =>
    request<{ items: ModelProvider[]; total: number }>('/api/ops/models/providers', { signal }),
  discover: (
    payload: { base_url?: string; api_key?: string; provider_id?: string },
    reason?: string,
  ) =>
    request<ModelDiscoverResponse>('/api/ops/models/discover', {
      method: 'POST',
      json: payload,
      headers: reasonHeaders(reason),
    }),
  createProvider: (payload: ModelProviderInput, reason: string) =>
    request<{ provider: ModelProvider }>('/api/ops/models/providers', {
      method: 'POST',
      json: payload,
      headers: reasonHeaders(reason),
    }),
  updateProvider: (id: string, payload: Partial<ModelProviderInput>, reason: string) =>
    request<{ provider: ModelProvider }>(`/api/ops/models/providers/${enc(id)}`, {
      method: 'PATCH',
      json: payload,
      headers: reasonHeaders(reason),
    }),
  deleteProvider: (id: string, reason: string) =>
    request<{ detail: string }>(`/api/ops/models/providers/${enc(id)}`, {
      method: 'DELETE',
      headers: reasonHeaders(reason),
    }),
  refreshProvider: (id: string, reason: string) =>
    request<{ provider_id: string; models: string[] }>(
      `/api/ops/models/providers/${enc(id)}/refresh`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),
  testProvider: (id: string, reason: string) =>
    request<ModelTestResponse>(`/api/ops/models/providers/${enc(id)}/test`, {
      method: 'POST',
      headers: reasonHeaders(reason),
    }),
  setDefaultProvider: (id: string, model: string | null, reason: string) =>
    request<{ provider: ModelProvider }>(`/api/ops/models/providers/${enc(id)}/default`, {
      method: 'POST',
      json: { model },
      headers: reasonHeaders(reason),
    }),
  writeCredentials: (id: string, apiKey: string, reason: string) =>
    request<{ provider: ModelProvider }>(`/api/ops/models/providers/${enc(id)}/credentials`, {
      method: 'POST',
      json: { api_key: apiKey },
      headers: reasonHeaders(reason),
    }),
  listModels: (signal?: AbortSignal) =>
    request<{ items: ModelCatalogItem[]; total: number }>('/api/ops/models', { signal }),
  toggleModel: (providerId: string, model: string, enabled: boolean, reason: string) =>
    request<{
      provider_id: string
      model: string
      model_enabled: boolean
      enabled: boolean
      disabled_models: string[]
      is_default_model: boolean
    }>(`/api/ops/models/${enc(providerId)}/${encodeURIComponent(model)}`, {
      method: 'PATCH',
      json: { enabled },
      headers: reasonHeaders(reason),
    }),
  setModelDefault: (providerId: string, model: string, reason: string) =>
    request<{ provider: ModelProvider }>(
      `/api/ops/models/${enc(providerId)}/${encodeURIComponent(model)}/default`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),
}

export type ModelCatalogItem = {
  provider_id: string
  provider_name: string
  template_id?: string
  model: string
  enabled: boolean
  model_enabled: boolean
  provider_enabled: boolean
  is_default_model: boolean
  provider_is_default: boolean
}
