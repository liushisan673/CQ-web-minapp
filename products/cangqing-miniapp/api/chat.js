"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.HISTORY_EVENT_TYPES = void 0;
exports.listSessionAuditEvents = listSessionAuditEvents;
exports.listProjects = listProjects;
exports.createProject = createProject;
exports.ensureDefaultProject = ensureDefaultProject;
exports.resolveActiveProjectId = resolveActiveProjectId;
exports.listProjectSessions = listProjectSessions;
exports.createProjectSession = createProjectSession;
exports.getSessionMessages = getSessionMessages;
exports.rewindSession = rewindSession;
exports.listRecentSessions = listRecentSessions;
exports.createChatRun = createChatRun;
exports.getRun = getRun;
exports.cancelRun = cancelRun;
exports.steerRun = steerRun;
exports.resumeRun = resumeRun;
exports.runArtifacts = runArtifacts;
exports.streamRunEvents = streamRunEvents;
exports.subscribeSessionStream = subscribeSessionStream;
exports.sleep = sleep;
/**
 * 对话与工作区接口封装（与网页版共用同一套 BFF 契约）：
 * 项目/会话/消息/Run 创建、停止、插话、确认恢复、SSE 事件流与终态校准。
 */
const env_1 = require("../config/env");
const constants_1 = require("../config/constants");
const request_1 = require("../utils/request");
const sse_1 = require("../utils/sse");
/** 历史过程还原所需事件类型（与 Web 端一致，只读取裁剪后的过程摘要） */
exports.HISTORY_EVENT_TYPES = [
    'message_in', 'message_out', 'model_call', 'tool_call', 'model_thought',
    'delegation', 'permission_denied', 'human_confirm',
].join(',');
/** 拉取会话审计事件用于历史过程块还原（不展示内部配置/密钥）。 */
async function listSessionAuditEvents(sessionId) {
    const base = `/api/audit/events?session_id=${encodeURIComponent(sessionId)}`
        + `&event_types=${encodeURIComponent(exports.HISTORY_EVENT_TYPES)}&order=asc&limit=500`;
    const first = await (0, request_1.request)(base);
    const items = Array.isArray(first.items) ? first.items : [];
    const total = Number(first.total) || items.length;
    if (total <= items.length) {
        return items;
    }
    const pageCount = Math.ceil(total / 500) - 1;
    const pages = await Promise.all(Array.from({ length: pageCount }, (_, index) => (0, request_1.request)(`${base}&offset=${(index + 1) * 500}`)
        .then((res) => (Array.isArray(res.items) ? res.items : []))
        .catch(() => [])));
    return pages.reduce((all, page) => all.concat(page), items);
}
// ------------------------------------------------------------------ 基础查询
function listProjects(includeArchived = false) {
    const query = includeArchived ? '?include_archived=1' : '';
    return (0, request_1.request)(`/api/consumer/projects${query}`);
}
function createProject(name, description = '') {
    return (0, request_1.request)('/api/consumer/projects', {
        method: 'POST',
        data: { name, description },
    });
}
/** 服务端懒创建默认工作区（T-12：唯一、不可删、可归档恢复）。 */
function ensureDefaultProject() {
    return (0, request_1.request)('/api/consumer/workspace/default-project');
}
async function resolveActiveProjectId() {
    const ensured = await ensureDefaultProject();
    return ensured.project.id;
}
function listProjectSessions(projectId) {
    return (0, request_1.request)(`/api/consumer/projects/${encodeURIComponent(projectId)}/sessions`);
}
function createProjectSession(projectId) {
    return (0, request_1.request)(`/api/consumer/projects/${encodeURIComponent(projectId)}/sessions`, { method: 'POST', data: {} });
}
function getSessionMessages(sessionId) {
    return (0, request_1.request)(`/api/sessions/${encodeURIComponent(sessionId)}/messages`);
}
function rewindSession(sessionId, keepCount) {
    return (0, request_1.request)(`/api/sessions/${encodeURIComponent(sessionId)}/rewind`, { method: 'POST', data: { keep_count: keepCount } });
}
async function listRecentSessions(limit = 3) {
    const projects = (await listProjects(false)).items || [];
    const active = projects.filter((item) => item.status !== 'archived');
    const groups = await Promise.all(active.map(async (project) => {
        try {
            const sessions = (await listProjectSessions(project.id)).items || [];
            return sessions.map((session) => ({
                projectId: project.id,
                projectName: project.name || '',
                session,
            }));
        }
        catch (error) {
            return [];
        }
    }));
    const all = groups.reduce((list, items) => list.concat(items), []);
    all.sort((a, b) => String(b.session.updated_at || '').localeCompare(String(a.session.updated_at || '')));
    return all.slice(0, limit);
}
// ------------------------------------------------------------------ Run 操作
function createChatRun(body) {
    const payload = {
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
    return (0, request_1.request)('/api/runs', {
        method: 'POST',
        data: payload,
        timeoutMs: env_1.ENV_CONFIG.sseTimeoutMs,
    });
}
function getRun(runId) {
    return (0, request_1.request)(`/api/runs/${encodeURIComponent(runId)}`);
}
function cancelRun(runId) {
    return (0, request_1.request)(`/api/runs/${encodeURIComponent(runId)}/cancel`, { method: 'POST', data: { reason: '用户停止生成' } });
}
function steerRun(runId, message) {
    return (0, request_1.request)(`/api/runs/${encodeURIComponent(runId)}/steer`, { method: 'POST', data: { message } });
}
function resumeRun(runId, approvalId, decision, input) {
    const payload = {
        approval_id: approvalId,
        decision,
    };
    if (input) {
        payload.input = input;
    }
    return (0, request_1.request)(`/api/runs/${encodeURIComponent(runId)}/resume`, { method: 'POST', data: payload });
}
function runArtifacts(runId) {
    return (0, request_1.request)(`/api/runs/${encodeURIComponent(runId)}/artifacts`);
}
// ------------------------------------------------------------------ SSE 事件流
function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}
/**
 * 消费 Core Run SSE 事件流（wx.request enableChunked）：
 * - 与网页版相同：按 event/data 帧解析，解析 `model_delta` / `tool_call_*` / `approval_required` / `run_finished` / `error`
 * - 断线或流提前结束时按 Last-Event-ID 重连（次数/退避取自 config/env.ts）
 * - 仍无法恢复时用 GET /api/runs/{id} 校准状态，不把未知状态当成功
 */
function streamRunEvents(runId, handlers = {}) {
    const baseUrl = env_1.ENV_CONFIG.apiBaseUrl;
    if (!baseUrl) {
        return Promise.reject(new request_1.ApiError(constants_1.ERROR_TEXT.CONFIG, 0, 'config_missing'));
    }
    const encodedRunId = encodeURIComponent(runId);
    return new Promise((resolve, reject) => {
        let settled = false;
        let attempt = 0;
        let lastEventId = '';
        let finalText = '';
        let lastApprovalId = '';
        const coreArtifacts = [];
        let currentTask = null;
        let retryTimer = null;
        const clearRetryTimer = () => {
            if (retryTimer) {
                clearTimeout(retryTimer);
                retryTimer = null;
            }
        };
        const resolveOnce = (result) => {
            if (settled) {
                return;
            }
            settled = true;
            clearRetryTimer();
            try {
                currentTask?.abort();
            }
            catch (error) {
                // 终止后忽略取消异常
            }
            resolve(result);
        };
        const rejectOnce = (error) => {
            if (settled) {
                return;
            }
            settled = true;
            clearRetryTimer();
            try {
                currentTask?.abort();
            }
            catch (error) {
                // 终止后忽略取消异常
            }
            reject(error instanceof Error ? error : new Error(String(error)));
        };
        const finalReconcile = async (fallbackMessage) => {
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
                    rejectOnce(new request_1.ApiError(run.error?.message || '运行失败，请稍后重试', 500, 'run_failed'));
                    return;
                }
                if (status === 'completed') {
                    let artifacts = [];
                    try {
                        const result = await runArtifacts(runId);
                        artifacts = Array.isArray(result.items) ? result.items : [];
                    }
                    catch (error) {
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
            }
            catch (error) {
                rejectOnce(new Error(fallbackMessage || '连接已断开，请重试'));
            }
        };
        const handleDisconnect = (message) => {
            if (settled) {
                return;
            }
            if (attempt >= env_1.ENV_CONFIG.sseRetryMax) {
                void finalReconcile(message);
                return;
            }
            attempt += 1;
            const delay = Math.min(4000, env_1.ENV_CONFIG.sseRetryBaseDelayMs * Math.pow(2, attempt - 1));
            retryTimer = setTimeout(connect, delay);
        };
        const parseEventPayload = (raw) => {
            if (!raw) {
                return {};
            }
            try {
                const parsed = JSON.parse(raw);
                return parsed && typeof parsed === 'object' && !Array.isArray(parsed)
                    ? parsed
                    : { value: parsed };
            }
            catch (error) {
                return {};
            }
        };
        const connect = () => {
            if (settled) {
                return;
            }
            let ended = false;
            const headers = {
                Accept: 'text/event-stream',
                'Cache-Control': 'no-cache',
            };
            const token = (0, request_1.getStoredAccessToken)();
            if (token) {
                headers.Authorization = `Bearer ${token}`;
            }
            if (lastEventId) {
                headers['Last-Event-ID'] = lastEventId;
            }
            const parser = (0, sse_1.createSSEParser)((event) => {
                if (settled) {
                    return;
                }
                if (event.id) {
                    lastEventId = event.id;
                }
                const envelope = parseEventPayload(event.data);
                const nested = envelope.data;
                const data = nested && typeof nested === 'object' && !Array.isArray(nested)
                    ? nested
                    : envelope;
                const type = String(envelope.type || event.event || 'message');
                handlers.onEvent?.(type, data, event.id);
                if (type === 'model_delta') {
                    const text = data.text ?? data.text_delta;
                    if (text) {
                        handlers.onDelta?.(String(text), Number(data.turn) || 0);
                    }
                }
                else if (type === 'model_message') {
                    const text = data.text ?? data.content;
                    if (text) {
                        finalText = String(text);
                    }
                }
                else if (type === 'tool_call_started') {
                    handlers.onToolEvent?.('started', data);
                }
                else if (type === 'tool_result') {
                    handlers.onToolEvent?.('finished', data);
                }
                else if (type === 'artifact_created') {
                    const file = data.file && typeof data.file === 'object'
                        ? data.file
                        : data;
                    coreArtifacts.push(file);
                }
                else if (type === 'approval_required') {
                    const approvalId = String(data.approval_id || data.interrupt_id || '');
                    if (approvalId) {
                        lastApprovalId = approvalId;
                    }
                    const interrupts = Array.isArray(data.interrupts) && data.interrupts.length
                        ? data.interrupts
                        : [{ ...data, approval_id: approvalId || lastApprovalId }];
                    resolveOnce({
                        status: 'interrupted',
                        final_text: finalText || null,
                        interrupts,
                        meta: { core_run_id: runId },
                    });
                }
                else if (type === 'run_finished') {
                    const status = String(data.status || 'completed');
                    if (status === 'failed') {
                        rejectOnce(new request_1.ApiError(String(data.message || '运行失败，请稍后重试'), 500, 'run_failed'));
                        return;
                    }
                    const rawMeta = data.meta && typeof data.meta === 'object'
                        ? data.meta
                        : {};
                    const metaArtifacts = Array.isArray(rawMeta.core_artifacts)
                        ? rawMeta.core_artifacts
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
                }
                else if (type === 'error') {
                    rejectOnce(new request_1.ApiError(String(data.message || data.code || '运行失败，请稍后重试'), 500, 'run_failed'));
                }
            });
            currentTask = wx.request({
                url: `${baseUrl.replace(/\/$/, '')}/api/runs/${encodedRunId}/events`,
                method: 'GET',
                header: headers,
                timeout: env_1.ENV_CONFIG.sseTimeoutMs,
                enableChunked: true,
                success: (res) => {
                    if (settled || ended) {
                        return;
                    }
                    ended = true;
                    const statusCode = res.statusCode || 0;
                    if (statusCode >= 400) {
                        if (statusCode === 401 || statusCode === 404 || statusCode === 409) {
                            rejectOnce(new request_1.ApiError(`流式连接失败（${statusCode}）`, statusCode, 'stream_failed'));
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
                    parser.feed((0, sse_1.decodeUtf8)(res.data));
                });
            }
            catch (error) {
                ended = true;
                handleDisconnect('当前基础库不支持流式接收');
            }
        };
        connect();
    });
}
/**
 * 订阅会话消息实时流（SSE）：仅用于跨端同步提示，收到消息后由页面按需重载完整历史。
 * 与运行事件流分离，断线自动重连，页面卸载时调用 abort 释放连接。
 */
function subscribeSessionStream(sessionId, handlers = {}, after = '') {
    const baseUrl = env_1.ENV_CONFIG.apiBaseUrl;
    if (!baseUrl) {
        return { abort() { } };
    }
    let aborted = false;
    let task = null;
    let retryTimer = null;
    const connect = () => {
        if (aborted) {
            return;
        }
        const header = {
            Accept: 'text/event-stream',
            'Cache-Control': 'no-cache',
        };
        const token = (0, request_1.getStoredAccessToken)();
        if (token) {
            header.Authorization = `Bearer ${token}`;
        }
        let ended = false;
        const finish = () => {
            if (ended || aborted) {
                return;
            }
            ended = true;
            retryTimer = setTimeout(connect, Math.max(env_1.ENV_CONFIG.pollIntervalMs, 2000));
        };
        const parser = (0, sse_1.createSSEParser)((event) => {
            if (aborted || ended || event.event !== 'message' || !event.data) {
                return;
            }
            try {
                const item = JSON.parse(event.data);
                if (item && item.id) {
                    handlers.onMessage?.(item);
                }
            }
            catch (error) {
                // 忽略无法解析的帧
            }
        });
        const query = after ? `?after=${encodeURIComponent(after)}` : '';
        task = wx.request({
            url: `${baseUrl.replace(/\/$/, '')}/api/sessions/${encodeURIComponent(sessionId)}/stream${query}`,
            method: 'GET',
            header,
            timeout: env_1.ENV_CONFIG.sseTimeoutMs,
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
                parser.feed((0, sse_1.decodeUtf8)(res.data));
            });
        }
        catch (error) {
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
                }
                catch (error) {
                    // 忽略取消异常
                }
            }
        },
    };
}
