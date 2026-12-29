/** 通用格式化与错误文案处理（M0） */
import { ERROR_TEXT } from '../config/constants';

export function maskPhone(phone?: string | null): string {
  if (!phone) {
    return '';
  }
  const value = String(phone);
  if (value.length < 7) {
    return value;
  }
  return `${value.slice(0, 3)}****${value.slice(-4)}`;
}

export function formatDateTime(input: number | string | Date): string {
  const date = input instanceof Date ? input : new Date(input);
  if (Number.isNaN(date.getTime())) {
    return '';
  }
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return '0 B';
  }
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

export function getErrorMessage(error: unknown, fallback: string = ERROR_TEXT.FEATURE_UNAVAILABLE): string {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  if (typeof error === 'string' && error) {
    return error;
  }
  return fallback;
}

/** 积分 micro → 展示口径（1 积分 = 1,000,000 micro）。 */
export function formatCredits(micro?: number | null): string {
  if (micro === null || micro === undefined || !Number.isFinite(micro)) {
    return '—';
  }
  return (micro / 1000000).toLocaleString('zh-CN', { maximumFractionDigits: 2 } as Intl.NumberFormatOptions);
}

/** 金额分 → 展示口径（默认 CNY）。 */
export function formatCents(cents?: number | null, currency: string = 'CNY'): string {
  if (cents === null || cents === undefined || !Number.isFinite(cents)) {
    return '—';
  }
  const symbol = currency === 'CNY' ? '¥' : `${currency} `;
  return `${symbol}${(cents / 100).toFixed(2)}`;
}

/** 积分输入（积分）→ micro 整数，仅用于向服务端提交业务数量。 */
export function creditsToMicro(value: number): number {
  return Math.round(Number(value || 0) * 1000000);
}
