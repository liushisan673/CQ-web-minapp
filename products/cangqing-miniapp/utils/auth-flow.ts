/** 登录流程内存中转（login_ticket / 待跳转路径；不落 storage、不放 URL）。 */
let pendingLoginTicket = '';
let pendingRedirect = '';

/** 登录后回跳白名单：仅允许业务页面路径与白名单查询键（不带 Token/手机号/内容）。 */
const SAFE_REDIRECT_PATHS = new Set([
  '/pages/home/index',
  '/pages/mine/index',
  '/pkg-chat/pages/chat/index',
  '/pkg-chat/pages/sessions/index',
  '/pkg-space/pages/projects/index',
  '/pkg-space/pages/project/index',
  '/pkg-space/pages/trash/index',
  '/pkg-mine/pages/account-security/index',
  '/pkg-mine/pages/privacy/index',
  '/pkg-mine/pages/settings/index',
  '/pkg-mine/pages/minor-mode/index',
  '/pkg-mine/pages/delete-account/index',
  '/pkg-more/pages/messages/index',
  '/pkg-more/pages/schedules/index',
]);
const SAFE_REDIRECT_QUERY_KEYS = new Set(['session_id', 'project_id', 'tab']);

export function safeRedirectPath(raw?: string): string {
  const value = String(raw || '').trim();
  if (!value.startsWith('/')) return '';
  const [path, query = ''] = value.split('?', 2);
  if (!SAFE_REDIRECT_PATHS.has(path)) return '';
  if (!query) return path;
  const parts = query.split('&').filter(Boolean);
  for (const part of parts) {
    const key = decodeURIComponent((part.split('=')[0] || '').trim());
    if (!SAFE_REDIRECT_QUERY_KEYS.has(key)) return '';
  }
  return `${path}?${parts.join('&')}`;
}

export function setPendingLoginTicket(ticket: string): void {
  pendingLoginTicket = String(ticket || '');
}

export function takePendingLoginTicket(): string {
  const value = pendingLoginTicket;
  pendingLoginTicket = '';
  return value;
}

export function peekPendingLoginTicket(): string {
  return pendingLoginTicket;
}

export function setAuthRedirect(path: string): void {
  pendingRedirect = String(path || '');
}

export function takeAuthRedirect(): string {
  const value = pendingRedirect;
  pendingRedirect = '';
  return value;
}
