/** 登录流程内存中转（login_ticket / 待跳转路径；不落 storage、不放 URL）。 */
let pendingLoginTicket = '';
let pendingRedirect = '';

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
