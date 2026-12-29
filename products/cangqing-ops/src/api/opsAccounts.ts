import { request } from './client'
import type { PermissionCatalogResponse } from './types'

export type OpsAccount = {
  account_id: string
  username: string
  display_name: string
  role_id: string
  role_name: string
  status: string
  locked: boolean
  must_change_password: boolean
  password_changed_at?: string | null
  failed_attempts: number
  locked_until?: string | null
  last_login_at?: string | null
  last_login_ip: string
  created_by: string
  created_at: string
  updated_at: string
}

export type OpsRole = {
  role_id: string
  name: string
  description: string
  permissions: string[]
  permission_count: number
  is_builtin: boolean
  account_count: number
  created_at: string
  updated_at: string
}

export type OpsAccountListResponse = {
  items: OpsAccount[]
  total: number
  page: number
  page_size: number
}

export type CreateAccountResponse = {
  detail?: string
  account: OpsAccount
  temporary_password?: string
  temporary_password_issued?: boolean
}

export type ResetPasswordResponse = {
  detail?: string
  account: OpsAccount
  temporary_password: string
  temporary_password_issued?: boolean
}

export type AccountListFilters = {
  username?: string
  display_name?: string
  role_id?: string
  status?: string
  page?: number
  page_size?: number
}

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

/** 运营端 O9 账号与角色管理接口。 */
export const opsAccountsApi = {
  listAccounts: (filters: AccountListFilters = {}, signal?: AbortSignal) =>
    request<OpsAccountListResponse>(`/api/ops/accounts${toQuery(filters)}`, { signal }),

  createAccount: (
    payload: { username: string; display_name: string; role_id: string },
    reason?: string,
  ) =>
    request<CreateAccountResponse>('/api/ops/accounts', {
      method: 'POST',
      json: payload,
      headers: reasonHeaders(reason),
    }),

  updateAccount: (
    accountId: string,
    payload: { display_name?: string; role_id?: string },
    reason?: string,
  ) =>
    request<{ detail?: string; account: OpsAccount; changed?: boolean }>(
      `/api/ops/accounts/${enc(accountId)}`,
      { method: 'PATCH', json: payload, headers: reasonHeaders(reason) },
    ),

  resetPassword: (accountId: string, reason?: string) =>
    request<ResetPasswordResponse>(
      `/api/ops/accounts/${enc(accountId)}/reset-password`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),

  disableAccount: (accountId: string, reason?: string) =>
    request<{ detail?: string; account: OpsAccount; revoked?: number }>(
      `/api/ops/accounts/${enc(accountId)}/disable`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),

  enableAccount: (accountId: string, reason?: string) =>
    request<{ detail?: string; account: OpsAccount }>(
      `/api/ops/accounts/${enc(accountId)}/enable`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),

  unlockAccount: (accountId: string, reason?: string) =>
    request<{ detail?: string; account: OpsAccount }>(
      `/api/ops/accounts/${enc(accountId)}/unlock`,
      { method: 'POST', headers: reasonHeaders(reason) },
    ),

  forceLogout: (accountId: string, reason?: string) =>
    request<{ detail?: string; revoked?: number }>(
      `/api/ops/accounts/${enc(accountId)}/sessions`,
      { method: 'DELETE', headers: reasonHeaders(reason) },
    ),

  listRoles: (signal?: AbortSignal) =>
    request<{ items: OpsRole[] }>('/api/ops/roles', { signal }),

  createRole: (
    payload: { name: string; description: string; permissions: string[] },
    reason?: string,
  ) =>
    request<{ detail?: string; role: OpsRole }>('/api/ops/roles', {
      method: 'POST',
      json: payload,
      headers: reasonHeaders(reason),
    }),

  updateRole: (
    roleId: string,
    payload: { name?: string; description?: string; permissions?: string[] },
    reason?: string,
  ) =>
    request<{ detail?: string; role: OpsRole; affected_accounts?: number; changed?: boolean }>(
      `/api/ops/roles/${enc(roleId)}`,
      { method: 'PATCH', json: payload, headers: reasonHeaders(reason) },
    ),

  deleteRole: (roleId: string, reason?: string) =>
    request<{ detail?: string }>(`/api/ops/roles/${enc(roleId)}`, {
      method: 'DELETE',
      headers: reasonHeaders(reason),
    }),

  permissions: (signal?: AbortSignal) =>
    request<PermissionCatalogResponse>('/api/ops/permissions', { signal }),
}
