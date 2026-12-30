/**
 * 运营端统一 API 客户端。
 * - 只依赖 HttpOnly 运营会话 Cookie `cq_ops_session`（credentials: include），前端不存 token；
 * - 错误归一化为 ApiError（status/code/message/raw/retryAfter）；
 * - 写操作自动携带 Idempotency-Key（GET 不带）；
 * - 401 派发 `cq-ops:unauthorized`；`ops_reauth_required` 交给注册的 reauth 处理器重放一次。
 */

export type ApiErrorInit = {
  status: number
  code?: string
  message: string
  raw?: unknown
  retryAfter?: number
}

export class ApiError extends Error {
  readonly status: number
  readonly code?: string
  readonly raw?: unknown
  readonly retryAfter?: number

  constructor(init: ApiErrorInit) {
    super(init.message)
    this.name = 'ApiError'
    this.status = init.status
    this.code = init.code
    this.raw = init.raw
    this.retryAfter = init.retryAfter
  }
}

export type RequestOptions = Omit<RequestInit, 'body'> & {
  /** JSON 请求体（自动设置 Content-Type 并序列化） */
  json?: unknown
  /** 原始请求体（FormData / 文本等），与 json 二选一 */
  body?: BodyInit
  /** 跳过 reauth 拦截（reauth 接口自身使用） */
  skipReauth?: boolean
}

type ReauthHandler = () => Promise<string | null>

let reauthHandler: ReauthHandler | null = null

export function setReauthHandler(handler: ReauthHandler | null): void {
  reauthHandler = handler
}

function errorObjectFromPayload(payload: unknown): Record<string, unknown> | null {
  if (!payload || typeof payload !== 'object') return null
  const record = payload as Record<string, unknown>
  if (record.error && typeof record.error === 'object' && !Array.isArray(record.error)) {
    return record.error as Record<string, unknown>
  }
  return null
}

function messageFromPayload(payload: unknown, fallback: string): string {
  if (typeof payload === 'string' && payload.trim()) return payload
  if (payload && typeof payload === 'object') {
    const record = payload as Record<string, unknown>
    const nested = errorObjectFromPayload(payload)
    if (nested) {
      if (typeof nested.message === 'string' && nested.message) return nested.message
      if (typeof nested.code === 'string' && nested.code) return nested.code
    }
    const detail = record.detail
    if (typeof detail === 'string' && detail) return detail
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0] as Record<string, unknown> | undefined
      if (first && typeof first.msg === 'string' && first.msg) return first.msg
    }
    if (typeof record.message === 'string' && record.message) return record.message
    if (typeof record.code === 'string' && record.code) return record.code
  }
  return fallback
}

function codeFromPayload(payload: unknown): string | undefined {
  const nested = errorObjectFromPayload(payload)
  if (nested && typeof nested.code === 'string' && nested.code) return nested.code
  if (payload && typeof payload === 'object') {
    const code = (payload as Record<string, unknown>).code
    if (typeof code === 'string' && code) return code
  }
  return undefined
}

function createIdempotencyKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const {
    json: jsonBody,
    skipReauth = false,
    headers: inputHeaders,
    method: inputMethod,
    ...rest
  } = options

  const method = (inputMethod ?? 'GET').toUpperCase()
  const headers = new Headers(inputHeaders)

  let body: BodyInit | undefined
  if (jsonBody !== undefined) {
    headers.set('Content-Type', 'application/json')
    body = JSON.stringify(jsonBody)
  } else if (rest.body !== undefined) {
    body = rest.body
    // 透传 rest.body 到 fetch 前移除以免重复
    delete (rest as { body?: BodyInit }).body
  }

  if (method !== 'GET' && method !== 'HEAD' && !(body instanceof FormData)) {
    if (!headers.has('Idempotency-Key')) {
      headers.set('Idempotency-Key', createIdempotencyKey())
    }
  }

  const response = await fetch(path, {
    ...rest,
    method,
    headers,
    body,
    credentials: 'include',
  })

  if (response.status === 204) {
    return undefined as T
  }

  const text = await response.text()
  let payload: unknown = undefined
  if (text) {
    try {
      payload = JSON.parse(text)
    } catch {
      payload = text
    }
  }

  if (!response.ok) {
    const code = codeFromPayload(payload)
    const retryAfterRaw = response.headers.get('Retry-After')
    const retryAfter = retryAfterRaw && !Number.isNaN(Number(retryAfterRaw))
      ? Number(retryAfterRaw)
      : undefined
    const error = new ApiError({
      status: response.status,
      code,
      message: messageFromPayload(payload, `请求失败（HTTP ${response.status}）`),
      raw: payload,
      retryAfter,
    })

    if (response.status === 401 && !path.startsWith('/api/ops/auth/login')) {
      if (typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('cq-ops:unauthorized'))
      }
    }

    if ((code === 'ops_reauth_required' || code === 'KNOWLEDGE_REAUTH_REQUIRED') && !skipReauth && reauthHandler) {
      const reauthToken = await reauthHandler()
      if (reauthToken) {
        headers.set('X-Ops-Reauth', reauthToken)
        return request<T>(path, {
          ...rest,
          method,
          headers,
          body,
          skipReauth: true,
        })
      }
    }

    throw error
  }

  return payload as T
}

export function isBackendUnavailableError(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true
  return error.status === 0 || error.status === 404 || error.status === 501 || error.status === 503
}

export function errorMessage(error: unknown, fallback = '操作失败，请稍后重试'): string {
  if (error instanceof ApiError) return error.message
  if (error instanceof Error) return error.message || fallback
  return fallback
}
