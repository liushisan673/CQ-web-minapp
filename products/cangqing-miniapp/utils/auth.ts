/**
 * M0 身份守卫（不伪造登录态）：
 * - authenticated=true：真实用户
 * - auth_enabled=false 且未认证：本地开发身份（仅本地开发）
 * - auth_enabled=true 且未认证：待登录阻断态（M4 接入登录）
 * - 请求失败：错误态可重试，不渲染假用户
 */
import { fetchMe } from '../api/auth';
import { AuthMeResponse, UserInfo } from '../api/types';
import { ERROR_TEXT, PAGES, STORAGE_KEYS } from '../config/constants';
import { createStore } from './store';
import { getErrorMessage, maskPhone } from './format';

export type AuthMode = 'loading' | 'authenticated' | 'dev' | 'blocked' | 'error';

export interface AuthState {
  mode: AuthMode;
  userLabel: string;
  userSubLabel: string;
  user: UserInfo | null;
  errorText: string;
}

const INITIAL_STATE: AuthState = {
  mode: 'loading',
  userLabel: '',
  userSubLabel: '',
  user: null,
  errorText: '',
};

export const authStore = createStore<AuthState>(INITIAL_STATE);

let inflight: Promise<AuthState> | null = null;

function resolveUserLabel(user: UserInfo | null): string {
  if (!user) {
    return '已登录用户';
  }
  return user.display_name || user.masked_phone || user.username || maskPhone(user.mobile) || '已登录用户';
}

function resolveUserSubLabel(user: UserInfo | null): string {
  if (!user) {
    return '';
  }
  const parts: string[] = [];
  const phone = user.masked_phone || (user.mobile ? maskPhone(user.mobile) : '');
  if (phone) {
    parts.push(phone);
  }
  if (user.grade_label) {
    parts.push(user.grade_label);
  }
  if (user.wechat_bound) {
    parts.push('已绑定微信');
  }
  if (!parts.length && user.role) {
    parts.push(user.role === 'admin' ? '管理员' : '成员');
  }
  return parts.join(' · ');
}

function mapResponse(me: AuthMeResponse): AuthState {
  // 本地开发关闭认证开关（auth_enabled=false）时统一按 dev 身份处理，
  // 避免把 dev 占位用户当作真实账号触发年级门/账号安全接口。
  if (me.auth_enabled === false) {
    return {
      mode: 'dev',
      userLabel: '本地开发身份',
      userSubLabel: 'member',
      user: null,
      errorText: '',
    };
  }
  if (me.authenticated && me.user) {
    return {
      mode: 'authenticated',
      userLabel: resolveUserLabel(me.user),
      userSubLabel: resolveUserSubLabel(me.user),
      user: me.user,
      errorText: '',
    };
  }
  return {
    mode: 'blocked',
    userLabel: '',
    userSubLabel: ERROR_TEXT.AUTH_BLOCKED,
    user: null,
    errorText: '',
  };
}

export function saveTokens(accessToken: string, refreshToken?: string): void {
  try {
    if (accessToken) {
      wx.setStorageSync(STORAGE_KEYS.ACCESS_TOKEN, accessToken);
    }
    if (refreshToken) {
      wx.setStorageSync(STORAGE_KEYS.REFRESH_TOKEN, refreshToken);
    }
  } catch (error) {
    // 本地存储失败时由后续请求自然失败，不伪造登录态
  }
}

export function clearTokens(): void {
  try {
    wx.removeStorageSync(STORAGE_KEYS.ACCESS_TOKEN);
    wx.removeStorageSync(STORAGE_KEYS.REFRESH_TOKEN);
  } catch (error) {
    // 忽略清理异常
  }
}

export async function ensureLoggedIn(): Promise<boolean> {
  const state = await loadAuthState(true);
  return state.mode === 'authenticated' || state.mode === 'dev';
}

export function goLogin(redirectPath?: string): void {
  const suffix = redirectPath ? `?redirect=${encodeURIComponent(redirectPath)}` : '';
  wx.navigateTo({ url: `${PAGES.LOGIN}${suffix}` });
}

/** 点击需要登录的功能时调用：已登录返回 true；未登录跳转独立登录页并返回 false */
export async function requireLogin(redirectPath?: string): Promise<boolean> {
  if (await ensureLoggedIn()) {
    return true;
  }
  goLogin(redirectPath);
  return false;
}

export function loadAuthState(force = false): Promise<AuthState> {
  const current = authStore.get();
  if (!force && current.mode !== 'loading' && current.mode !== 'error') {
    return Promise.resolve(current);
  }
  if (inflight) {
    return inflight;
  }
  authStore.set({ ...current, mode: 'loading', errorText: '' });
  inflight = fetchMe()
    .then((me) => {
      const next = mapResponse(me);
      authStore.set(next);
      return next;
    })
    .catch((error) => {
      const next: AuthState = {
        mode: 'error',
        userLabel: '',
        userSubLabel: '',
        user: null,
        errorText: getErrorMessage(error, ERROR_TEXT.NETWORK),
      };
      authStore.set(next);
      return next;
    })
    .finally(() => {
      inflight = null;
    });
  return inflight;
}
