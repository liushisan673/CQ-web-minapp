import { request } from './client'
import type {
  OpsAuthMeResponse,
  OpsLoginResponse,
  OpsSessionInfo,
  ReauthResponse,
} from './types'

/** 运营端独立身份/会话接口（规划 `/api/ops/auth/*`，后端落地前调用将得到未开通错误）。 */
export const opsAuthApi = {
  me: (signal?: AbortSignal) =>
    request<OpsAuthMeResponse>('/api/ops/auth/me', { signal }),

  login: (body: { username: string; password: string; totp?: string }) =>
    request<OpsLoginResponse>('/api/ops/auth/login', {
      method: 'POST',
      json: body,
      skipReauth: true,
    }),

  logout: () =>
    request<{ detail?: string }>('/api/ops/auth/logout', { method: 'POST' }),

  changePassword: (body: { current_password: string; new_password: string }) =>
    request<{ detail?: string }>('/api/ops/auth/password', {
      method: 'POST',
      json: body,
    }),

  reauth: (body: { password: string; totp?: string }) =>
    request<ReauthResponse>('/api/ops/auth/reauth', {
      method: 'POST',
      json: body,
      skipReauth: true,
    }),

  sessions: (signal?: AbortSignal) =>
    request<{ items?: OpsSessionInfo[] } | OpsSessionInfo[]>('/api/ops/auth/sessions', {
      signal,
    }),

  revokeSession: (sessionId: string) =>
    request<{ detail?: string }>(
      `/api/ops/auth/sessions/${encodeURIComponent(sessionId)}`,
      { method: 'DELETE' },
    ),

  revokeOtherSessions: () =>
    request<{ detail?: string }>('/api/ops/auth/sessions/revoke-others', {
      method: 'POST',
    }),

  loginAttempts: (params: { page?: number; page_size?: number } = {}, signal?: AbortSignal) => {
    const search = new URLSearchParams()
    if (params.page) search.set('page', String(params.page))
    if (params.page_size) search.set('page_size', String(params.page_size))
    const suffix = search.toString()
    return request<unknown>(
      `/api/ops/auth/login-attempts${suffix ? `?${suffix}` : ''}`,
      { signal },
    )
  },
}
