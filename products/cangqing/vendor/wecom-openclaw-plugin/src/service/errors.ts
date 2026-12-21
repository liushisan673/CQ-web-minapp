/**
 * 服务稳定错误码与异常类型。
 * 错误码是对外契约的一部分，只能新增，不能改名。
 */

export type ErrorCode =
  | "UNAUTHENTICATED"
  | "FORBIDDEN_SCOPE"
  | "FORBIDDEN_RESOURCE"
  | "IDENTITY_UNBOUND"
  | "INVALID_REQUEST"
  | "ALIAS_NOT_FOUND"
  | "AMBIGUOUS_ALIAS"
  | "TARGET_UNBOUND"
  | "TARGET_UNREACHABLE"
  | "CROSS_USER_FORBIDDEN"
  | "LOOP_DETECTED"
  | "IDEMPOTENCY_CONFLICT"
  | "CONFIRMATION_REQUIRED"
  | "RATE_LIMITED"
  | "WECOM_DISABLED"
  | "WECOM_SIGNATURE_INVALID"
  | "WECOM_DECRYPT_FAILED"
  | "WECOM_TOKEN_FAILED"
  | "WECOM_API_ERROR"
  | "SUBSCRIPTION_UNAVAILABLE"
  | "SMARTSHEET_UNAVAILABLE"
  | "DOC_UNAVAILABLE"
  | "EMAIL_UNAVAILABLE"
  | "BOT_EMAIL_UNAVAILABLE"
  | "BOT_SCHEDULE_UNAVAILABLE"
  | "BOT_TODO_UNAVAILABLE"
  | "BOT_MEETING_UNAVAILABLE"
  | "BOT_CONTACT_UNAVAILABLE"
  | "SCHEDULE_UNAVAILABLE"
  | "MEETING_UNAVAILABLE"
  | "MEETING_ID_INVALID"
  | "MEETINGROOM_UNAVAILABLE"
  | "TODO_UNAVAILABLE"
  | "APPROVAL_UNAVAILABLE"
  | "CHECKIN_UNAVAILABLE"
  | "REPORT_UNAVAILABLE"
  | "HR_UNAVAILABLE"
  | "KF_UNAVAILABLE"
  | "BOT_UNAVAILABLE"
  | "DIRECTORY_UNAVAILABLE"
  | "CONTACTS_UNAVAILABLE"
  | "SECRET_DECRYPT_FAILED"
  | "INTERNAL_ERROR";

export const ERROR_STATUS: Record<ErrorCode, number> = {
  UNAUTHENTICATED: 401,
  FORBIDDEN_SCOPE: 403,
  FORBIDDEN_RESOURCE: 403,
  IDENTITY_UNBOUND: 403,
  INVALID_REQUEST: 400,
  ALIAS_NOT_FOUND: 400,
  AMBIGUOUS_ALIAS: 409,
  TARGET_UNBOUND: 409,
  TARGET_UNREACHABLE: 409,
  CROSS_USER_FORBIDDEN: 403,
  LOOP_DETECTED: 409,
  IDEMPOTENCY_CONFLICT: 409,
  CONFIRMATION_REQUIRED: 409,
  RATE_LIMITED: 429,
  WECOM_DISABLED: 503,
  WECOM_SIGNATURE_INVALID: 403,
  WECOM_DECRYPT_FAILED: 400,
  WECOM_TOKEN_FAILED: 502,
  WECOM_API_ERROR: 502,
  SUBSCRIPTION_UNAVAILABLE: 502,
  SMARTSHEET_UNAVAILABLE: 503,
  DOC_UNAVAILABLE: 503,
  EMAIL_UNAVAILABLE: 503,
  BOT_EMAIL_UNAVAILABLE: 503,
  BOT_SCHEDULE_UNAVAILABLE: 503,
  BOT_TODO_UNAVAILABLE: 503,
  BOT_MEETING_UNAVAILABLE: 503,
  BOT_CONTACT_UNAVAILABLE: 503,
  SCHEDULE_UNAVAILABLE: 503,
  MEETING_UNAVAILABLE: 503,
  MEETING_ID_INVALID: 400,
  MEETINGROOM_UNAVAILABLE: 503,
  TODO_UNAVAILABLE: 503,
  APPROVAL_UNAVAILABLE: 503,
  CHECKIN_UNAVAILABLE: 503,
  REPORT_UNAVAILABLE: 503,
  HR_UNAVAILABLE: 503,
  KF_UNAVAILABLE: 503,
  BOT_UNAVAILABLE: 503,
  DIRECTORY_UNAVAILABLE: 503,
  CONTACTS_UNAVAILABLE: 503,
  SECRET_DECRYPT_FAILED: 500,
  INTERNAL_ERROR: 500,
};

export class ServiceError extends Error {
  readonly code: ErrorCode;
  readonly status: number;
  readonly details?: unknown;

  constructor(code: ErrorCode, message: string, details?: unknown) {
    super(message);
    this.name = "ServiceError";
    this.code = code;
    this.status = ERROR_STATUS[code];
    this.details = details;
  }
}

export function toServiceError(err: unknown): ServiceError {
  if (err instanceof ServiceError) return err;
  const message = err instanceof Error ? err.message : String(err);
  return new ServiceError("INTERNAL_ERROR", message);
}

/**
 * 把未知异常转成可读文本。
 * SDK 可能以对象 reject（含 errcode/errmsg），直接 String() 会得到 [object Object]。
 */
export function describeError(err: unknown): string {
  if (err instanceof ServiceError) return err.message;
  if (err instanceof Error) return err.message;
  if (typeof err === "string") return err;
  if (err && typeof err === "object") {
    const record = err as Record<string, unknown>;
    const parts: string[] = [];
    for (const key of ["errcode", "errmsg", "code", "reason", "message"]) {
      const value = record[key];
      if (value === undefined || value === null) continue;
      const text = typeof value === "object" ? JSON.stringify(value) : String(value);
      if (text.trim()) parts.push(`${key}=${text}`);
    }
    if (parts.length > 0) return parts.join(" ");
    try {
      return JSON.stringify(err);
    } catch {
      return "[unserializable error]";
    }
  }
  return String(err);
}
