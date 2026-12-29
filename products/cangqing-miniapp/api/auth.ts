/** 身份探测、小程序登录与账号安全接口（M4 / B1 收尾 migration 074） */
import { request } from '../utils/request';
import { AuthMeResponse } from './types';

export interface MiniappLoginPayload {
  /** wx.login 得到的临时登录凭证 */
  code: string;
  /** getPhoneNumber 得到的手机号快速验证 code */
  phone_code?: string;
  /** 仅开发环境：本地未配置微信小程序凭据时用于联调的手机号 */
  dev_phone?: string;
  nickname?: string;
  avatar_url?: string;
}

export interface MiniappLoginResponse {
  access_token?: string;
  refresh_token?: string;
  expires_in?: number;
  tokens?: {
    access_token?: string;
    refresh_token?: string;
  };
  login_ticket?: string;
  need_phone_verification?: boolean;
  detail?: string;
  code?: string;
  is_new_user?: boolean;
  user?: Record<string, unknown>;
}

export interface SendCodeResponse {
  detail?: string;
  ttl_minutes?: number;
  dev_code?: string;
  retry_after?: number;
}

export interface ConsumerProfile {
  user_id: string;
  username: string;
  display_name: string;
  grade: string;
  grade_label: string;
  grade_bound: boolean;
  grade_options: Array<{ value: string; label: string }>;
  updated_at?: string | null;
}

export interface WechatIdentity {
  identity_id: string;
  provider: string;
  provider_type: string;
  nickname: string;
  avatar_url?: string;
  openid_masked: string;
  bound_at: string;
  can_unbind: boolean;
}

export interface AuthSessionInfo {
  id: string;
  source: string;
  user_agent: string;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
  current: boolean;
  client_type?: string;
  session_ids?: string[];
  session_count?: number;
  device_label?: string;
  device_type?: string;
  os_name?: string;
  os_version?: string;
  browser_name?: string;
  browser_version?: string;
}

export function fetchMe(): Promise<AuthMeResponse> {
  return request<AuthMeResponse>('/api/auth/me', { method: 'GET' });
}

export function getWechatLoginCode(): Promise<string> {
  return new Promise((resolve, reject) => {
    wx.login({
      success: (res) => {
        if (res.code) {
          resolve(res.code);
        } else {
          reject(new Error('获取微信登录凭证失败'));
        }
      },
      fail: () => {
        reject(new Error('获取微信登录凭证失败'));
      },
    });
  });
}

/** 小程序微信一键登录/注册（头像 + 微信昵称 + 手机号 → 绑定到统一 user_id，返回 Bearer 令牌） */
export function miniappOneClickLogin(payload: MiniappLoginPayload): Promise<MiniappLoginResponse> {
  return request<MiniappLoginResponse>('/api/auth/miniapp/session', {
    method: 'POST',
    data: {
      code: payload.code,
      ...(payload.phone_code ? { phone_code: payload.phone_code } : {}),
      ...(payload.dev_phone ? { dev_phone: payload.dev_phone } : {}),
      ...(payload.nickname ? { nickname: payload.nickname } : {}),
      ...(payload.avatar_url ? { avatar_url: payload.avatar_url } : {}),
    },
    withAuth: false,
    timeoutMs: 20000,
  });
}

export function miniappPhoneComplete(
  loginTicket: string,
  phone: string,
  code: string,
  purpose: 'login' | 'register' = 'login',
): Promise<MiniappLoginResponse> {
  return request<MiniappLoginResponse>('/api/auth/miniapp/phone/complete', {
    method: 'POST',
    data: { login_ticket: loginTicket, phone, code, purpose },
    withAuth: false,
  });
}

export function miniappPhoneLogin(phone: string, code: string): Promise<MiniappLoginResponse> {
  return request<MiniappLoginResponse>('/api/auth/miniapp/phone/login', {
    method: 'POST',
    data: { phone, code },
    withAuth: false,
  });
}

export function miniappPhoneRegister(
  phone: string,
  code: string,
  displayName?: string,
): Promise<MiniappLoginResponse> {
  return request<MiniappLoginResponse>('/api/auth/miniapp/phone/register', {
    method: 'POST',
    data: { phone, code, ...(displayName ? { display_name: displayName } : {}) },
    withAuth: false,
  });
}

export function sendPhoneCode(
  phone: string,
  purpose: 'register' | 'login' | 'reset_password' | string,
): Promise<SendCodeResponse> {
  return request<SendCodeResponse>('/api/auth/phone/send-code', {
    method: 'POST',
    data: { phone, purpose },
    withAuth: false,
  });
}

export function passwordLogin(phone: string, password: string): Promise<MiniappLoginResponse> {
  return request<MiniappLoginResponse>('/api/auth/password/login', {
    method: 'POST',
    data: { phone, password, client: 'miniapp' },
    withAuth: false,
  });
}

export function passwordReset(phone: string, code: string, newPassword: string): Promise<{ detail: string }> {
  return request<{ detail: string }>('/api/auth/password/reset', {
    method: 'POST',
    data: { phone, code, new_password: newPassword },
    withAuth: false,
  });
}

export function passwordSet(password: string, reauthToken: string): Promise<{ detail: string }> {
  return request<{ detail: string }>('/api/auth/password/set', {
    method: 'POST',
    data: { password, reauth_token: reauthToken },
  });
}

export function reauthSendCode(): Promise<SendCodeResponse> {
  return request<SendCodeResponse>('/api/auth/reauth/send-code', {
    method: 'POST',
    data: {},
  });
}

export function reauthVerify(body: { code?: string; password?: string }): Promise<{ reauth_token: string; expires_in: number }> {
  return request<{ reauth_token: string; expires_in: number }>('/api/auth/reauth/verify', {
    method: 'POST',
    data: body,
  });
}

export function fetchIdentities(): Promise<{ items: WechatIdentity[] }> {
  return request<{ items: WechatIdentity[] }>('/api/auth/identities');
}

export function unbindIdentity(identityId: string, reauthToken: string): Promise<{ detail: string }> {
  return request<{ detail: string }>(
    `/api/auth/identities/${encodeURIComponent(identityId)}`,
    {
      method: 'DELETE',
      data: { reauth_token: reauthToken },
      header: { 'X-Reauth-Token': reauthToken },
    },
  );
}

export function miniappBind(code?: string): Promise<{ detail: string; identity: WechatIdentity }> {
  return request<{ detail: string; identity: WechatIdentity }>('/api/auth/miniapp/bind', {
    method: 'POST',
    data: code ? { code } : {},
  });
}

export function phoneChange(newPhone: string, code: string, reauthToken: string): Promise<{ detail: string; masked_phone: string }> {
  return request<{ detail: string; masked_phone: string }>('/api/auth/phone/change', {
    method: 'POST',
    data: { new_phone: newPhone, code, reauth_token: reauthToken },
  });
}

export function deleteAccountRequest(reauthToken: string): Promise<{
  detail: string;
  deletion_requested_at: string;
  deletion_effective_at: string;
  cooling_off_days: number;
  status: string;
}> {
  return request('/api/auth/account/delete/request', {
    method: 'POST',
    data: { reauth_token: reauthToken },
  });
}

export function deleteAccountWithdraw(): Promise<{ detail: string; status: string }> {
  return request<{ detail: string; status: string }>('/api/auth/account/delete/withdraw', {
    method: 'POST',
    data: {},
  });
}

export function miniappLogout(): Promise<{ detail: string; revoked?: number }> {
  return request<{ detail: string; revoked?: number }>('/api/auth/miniapp/logout', {
    method: 'POST',
    data: {},
  });
}

export function fetchAuthSessions(): Promise<{ items: AuthSessionInfo[] }> {
  return request<{ items: AuthSessionInfo[] }>('/api/auth/sessions');
}

export function revokeAuthSession(sessionId: string): Promise<{ detail: string }> {
  return request<{ detail: string }>(`/api/auth/sessions/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
  });
}

export function revokeOtherSessions(): Promise<{ detail: string; revoked: number }> {
  return request<{ detail: string; revoked: number }>('/api/auth/sessions/revoke-others', {
    method: 'POST',
    data: {},
  });
}

export function fetchConsumerProfile(): Promise<ConsumerProfile> {
  return request<ConsumerProfile>('/api/consumer/profile');
}

export function updateConsumerGrade(grade: string): Promise<{ detail: string; profile: ConsumerProfile }> {
  return request<{ detail: string; profile: ConsumerProfile }>('/api/consumer/profile', {
    method: 'PUT',
    data: { grade },
  });
}
