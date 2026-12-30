/**
 * 对话与工作区接口封装（与网页版共用同一套 BFF 契约）：
 * 项目/会话/消息/Run 创建、停止、插话、确认恢复、SSE 事件流与终态校准。
 */
import { ENV_CONFIG } from '../config/env';
import { ERROR_TEXT } from '../config/constants';
import { ApiError, getStoredAccessToken, request } from '../utils/request';
import { createSSEParser, decodeUtf8 } from '../utils/sse';

export interface ProjectInfo {
  id: string;
  name: string;
  description?: string;
  status?: string;
  updated_at?: string;
}

export interface ProjectSession {
  session_id: string;
  title?: string;
  updated_at?: string;
  project_id?: string;
}

export interface SessionMessage {
  id?: string;
  role: 'user' | 'assistant' | 'system' | string;
  content: string;
  created_at?: string;
  meta?: Record<string, unknown>;
}

export interface AuditEvent {
  event_id?: string;
  event_type?: string;
  ts?: string;
  payload?: Record<string, unknown>;
  [key: string]: unknown;
}

/** 历史过程还原所需事件类型（与 Web 端一致，只读取裁剪后的过程摘要） */
export const HISTORY_EVENT_TYPES = [
  'message_in', 'message_out', 'model_call', 'tool_call', 'model_thought',
  'delegation', 'permission_denied', 'human_confirm',
].join(',');

/** 拉取会话审计事件用于历史过程块还原（不展示内部配置/密钥）。 */
export async function listSessionAuditEvents(sessionId: string): Promise<AuditEvent[]> {
  const base = `/api/audit/events?session_id=${encodeURIComponent(sessionId)}`
    + `&event_types=${encodeURIComponent(HISTORY_EVENT_TYPES)}&order=asc&limit=500`;
  const first = await request<{ items?: AuditEvent[]; total?: number }>(base);
  const items = Array.isArray(first.items) ? first.items : [];
  const total = Number(first.total) || items.length;
  if (total <= items.length) {
    return items;
  }
  const pageCount = Math.ceil(total / 500) - 1;
  const pages = await Promise.all(
    Array.from({ length: pageCount }, (_, index) =>
      request<{ items?: AuditEvent[]; total?: number }>(`${base}&offset=${(index + 1) * 500}`)
        .then((res) => (Array.isArray(res.items) ? res.items : []))
        .catch(() => [] as AuditEvent[]),
    ),
  );
  return pages.reduce((all, page) => all.concat(page), items);
}

export interface ChatRunResponse {
  run_id?: string;
  id?: string;
  status?: string;
  code?: string;
  reply?: string;
  [key: string]: unknown;
}

export interface ChatResult {
  status: 'completed' | 'interrupted' | 'cancelled' | 'failed';
  final_text?: string | null;
  cancelled?: boolean;
  interrupts: Array<Record<string, unknown>>;
  meta: Record<string, unknown>;
}

export interface RunStreamHandlers {
  onEvent?: (type: string, data: Record<string, unknown>, id?: string) => void;
  onDelta?: (text: string, turn: number) => void;
  onToolEvent?: (phase: 'started' | 'finished', data: Record<string, unknown>) => void;
}

export interface RunCreateBody {
  project_id: string;
  session_id: string;
  message: string;
  reasoning_effort?: string;
  attachments?: string[];
}

// ------------------------------------------------------------------ 基础查询

export function listProjects(includeArchived = false): Promise<{ items: ProjectInfo[]; total?: number }> {
  const query = includeArchived ? '?include_archived=1' : '';
  return request<{ items: ProjectInfo[]; total?: number }>(`/api/consumer/projects${query}`);
}

export function createProject(
  name: string,
  description = '',
): Promise<{ detail?: string; project: ProjectInfo }> {
  return request<{ detail?: string; project: ProjectInfo }>('/api/consumer/projects', {
    method: 'POST',
    data: { name, description },
  });
}

/** 服务端懒创建默认工作区（T-12：唯一、不可删、可归档恢复）。 */
export function ensureDefaultProject(): Promise<{ project: ProjectInfo }> {
  return request<{ project: ProjectInfo }>('/api/consumer/workspace/default-project');
}

export async function resolveActiveProjectId(): Promise<string> {
  const ensured = await ensureDefaultProject();
  return ensured.project.id;
}

export function listProjectSessions(projectId: string): Promise<{ items: ProjectSession[] }> {
  return request<{ items: ProjectSession[] }>(
    `/api/consumer/projects/${encodeURIComponent(projectId)}/sessions`,
  );
}

export function createProjectSession(projectId: string): Promise<{ detail?: string; session: ProjectSession }> {
  return request<{ detail?: string; session: ProjectSession }>(
    `/api/consumer/projects/${encodeURIComponent(projectId)}/sessions`,
    { method: 'POST', data: {} },
  );
}

export function getSessionMessages(sessionId: string): Promise<{
  session_id: string;
  project_id: string;
  items: SessionMessage[];
}> {
  return request<{ session_id: string; project_id: string; items: SessionMessage[] }>(
    `/api/sessions/${encodeURIComponent(sessionId)}/messages`,
  );
}

export function rewindSession(sessionId: string, keepCount: number): Promise<{ removed?: number; kept?: number }> {
  return request<{ removed?: number; kept?: number }>(
    `/api/sessions/${encodeURIComponent(sessionId)}/rewind`,
    { method: 'POST', data: { keep_count: keepCount } },
  );
}

export interface RecentSessionItem {
  projectId: string;
  projectName: string;
  session: ProjectSession;
}

export async function listRecentSessions(limit = 3): Promise<RecentSessionItem[]> {
  const projects = (await listProjects(false)).items || [];
  const active = projects.filter((item) => item.status !== 'archived');
  const groups = await Promise.all(
    active.map(async (project) => {
      try {
        const sessions = (await listProjectSessions(project.id)).items || [];
        return sessions.map((session) => ({
          projectId: project.id,
          projectName: project.name || '',
          session,
        }));
      } catch (error) {
        return [] as RecentSessionItem[];
      }
    }),
  );
  const all = groups.reduce<RecentSessionItem[]>((list, items) => list.concat(items), []);
  all.sort((a, b) => String(b.session.updated_at || '').localeCompare(String(a.session.updated_at || '')));
  return all.slice(0, limit);
}

// ------------------------------------------------------------------ Run 操作

export function createChatRun(body: RunCreateBody): Promise<ChatRunResponse> {
  const payload: Record<string, unknown> = {
    project_id: body.project_id,
    session_id: body.session_id,
    message: body.message,
  };
  if (body.reasoning_effort && body.reasoning_effort !== 'off') {
    payload.reasoning_effort = body.reasoning_effort;
  }
  if (body.attachments && body.attachments.length) {
    payload.attachments = body.attachments;
  }
  return request<ChatRunResponse>('/api/runs', {
    method: 'POST',
    data: payload,
    timeoutMs: ENV_CONFIG.sseTimeoutMs,
  });
}

export function getRun(runId: string): Promise<{ status?: string; error?: { message?: string } }> {
  return request<{ status?: string; error?: { message?: string } }>(
    `/api/runs/${encodeURIComponent(runId)}`,
  );
}

export function cancelRun(runId: string): Promise<Record<string, unknown>> {
  return request<Record<string, unknown>>(
    `/api/runs/${encodeURIComponent(runId)}/cancel`,
    { method: 'POST', data: { reason: '用户停止生成' } },
  );
}

export function steerRun(runId: string, message: string): Promise<{ status: 'queued' | 'idle'; queued?: number }> {
  return request<{ status: 'queued' | 'idle'; queued?: number }>(
    `/api/runs/${encodeURIComponent(runId)}/steer`,
    { method: 'POST', data: { message } },
  );
}

export function resumeRun(
  runId: string,
  approvalId: string,
  decision: 'approved' | 'rejected',
  input?: Record<string, unknown>,
): Promise<Record<string, unknown>> {
  const payload: Record<string, unknown> = {
    approval_id: approvalId,
    decision,
  };
  if (input) {
    payload.input = input;
  }
  return request<Record<string, unknown>>(
    `/api/runs/${encodeURIComponent(runId)}/resume`,
    { method: 'POST', data: payload },
  );
}

export function runArtifacts(runId: string): Promise<{ items?: Array<Record<string, unknown>> }> {
  return request<{ items?: Array<Record<string, unknown>> }>(
    `/api/runs/${encodeURIComponent(runId)}/artifacts`,
  );
}

// ------------------------------------------------------------------ SSE 事件流

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * 消费 Core Run SSE 事件流（wx.request enableChunked）：
 * - 与网页版相同：按 event/data 帧解析，解析 `model_delta` / `tool_call_*` / `approval_required` / `run_finished` / `error`
 * - 断线或流提前结束时按 Last-Event-ID 重连（次数/退避取自 config/env.ts）
 * - 仍无法恢复时用 GET /api/runs/{id} 校准状态，不把未知状态当成功
 */
export function streamRunEvents(runId: string, handlers: RunStreamHandlers = {}): Promise<ChatResult> {
  const baseUrl = ENV_CONFIG.apiBaseUrl;
  if (!baseUrl) {
    return Promise.reject(new ApiError(ERROR_TEXT.CONFIG, 0, 'config_missing'));
  }
  const encodedRunId = encodeURIComponent(runId);

  return new Promise<ChatResult>((resolve, reject) => {
    let settled = false;
    let attempt = 0;
    let lastEventId = '';
    let finalText = '';
    let lastApprovalId = '';
    const coreArtifacts: Array<Record<string, unknown>> = [];
    let currentTask: WechatMiniprogram.RequestTask | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;

    const clearRetryTimer = () => {
      if (retryTimer) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
    };

    const resolveOnce = (result: ChatResult) => {
      if (settled) {
        return;
      }
      settled = true;
      clearRetryTimer();
      try {
        currentTask?.abort();
      } catch (error) {
        // 终止后忽略取消异常
      }
      resolve(result);
    };

    const rejectOnce = (error: unknown) => {
      if (settled) {
        return;
      }
      settled = true;
      clearRetryTimer();
      try {
        currentTask?.abort();
      } catch (error) {
        // 终止后忽略取消异常
      }
      reject(error instanceof Error ? error : new Error(String(error)));
    };

    const finalReconcile = async (fallbackMessage: string) => {
      try {
        const run = await getRun(runId);
        const status = String(run.status || '');
        if (status === 'waiting_approval') {
          resolveOnce({
            status: 'interrupted',
            final_text: finalText || null,
            interrupts: [{ approval_id: lastApprovalId }],
            meta: { core_run_id: runId },
          });
          return;
        }
        if (status === 'cancelled') {
          resolveOnce({
            status: 'cancelled',
            final_text: null,
            cancelled: true,
            interrupts: [],
            meta: { core_run_id: runId },
          });
          return;
        }
        if (status === 'failed') {
          rejectOnce(new ApiError(run.error?.message || '运行失败，请稍后重试', 500, 'run_failed'));
          return;
        }
        if (status === 'completed') {
          let artifacts: Array<Record<string, unknown>> = [];
          try {
            const result = await runArtifacts(runId);
            artifacts = Array.isArray(result.items) ? result.items : [];
          } catch (error) {
            // 产物元数据缺失不影响消息落库
          }
          resolveOnce({
            status: 'completed',
            final_text: finalText || null,
            interrupts: [],
            meta: { core_run_id: runId, core_artifacts: artifacts },
          });
          return;
        }
        rejectOnce(new Error(fallbackMessage || '连接已断开，请重试'));
      } catch (error) {
        rejectOnce(new Error(fallbackMessage || '连接已断开，请重试'));
      }
    };

    const handleDisconnect = (message: string) => {
      if (settled) {
        return;
      }
      if (attempt >= ENV_CONFIG.sseRetryMax) {
        void finalReconcile(message);
        return;
      }
      attempt += 1;
      const delay = Math.min(4000, ENV_CONFIG.sseRetryBaseDelayMs * Math.pow(2, attempt - 1));
      retryTimer = setTimeout(connect, delay);
    };

    const parseEventPayload = (raw: string): Record<string, unknown> => {
      if (!raw) {
        return {};
      }
      try {
        const parsed: unknown = JSON.parse(raw);
        return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
          ? (parsed as Record<string, unknown>)
          : { value: parsed };
      } catch (error) {
        return {};
      }
    };

    const connect = () => {
      if (settled) {
        return;
      }
      let ended = false;
      const headers: Record<string, string> = {
        Accept: 'text/event-stream',
        'Cache-Control': 'no-cache',
      };
      const token = getStoredAccessToken();
      if (token) {
        headers.Authorization = `Bearer ${token}`;
      }
      if (lastEventId) {
        headers['Last-Event-ID'] = lastEventId;
      }

      const parser = createSSEParser((event) => {
        if (settled) {
          return;
        }
        if (event.id) {
          lastEventId = event.id;
        }
        const envelope = parseEventPayload(event.data);
        const nested = envelope.data;
        const data = nested && typeof nested === 'object' && !Array.isArray(nested)
          ? (nested as Record<string, unknown>)
          : envelope;
        const type = String(envelope.type || event.event || 'message');
        handlers.onEvent?.(type, data, event.id);

        if (type === 'model_delta') {
          const text = data.text ?? data.text_delta;
          if (text) {
            handlers.onDelta?.(String(text), Number(data.turn) || 0);
          }
        } else if (type === 'model_message') {
          const text = data.text ?? data.content;
          if (text) {
            finalText = String(text);
          }
        } else if (type === 'tool_call_started') {
          handlers.onToolEvent?.('started', data);
        } else if (type === 'tool_result') {
          handlers.onToolEvent?.('finished', data);
        } else if (type === 'artifact_created') {
          const file = data.file && typeof data.file === 'object'
            ? (data.file as Record<string, unknown>)
            : data;
          coreArtifacts.push(file);
        } else if (type === 'approval_required') {
          const approvalId = String(data.approval_id || data.interrupt_id || '');
          if (approvalId) {
            lastApprovalId = approvalId;
          }
          const interrupts = Array.isArray(data.interrupts) && data.interrupts.length
            ? (data.interrupts as Array<Record<string, unknown>>)
            : [{ ...data, approval_id: approvalId || lastApprovalId }];
          resolveOnce({
            status: 'interrupted',
            final_text: finalText || null,
            interrupts,
            meta: { core_run_id: runId },
          });
        } else if (type === 'run_finished') {
          const status = String(data.status || 'completed');
          if (status === 'failed') {
            rejectOnce(new ApiError(String(data.message || '运行失败，请稍后重试'), 500, 'run_failed'));
            return;
          }
          const rawMeta = data.meta && typeof data.meta === 'object'
            ? (data.meta as Record<string, unknown>)
            : {};
          const metaArtifacts = Array.isArray(rawMeta.core_artifacts)
            ? (rawMeta.core_artifacts as Array<Record<string, unknown>>)
            : [];
          resolveOnce({
            status: status === 'cancelled' ? 'cancelled' : 'completed',
            final_text: finalText || null,
            cancelled: status === 'cancelled',
            interrupts: [],
            meta: {
              ...rawMeta,
              core_run_id: runId,
              core_artifacts: [...metaArtifacts, ...coreArtifacts],
            },
          });
        } else if (type === 'error') {
          rejectOnce(new ApiError(String(data.message || data.code || '运行失败，请稍后重试'), 500, 'run_failed'));
        }
      });

      currentTask = wx.request({
        url: `${baseUrl.replace(/\/$/, '')}/api/runs/${encodedRunId}/events`,
        method: 'GET',
        header: headers,
        timeout: ENV_CONFIG.sseTimeoutMs,
        enableChunked: true,
        success: (res) => {
          if (settled || ended) {
            return;
          }
          ended = true;
          const statusCode = res.statusCode || 0;
          if (statusCode >= 400) {
            if (statusCode === 401 || statusCode === 404 || statusCode === 409) {
              rejectOnce(new ApiError(`流式连接失败（${statusCode}）`, statusCode, 'stream_failed'));
              return;
            }
            handleDisconnect(`流式连接失败（${statusCode}）`);
            return;
          }
          handleDisconnect('连接提前结束');
        },
        fail: (err) => {
          if (settled || ended) {
            return;
          }
          ended = true;
          handleDisconnect((err && err.errMsg) || '流式连接中断');
        },
      });

      try {
        currentTask.onChunkReceived((res) => {
          if (settled || ended) {
            return;
          }
          parser.feed(decodeUtf8(res.data));
        });
      } catch (error) {
        ended = true;
        handleDisconnect('当前基础库不支持流式接收');
      }
    };

    connect();
  });
}

export interface SessionStreamHandlers {
  onMessage?: (message: SessionMessage) => void;
}

/**
 * 订阅会话消息实时流（SSE）：仅用于跨端同步提示，收到消息后由页面按需重载完整历史。
 * 与运行事件流分离，断线自动重连，页面卸载时调用 abort 释放连接。
 */
export function subscribeSessionStream(
  sessionId: string,
  handlers: SessionStreamHandlers = {},
  after = '',
): { abort: () => void } {
  const baseUrl = ENV_CONFIG.apiBaseUrl;
  if (!baseUrl) {
    return { abort() {} };
  }
  let aborted = false;
  let task: WechatMiniprogram.RequestTask | null = null;
  let retryTimer: ReturnType<typeof setTimeout> | null = null;

  const connect = () => {
    if (aborted) {
      return;
    }
    const header: Record<string, string> = {
      Accept: 'text/event-stream',
      'Cache-Control': 'no-cache',
    };
    const token = getStoredAccessToken();
    if (token) {
      header.Authorization = `Bearer ${token}`;
    }
    let ended = false;
    const finish = () => {
      if (ended || aborted) {
        return;
      }
      ended = true;
      retryTimer = setTimeout(connect, Math.max(ENV_CONFIG.pollIntervalMs, 2000));
    };
    const parser = createSSEParser((event) => {
      if (aborted || ended || event.event !== 'message' || !event.data) {
        return;
      }
      try {
        const item = JSON.parse(event.data) as SessionMessage;
        if (item && item.id) {
          handlers.onMessage?.(item);
        }
      } catch (error) {
        // 忽略无法解析的帧
      }
    });
    const query = after ? `?after=${encodeURIComponent(after)}` : '';
    task = wx.request({
      url: `${baseUrl.replace(/\/$/, '')}/api/sessions/${encodeURIComponent(sessionId)}/stream${query}`,
      method: 'GET',
      header,
      timeout: ENV_CONFIG.sseTimeoutMs,
      enableChunked: true,
      success: (res) => {
        if ((res.statusCode || 0) >= 400) {
          finish();
          return;
        }
        finish();
      },
      fail: () => {
        finish();
      },
    });
    try {
      task.onChunkReceived((res) => {
        if (aborted || ended) {
          return;
        }
        parser.feed(decodeUtf8(res.data));
      });
    } catch (error) {
      finish();
    }
  };

  connect();

  return {
    abort() {
      aborted = true;
      if (retryTimer) {
        clearTimeout(retryTimer);
        retryTimer = null;
      }
      if (task) {
        try {
          task.abort();
        } catch (error) {
          // 忽略取消异常
        }
      }
    },
  };
}

/** 保留导出，避免调用方直接依赖底层 sleep（M1 后续重试/轮询可能复用） */
export { sleep };
