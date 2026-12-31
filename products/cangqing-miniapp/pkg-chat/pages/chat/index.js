"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const agent_ui_1 = require("../../../config/agent-ui");
const constants_1 = require("../../../config/constants");
const auth_1 = require("../../../utils/auth");
const format_1 = require("../../../utils/format");
const nav_1 = require("../../../utils/nav");
const request_1 = require("../../../utils/request");
const theme_1 = require("../../../utils/theme");
const chat_transfer_1 = require("../../../utils/chat-transfer");
const chat_1 = require("../../../api/chat");
const workspace_1 = require("../../../api/workspace");
const HOME_PAGE = constants_1.PAGES.HOME;
const CHAT_PAGE = '/pkg-chat/pages/chat/index';
const SESSIONS_PAGE = '/pkg-chat/pages/sessions/index';
const DRAWER_SESSION_LIMIT = 60;
const PROCESS_EVENT_TYPES = new Set([
    'model_call', 'tool_call', 'permission_denied', 'model_thought', 'delegation',
    'human_confirm',
]);
const TEXT_EXTS = new Set([
    'md', 'markdown', 'txt', 'log', 'csv', 'json', 'yaml', 'yml',
    'py', 'ts', 'js', 'html', 'css', 'sql', 'xml', 'svg', 'sh',
]);
const DOC_EXTS = new Set(['pdf', 'doc', 'docx', 'xls', 'xlsx', 'ppt', 'pptx']);
const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif']);
const TOOL_LABELS = {
    read_file: '读取文件',
    'project.read_file': '读取项目文件',
    write_file: '写入文件',
    'project.write_file': '写入项目文件',
    'project.delete_file': '删除项目文件',
    'project.rename_file': '重命名项目文件',
    list_files: '浏览项目文件',
    'project.list_files': '浏览项目文件',
    run_command: '执行处理',
    web_search: '搜索资料',
    search_web: '搜索资料',
    kb_search: '检索学习资料',
    http_request: '调用服务',
    spawn_subagent: '拆解子任务',
};
const HINT_IDLE = '发送后将实时生成回复';
const HINT_SENDING = '运行中发送将插话到当前任务';
let messageSeq = 0;
function newMessageId(prefix = 'msg') {
    messageSeq += 1;
    return `${prefix}-${Date.now()}-${messageSeq}`;
}
function toolLabel(tool) {
    const key = String(tool || '');
    if (!key) {
        return '处理步骤';
    }
    return TOOL_LABELS[key] || `工具调用 · ${key}`;
}
function toolCallKey(data) {
    const callId = String(data.call_id || '');
    if (callId) {
        return callId;
    }
    return `${String(data.tool || '')}:${String(data.args_preview || '')}`;
}
function basename(path) {
    const parts = path.split('/');
    return parts[parts.length - 1] || path;
}
function fileExt(name) {
    const base = name.split('/').pop() || name;
    const index = base.lastIndexOf('.');
    return index > 0 ? base.slice(index + 1).toLowerCase() : '';
}
function toArtifact(raw) {
    if (!raw) {
        return null;
    }
    const path = String(raw.path || raw.name || '').trim();
    if (!path) {
        return null;
    }
    const size = Number(raw.size);
    return {
        path,
        name: basename(path),
        size: Number.isFinite(size) && size > 0 ? size : undefined,
    };
}
function extractAttachments(meta) {
    const raw = meta && meta.attachments;
    if (!Array.isArray(raw)) {
        return [];
    }
    const result = [];
    const seen = new Set();
    for (const entry of raw) {
        let path = '';
        let name = '';
        let size;
        if (typeof entry === 'string') {
            path = entry;
            name = basename(entry);
        }
        else if (entry && typeof entry === 'object') {
            const obj = entry;
            path = String(obj.path || obj.file_path || obj.name || '').trim();
            name = String(obj.name || (path ? basename(path) : '')).trim();
            const rawSize = Number(obj.size);
            if (Number.isFinite(rawSize) && rawSize > 0) {
                size = rawSize;
            }
        }
        if (!path || seen.has(path)) {
            continue;
        }
        seen.add(path);
        result.push({ path, name: name || basename(path), size });
    }
    return result;
}
function auditEventToProcessItem(event) {
    const payload = (event.payload && typeof event.payload === 'object')
        ? event.payload
        : {};
    const id = String(event.event_id || `${event.event_type || 'evt'}:${event.ts || ''}`);
    switch (String(event.event_type || '')) {
        case 'tool_call': {
            const errorText = payload.error ? `失败：${String(payload.error)}` : '';
            const resultPreview = payload.result_preview ? String(payload.result_preview) : '';
            const argsPreview = payload.args_preview ? String(payload.args_preview) : '';
            return {
                id,
                label: toolLabel(payload.tool),
                detail: errorText || resultPreview || argsPreview || '已完成',
            };
        }
        case 'model_call': {
            const turn = Number(payload.turn);
            const errorText = payload.error ? `失败：${String(payload.error)}` : '';
            const preview = payload.reply_preview ? String(payload.reply_preview) : '';
            return {
                id,
                label: `处理步骤${Number.isFinite(turn) && turn > 0 ? ` · 第 ${turn} 轮` : ''}`,
                detail: errorText || preview || '已完成',
            };
        }
        case 'model_thought': {
            const turn = Number(payload.turn);
            return {
                id,
                label: `思考${Number.isFinite(turn) && turn > 0 ? ` · 第 ${turn} 轮` : ''}`,
                detail: String(payload.text || '').slice(0, 400),
            };
        }
        case 'delegation': {
            const status = String(payload.status || '');
            const label = status === 'started'
                ? '正在拆解子任务'
                : status === 'finished' ? '子任务已完成' : '子任务未完成';
            const detail = payload.error
                ? `失败原因：${String(payload.error)}`
                : String(payload.task_preview || '');
            return { id, label, detail };
        }
        case 'permission_denied':
            return {
                id,
                label: '权限拦截',
                detail: payload.tool ? `工具 · ${String(payload.tool)}` : String(payload.args_preview || ''),
            };
        case 'human_confirm': {
            const cancelled = String(payload.decision || '') === 'cancel';
            return {
                id,
                label: `人工确认 · ${cancelled ? '已取消' : '已确认'}`,
                detail: String(payload.answer || payload.question || ''),
            };
        }
        default:
            return null;
    }
}
function mapAuditEvents(events) {
    return events
        .map(auditEventToProcessItem)
        .filter((item) => Boolean(item));
}
/** 历史过程还原：按 round_id 匹配（旧事件按 message_out 时间兜底），只展示裁剪后的步骤摘要。 */
function restoreMessages(items, events) {
    const sorted = events
        .map((event, index) => ({ event, index }))
        .sort((a, b) => {
        const diff = String(a.event.ts || '').localeCompare(String(b.event.ts || ''));
        return diff || a.index - b.index;
    })
        .map((entry) => entry.event);
    const byRound = new Map();
    for (const event of sorted) {
        if (!PROCESS_EVENT_TYPES.has(String(event.event_type || ''))) {
            continue;
        }
        const payload = (event.payload || {});
        const roundId = String(payload.round_id || '');
        if (!roundId) {
            continue;
        }
        const list = byRound.get(roundId) || [];
        list.push(event);
        byRound.set(roundId, list);
    }
    const legacyCompleted = [];
    let current = [];
    for (const event of sorted) {
        const payload = (event.payload || {});
        if (event.event_type === 'message_in' && !payload.steer) {
            current = [];
        }
        if (PROCESS_EVENT_TYPES.has(String(event.event_type || ''))) {
            current.push(event);
        }
        if (event.event_type === 'message_out') {
            legacyCompleted.push({ endedAt: String(event.ts || ''), process: mapAuditEvents(current) });
            current = [];
        }
    }
    const roundFinal = new Map();
    items.forEach((item, index) => {
        if (item.role !== 'assistant') {
            return;
        }
        const roundId = String(item.meta?.round_id || '');
        if (!roundId) {
            return;
        }
        if (!item.meta?.intermediate) {
            roundFinal.set(roundId, index);
        }
        else if (!roundFinal.has(roundId)) {
            roundFinal.set(roundId, index);
        }
    });
    const usedLegacy = new Set();
    return items.map((item, index) => {
        const attachments = extractAttachments(item.meta);
        if (item.role !== 'assistant') {
            return { item, process: [], attachments };
        }
        const roundId = String(item.meta?.round_id || '');
        if (roundId) {
            const finalIndex = roundFinal.get(roundId);
            if (finalIndex === index) {
                const roundEvents = byRound.get(roundId) || [];
                if (roundEvents.length) {
                    return { item, process: mapAuditEvents(roundEvents), attachments };
                }
            }
        }
        if (roundId && byRound.has(roundId)) {
            return { item, process: [], attachments };
        }
        // 旧事件兜底：按 message_out 时间匹配最近一条已完成的助手消息
        const createdAt = String(item.created_at || '');
        if (createdAt && legacyCompleted.length) {
            let matched = -1;
            for (let i = 0; i < legacyCompleted.length; i += 1) {
                if (usedLegacy.has(i) || legacyCompleted[i].endedAt > createdAt) {
                    continue;
                }
                if (matched < 0 || legacyCompleted[i].endedAt > legacyCompleted[matched].endedAt) {
                    matched = i;
                }
            }
            if (matched >= 0) {
                usedLegacy.add(matched);
                return { item, process: legacyCompleted[matched].process, attachments };
            }
        }
        return { item, process: [], attachments };
    });
}
function mapMessages(items, events = []) {
    return restoreMessages(items || [], events).map(({ item, process, attachments }, index) => {
        const meta = (item.meta || {});
        const rawArtifacts = Array.isArray(meta.artifacts)
            ? meta.artifacts
            : [];
        const artifacts = rawArtifacts
            .map((entry) => toArtifact(entry))
            .filter((entry) => Boolean(entry));
        return {
            id: item.id || `history-${index}-${Date.now()}`,
            role: item.role === 'assistant' ? 'assistant' : item.role === 'user' ? 'user' : 'system',
            content: item.content || '',
            process,
            artifacts,
            attachments,
        };
    });
}
function interruptText(interrupt) {
    if (!interrupt) {
        return '该操作需要你的确认后继续';
    }
    const question = interrupt.question || interrupt.message;
    if (question) {
        return String(question);
    }
    if (interrupt.tool) {
        return `工具 ${String(interrupt.tool)} 需要确认后执行`;
    }
    return '该操作需要你的确认后继续';
}
Page({
    data: {
        themeClass: '',
        navMetrics: (0, nav_1.getNavMetrics)(),
        sessionId: '',
        projectId: '',
        sessionTitle: '新对话',
        messages: [],
        loadingMessages: true,
        sessionError: '',
        sending: false,
        uploading: false,
        actionBusy: false,
        attachments: [],
        pendingInterrupt: null,
        scrollTop: 0,
        stageHint: HINT_IDLE,
        drawerOpen: false,
        drawerLoading: false,
        drawerError: '',
        drawerProjects: [],
        drawerSessions: [],
        drawerActiveProject: '',
        drawerTotal: 0,
    },
    onLoad(options) {
        this.applyTheme();
        const sessionId = options.session_id ? decodeURIComponent(options.session_id) : '';
        const projectId = options.project_id ? decodeURIComponent(options.project_id) : '';
        const draft = options.draft ? decodeURIComponent(options.draft) : '';
        const level = options.level ? decodeURIComponent(options.level) : 'auto';
        const pendingId = options.pending_id ? decodeURIComponent(options.pending_id) : '';
        const pending = pendingId ? (0, chat_transfer_1.takePendingChatInput)(pendingId) : null;
        this._draftText = pending ? pending.text : draft;
        this._reasoningLevel = pending ? (pending.level || level) : level;
        this._pendingAttachments = pending ? pending.attachments.slice() : [];
        this.setData({
            sessionId,
            projectId,
        });
        if (!sessionId) {
            this.setData({ loadingMessages: false, sessionError: '缺少会话标识，请返回首页重新发起对话' });
            return;
        }
        void this.bootstrap();
    },
    onShow() {
        this.applyTheme();
        if (this.data.drawerOpen) {
            void this.loadDrawer();
        }
        if (this._sessionSyncReady && !this.data.loadingMessages) {
            void this.syncExternalMessages();
        }
    },
    onUnload() {
        this._streamToken += 1;
        this.clearFlushTimer();
        this.stopSessionSync();
    },
    applyTheme() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
    },
    async bootstrap() {
        await this.loadSession();
        if (this._draftText && !this._draftSent) {
            const draft = this._draftText;
            const attachments = this._pendingAttachments.slice();
            this._draftText = '';
            this._pendingAttachments = [];
            this._draftSent = true;
            await this.sendText(draft, this._reasoningLevel, attachments);
        }
    },
    async handleRetry() {
        this.setData({ loadingMessages: true, sessionError: '' });
        await this.loadSession();
        if (this._draftText && !this._draftSent) {
            const draft = this._draftText;
            const attachments = this._pendingAttachments.slice();
            this._draftText = '';
            this._pendingAttachments = [];
            this._draftSent = true;
            await this.sendText(draft, this._reasoningLevel, attachments);
        }
    },
    async loadSession() {
        this.setData({ loadingMessages: true, sessionError: '' });
        try {
            const [result, events] = await Promise.all([
                (0, chat_1.getSessionMessages)(this.data.sessionId),
                (0, chat_1.listSessionAuditEvents)(this.data.sessionId).catch(() => []),
            ]);
            const projectId = result.project_id || this.data.projectId;
            const items = result.items || [];
            const mapped = mapMessages(items, events);
            this.setData({
                messages: mapped,
                loadingMessages: false,
                projectId,
            }, () => this.scrollToBottom());
            const lastCreatedAt = items.length
                ? String(items[items.length - 1].created_at || '')
                : '';
            this.startSessionSync(projectId, lastCreatedAt);
            if (projectId) {
                void this.loadSessionTitle(projectId);
            }
        }
        catch (error) {
            this.setData({
                loadingMessages: false,
                sessionError: (0, format_1.getErrorMessage)(error, '会话加载失败'),
                messages: [],
            });
        }
    },
    async reloadMessages(options = {}) {
        try {
            const [result, events] = await Promise.all([
                (0, chat_1.getSessionMessages)(this.data.sessionId),
                (0, chat_1.listSessionAuditEvents)(this.data.sessionId).catch(() => []),
            ]);
            const mapped = mapMessages(result.items || [], events);
            const processItems = options.preservedProcess || [];
            const artifacts = options.preservedArtifacts || [];
            if (processItems.length || artifacts.length) {
                for (let index = mapped.length - 1; index >= 0; index -= 1) {
                    const target = mapped[index];
                    if (!target) {
                        continue;
                    }
                    if (target.role === 'assistant') {
                        if (processItems.length && (!target.process || target.process.length === 0)) {
                            target.process = processItems;
                        }
                        if (artifacts.length) {
                            target.artifacts = artifacts;
                        }
                        break;
                    }
                }
            }
            this.setData({ messages: mapped }, () => this.scrollToBottom());
            if (result.project_id && result.project_id !== this.data.projectId) {
                this.setData({ projectId: result.project_id });
            }
        }
        catch (error) {
            // 重载失败保留当前本地消息
        }
    },
    async loadSessionTitle(projectId) {
        try {
            const result = await (0, chat_1.listProjectSessions)(projectId);
            const found = (result.items || []).find((item) => item.session_id === this.data.sessionId);
            if (found && found.title) {
                this.setData({ sessionTitle: found.title });
            }
        }
        catch (error) {
            // 标题获取失败不影响对话
        }
    },
    // 跨端会话同步：订阅当前会话 SSE，另一端写入/更新消息时自动重载历史与标题。
    startSessionSync(projectId, after = '') {
        this.stopSessionSync();
        this._sessionSyncReady = true;
        this._sessionSyncProjectId = projectId || '';
        this._sessionStream = (0, chat_1.subscribeSessionStream)(this.data.sessionId, {
            onMessage: () => this.scheduleExternalSync(400),
        }, after);
    },
    stopSessionSync() {
        this._sessionSyncReady = false;
        if (this._sessionSyncTimer) {
            clearTimeout(this._sessionSyncTimer);
            this._sessionSyncTimer = null;
        }
        if (this._sessionStream) {
            try {
                this._sessionStream.abort();
            }
            catch (error) {
                // 忽略取消异常
            }
            this._sessionStream = null;
        }
    },
    scheduleExternalSync(delay = 400) {
        if (!this._sessionSyncReady || this._sessionSyncTimer) {
            return;
        }
        this._sessionSyncTimer = setTimeout(() => {
            this._sessionSyncTimer = null;
            if (!this._sessionSyncReady) {
                return;
            }
            if (this.data.sending || this.data.actionBusy) {
                this.scheduleExternalSync(800);
                return;
            }
            void this.syncExternalMessages();
        }, delay);
    },
    async syncExternalMessages() {
        if (!this._sessionSyncReady || this.data.sending || this.data.actionBusy) {
            return;
        }
        await this.reloadMessages();
        const pid = this.data.projectId || this._sessionSyncProjectId || '';
        if (pid) {
            await this.loadSessionTitle(pid);
        }
    },
    scrollToBottom() {
        this.setData({ scrollTop: (this.data.scrollTop || 0) + 100000 });
    },
    clearFlushTimer() {
        if (this._flushTimer) {
            clearTimeout(this._flushTimer);
            this._flushTimer = null;
        }
        this._deltaBuffer = '';
    },
    ensureStreamingMessage() {
        if (this._streamingId) {
            return this._streamingId;
        }
        const id = newMessageId('assistant');
        this._streamingId = id;
        this._streamingContent = '';
        const assistant = {
            id,
            role: 'assistant',
            content: '',
            streaming: true,
            process: [],
            artifacts: [],
        };
        this.setData({ messages: [...this.data.messages, assistant] }, () => this.scrollToBottom());
        return id;
    },
    appendDelta(delta) {
        if (!delta) {
            return;
        }
        this.ensureStreamingMessage();
        this._deltaBuffer += delta;
        if (!this._flushTimer) {
            this._flushTimer = setTimeout(() => this.flushDelta(), 60);
        }
    },
    flushDelta() {
        this._flushTimer = null;
        const chunk = this._deltaBuffer;
        this._deltaBuffer = '';
        if (!chunk || !this._streamingId) {
            return;
        }
        this._streamingContent += chunk;
        const index = this.data.messages.findIndex((item) => item.id === this._streamingId);
        if (index < 0) {
            return;
        }
        this.setData({ [`messages[${index}].content`]: this._streamingContent }, () => this.scrollToBottom());
    },
    applyToolEvent(phase, data) {
        const callId = toolCallKey(data);
        if (!callId) {
            return;
        }
        const messageId = this.ensureStreamingMessage();
        const index = this.data.messages.findIndex((item) => item.id === messageId);
        if (index < 0) {
            return;
        }
        const current = (this.data.messages[index].process || []).slice();
        const existingIndex = current.findIndex((item) => item.id === callId);
        const label = toolLabel(data.tool);
        const argsPreview = data.args_preview ? String(data.args_preview) : '';
        if (phase === 'started') {
            const item = {
                id: callId,
                label,
                detail: argsPreview || '执行中…',
            };
            if (existingIndex >= 0) {
                current[existingIndex] = item;
            }
            else {
                current.push(item);
            }
        }
        else {
            const errorText = data.error ? String(data.error) : '';
            const resultPreview = data.result_preview ? String(data.result_preview) : '';
            const item = {
                id: callId,
                label,
                detail: errorText ? `失败：${errorText}` : (resultPreview || argsPreview || '已完成'),
            };
            if (existingIndex >= 0) {
                current[existingIndex] = item;
            }
            else {
                current.push(item);
            }
        }
        this.setData({ [`messages[${index}].process`]: current });
    },
    appendStreamingArtifact(file) {
        const messageId = this.ensureStreamingMessage();
        const index = this.data.messages.findIndex((item) => item.id === messageId);
        if (index < 0) {
            return;
        }
        const artifact = toArtifact(file);
        if (!artifact) {
            return;
        }
        const current = (this.data.messages[index].artifacts || []).slice();
        if (current.some((item) => item.path === artifact.path)) {
            return;
        }
        current.push(artifact);
        this.setData({ [`messages[${index}].artifacts`]: current });
    },
    streamingSnapshot() {
        if (!this._streamingId) {
            return { preservedProcess: [], preservedArtifacts: [] };
        }
        const message = this.data.messages.find((item) => item.id === this._streamingId);
        return {
            preservedProcess: message && message.process ? message.process : [],
            preservedArtifacts: message && message.artifacts ? message.artifacts : [],
        };
    },
    setSendingState(sending) {
        this.setData({
            sending,
            stageHint: sending ? HINT_SENDING : HINT_IDLE,
        });
    },
    clearStreamingState() {
        this.clearFlushTimer();
        this._streamingId = '';
        this._streamingContent = '';
        const hasStreaming = this.data.messages.some((item) => item.streaming);
        if (hasStreaming) {
            this.setData({
                messages: this.data.messages.map((item) => (item.streaming ? { ...item, streaming: false } : item)),
            });
        }
    },
    appendUserMessage(text, attachments = []) {
        const message = {
            id: newMessageId('user'),
            role: 'user',
            content: text,
            process: [],
            artifacts: [],
            attachments,
        };
        this.setData({ messages: [...this.data.messages, message] }, () => this.scrollToBottom());
    },
    appendSystemMessage(text) {
        const message = {
            id: newMessageId('system'),
            role: 'system',
            content: text,
            process: [],
            artifacts: [],
        };
        this.setData({ messages: [...this.data.messages, message] }, () => this.scrollToBottom());
    },
    async sendText(text, level, attachmentsArg) {
        const content = String(text || '').trim();
        if (!content || !this.data.sessionId) {
            return;
        }
        if (!(await (0, auth_1.requireLogin)(constants_1.PAGES.HOME))) {
            return;
        }
        if (this.data.sending) {
            await this.steerText(content);
            return;
        }
        let projectId = this.data.projectId;
        try {
            if (!projectId) {
                projectId = await (0, chat_1.resolveActiveProjectId)();
                this.setData({ projectId });
            }
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '获取工作区失败'), icon: 'none' });
            return;
        }
        const fromComposer = attachmentsArg === undefined;
        const attachments = (attachmentsArg || this.data.attachments).slice();
        this.clearStreamingState();
        this.setData({ pendingInterrupt: null });
        this.appendUserMessage(content, attachments);
        this.setSendingState(true);
        let runId = '';
        try {
            const run = await (0, chat_1.createChatRun)({
                project_id: projectId,
                session_id: this.data.sessionId,
                message: content,
                reasoning_effort: level,
                attachments: attachments.map((item) => item.path),
            });
            if (run.status === 'clarify' || run.status === 'no_match') {
                if (fromComposer) {
                    this.setData({ attachments: [] });
                }
                this.setSendingState(false);
                this.appendSystemMessage(String(run.reply || '请补充说明你的需求后重试。'));
                return;
            }
            runId = String(run.run_id || run.id || '');
            if (!runId) {
                throw new Error('后端未返回运行标识');
            }
            if (fromComposer) {
                this.setData({ attachments: [] });
            }
        }
        catch (error) {
            this.setSendingState(false);
            if (error instanceof request_1.ApiError && error.code === 'quota_exhausted') {
                const tip = '积分不足，本次请求未创建运行任务。请前往积分中心充值或查看明细后重试。';
                wx.showModal({
                    title: '积分不足',
                    content: tip,
                    confirmText: '去充值',
                    cancelText: '稍后再说',
                    success: (res) => {
                        if (res.confirm) {
                            wx.navigateTo({ url: constants_1.PAGES.CREDITS });
                        }
                    },
                });
                this.appendSystemMessage(tip);
                return;
            }
            const detail = (0, format_1.getErrorMessage)(error, '发送失败，请稍后重试');
            wx.showToast({ title: detail, icon: 'none' });
            this.appendSystemMessage(`发送失败：${detail}`);
            return;
        }
        this._runId = runId;
        this.ensureStreamingMessage();
        await this.consumeRun(runId);
    },
    async steerText(text) {
        if (!String(text || '').trim()) {
            return;
        }
        if (!(await (0, auth_1.requireLogin)(constants_1.PAGES.HOME))) {
            return;
        }
        const runId = this._runId;
        if (!runId) {
            await this.sendText(text, this._reasoningLevel);
            return;
        }
        try {
            const result = await (0, chat_1.steerRun)(runId, text);
            if (result.status === 'idle') {
                this._runId = '';
                this.clearStreamingState();
                this.setSendingState(false);
                await this.sendText(text, this._reasoningLevel);
                return;
            }
            this.appendUserMessage(text, []);
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '插话失败，请稍后重试'), icon: 'none' });
        }
    },
    async consumeRun(runId) {
        const token = (this._streamToken || 0) + 1;
        this._streamToken = token;
        this.setSendingState(true);
        this._runId = runId;
        try {
            const result = await (0, chat_1.streamRunEvents)(runId, {
                onDelta: (delta) => {
                    if (this._streamToken !== token) {
                        return;
                    }
                    this.appendDelta(delta);
                },
                onToolEvent: (phase, data) => {
                    if (this._streamToken !== token) {
                        return;
                    }
                    this.applyToolEvent(phase, data);
                },
                onEvent: (type, data) => {
                    if (type === 'artifact_created') {
                        const file = data.file && typeof data.file === 'object'
                            ? data.file
                            : data;
                        this.appendStreamingArtifact(file);
                    }
                },
            });
            if (this._streamToken !== token) {
                return;
            }
            await this.finalizeRun(runId, result);
        }
        catch (error) {
            if (this._streamToken !== token) {
                return;
            }
            this.flushDelta();
            const snapshot = this.streamingSnapshot();
            const detail = (0, format_1.getErrorMessage)(error, '运行失败，请重试');
            wx.showToast({ title: detail, icon: 'none' });
            await this.reloadMessages(snapshot);
            this.appendSystemMessage(`执行失败：${detail}`);
        }
        finally {
            if (this._streamToken === token) {
                this.clearStreamingState();
                this._runId = '';
                this.setSendingState(false);
            }
        }
    },
    async finalizeRun(runId, result) {
        this.flushDelta();
        const snapshot = this.streamingSnapshot();
        if (result.status === 'interrupted') {
            const interrupt = (result.interrupts && result.interrupts[0]) || {};
            const approvalId = String(interrupt.approval_id || '');
            await this.reloadMessages(snapshot);
            this.setData({
                pendingInterrupt: {
                    approvalId,
                    question: interruptText(interrupt),
                    runId,
                },
            });
            return;
        }
        if (result.status === 'cancelled') {
            await this.reloadMessages(snapshot);
            this.setData({
                messages: [
                    ...this.data.messages,
                    {
                        id: newMessageId('notice'),
                        role: 'notice',
                        content: '已停止本轮生成',
                        process: [],
                        artifacts: [],
                    },
                ],
            }, () => this.scrollToBottom());
            return;
        }
        await this.reloadMessages(snapshot);
        if (this.data.projectId) {
            void this.loadSessionTitle(this.data.projectId);
        }
    },
    handleSend(event) {
        if (this.data.sending) {
            void this.steerText(String(event.detail.text || '').trim());
            return;
        }
        void this.sendText(String(event.detail.text || '').trim(), String(event.detail.level || 'auto'));
    },
    handleSteer(event) {
        void this.steerText(String(event.detail.text || '').trim());
    },
    handleStop() {
        const runId = this._runId;
        if (!runId) {
            this.setSendingState(false);
            return;
        }
        (0, chat_1.cancelRun)(runId).catch((error) => {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '停止失败，请稍后重试'), icon: 'none' });
        });
    },
    async handleResume(decision) {
        const pending = this.data.pendingInterrupt;
        if (!pending) {
            return;
        }
        const runId = pending.runId || this._runId;
        if (!runId || !pending.approvalId) {
            wx.showToast({ title: '未找到当前确认信息，请刷新后重试', icon: 'none' });
            return;
        }
        this.setData({ pendingInterrupt: null });
        this.clearStreamingState();
        this.setSendingState(true);
        try {
            await (0, chat_1.resumeRun)(runId, pending.approvalId, decision);
        }
        catch (error) {
            this.setSendingState(false);
            this.setData({ pendingInterrupt: pending });
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '提交确认失败'), icon: 'none' });
            return;
        }
        this.ensureStreamingMessage();
        await this.consumeRun(runId);
    },
    handleApprove() {
        void this.handleResume('approved');
    },
    handleReject() {
        void this.handleResume('rejected');
    },
    handleRemoveAttachment(event) {
        const index = Number(event.detail && event.detail.index);
        if (Number.isNaN(index)) {
            return;
        }
        const attachments = this.data.attachments.slice();
        attachments.splice(index, 1);
        this.setData({ attachments });
    },
    async handleUpload() {
        if (this.data.sending || this.data.uploading || this.data.actionBusy) {
            return;
        }
        if (!(await (0, auth_1.requireLogin)(constants_1.PAGES.HOME))) {
            return;
        }
        const remaining = Math.max(0, agent_ui_1.AGENT_UI_CONFIG.uploadMaxCount - this.data.attachments.length);
        if (remaining === 0) {
            wx.showToast({ title: `最多添加 ${agent_ui_1.AGENT_UI_CONFIG.uploadMaxCount} 个附件`, icon: 'none' });
            return;
        }
        const that = this;
        wx.chooseMessageFile({
            count: remaining,
            type: 'file',
            success(res) {
                const tempFiles = (res.tempFiles || []).filter((item) => item && item.path);
                if (!tempFiles.length) {
                    return;
                }
                void that.uploadAttachments(tempFiles);
            },
        });
    },
    async uploadAttachments(tempFiles) {
        this.setData({ uploading: true });
        wx.showLoading({ title: '正在上传附件', mask: true });
        let projectId = this.data.projectId;
        let failed = 0;
        const added = [];
        try {
            if (!projectId) {
                projectId = await (0, chat_1.resolveActiveProjectId)();
                this.setData({ projectId });
            }
            for (const item of tempFiles) {
                const name = String(item.name || item.path.split('/').pop() || 'file').split('?')[0];
                const ext = fileExt(name);
                if (agent_ui_1.AGENT_UI_CONFIG.uploadAcceptedTypes.length > 0
                    && ext
                    && !agent_ui_1.AGENT_UI_CONFIG.uploadAcceptedTypes.includes(ext)) {
                    failed += 1;
                    wx.showToast({ title: `不支持的附件类型：${name}`, icon: 'none' });
                    continue;
                }
                const size = Number(item.size) || 0;
                if (size > agent_ui_1.AGENT_UI_CONFIG.uploadMaxSizeMb * 1024 * 1024) {
                    failed += 1;
                    wx.showToast({ title: `${name} 超过 ${agent_ui_1.AGENT_UI_CONFIG.uploadMaxSizeMb}MB 限制`, icon: 'none' });
                    continue;
                }
                try {
                    const result = await (0, workspace_1.uploadWorkspaceFile)(projectId, item.path, name);
                    const savedPath = (result.file && result.file.path) || name;
                    added.push({ path: savedPath, name, size });
                }
                catch (error) {
                    failed += 1;
                    wx.showToast({ title: (0, format_1.getErrorMessage)(error, '附件上传失败'), icon: 'none' });
                }
            }
            if (added.length) {
                const existing = this.data.attachments.slice();
                const seen = new Set(existing.map((att) => att.path));
                const merged = existing.concat(added.filter((att) => !seen.has(att.path)));
                this.setData({ attachments: merged.slice(0, agent_ui_1.AGENT_UI_CONFIG.uploadMaxCount) });
                if (failed === 0) {
                    wx.showToast({ title: `已添加 ${added.length} 个附件`, icon: 'none' });
                }
            }
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '工作区不可用，无法上传附件'), icon: 'none' });
        }
        finally {
            wx.hideLoading();
            this.setData({ uploading: false });
        }
    },
    async handleAttachmentTap(event) {
        const path = String(event.currentTarget.dataset.path || '');
        const projectId = this.data.projectId;
        if (!path || !projectId) {
            wx.showToast({ title: '附件路径不可用，无法预览', icon: 'none' });
            return;
        }
        const ext = fileExt(path);
        if (TEXT_EXTS.has(ext)) {
            wx.navigateTo({
                url: `${constants_1.PAGES.SPACE_FILE_PREVIEW}?project_id=${encodeURIComponent(projectId)}&path=${encodeURIComponent(path)}`,
            });
            return;
        }
        if (!IMAGE_EXTS.has(ext) && !DOC_EXTS.has(ext)) {
            wx.showToast({ title: '该附件类型暂不支持预览', icon: 'none' });
            return;
        }
        wx.showLoading({ title: '正在打开附件', mask: true });
        try {
            const tempPath = await (0, workspace_1.downloadWorkspaceFile)(projectId, path);
            if (IMAGE_EXTS.has(ext)) {
                wx.previewImage({ urls: [tempPath] });
                return;
            }
            wx.openDocument({
                filePath: tempPath,
                showMenu: true,
                fail: () => {
                    wx.showToast({ title: '该文档暂不支持在线打开，已下载到本地', icon: 'none' });
                },
            });
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '附件打开失败'), icon: 'none' });
        }
        finally {
            wx.hideLoading();
        }
    },
    async handleRegenerate(event) {
        const messageId = String(event.currentTarget.dataset.id || '');
        if (!messageId || this.data.sending || this.data.actionBusy) {
            return;
        }
        const persisted = this.data.messages.filter((item) => item.role === 'user' || item.role === 'assistant');
        const targetIndex = persisted.findIndex((item) => item.id === messageId);
        if (targetIndex <= 0) {
            return;
        }
        let userIndex = targetIndex - 1;
        while (userIndex >= 0 && persisted[userIndex].role !== 'user') {
            userIndex -= 1;
        }
        if (userIndex < 0) {
            return;
        }
        const userMessage = persisted[userIndex];
        const userText = String(userMessage.content || '').trim();
        if (!userText) {
            return;
        }
        const userAttachments = (userMessage.attachments || []).slice();
        this.setData({ actionBusy: true });
        wx.showLoading({ title: '正在重新生成', mask: true });
        try {
            await (0, chat_1.rewindSession)(this.data.sessionId, userIndex);
            await this.reloadMessages();
            this.setData({ actionBusy: false });
            wx.hideLoading();
            await this.sendText(userText, this._reasoningLevel, userAttachments);
        }
        catch (error) {
            wx.hideLoading();
            this.setData({ actionBusy: false });
            const detail = (0, format_1.getErrorMessage)(error, '重新生成失败，请稍后重试');
            wx.showToast({ title: detail, icon: 'none' });
        }
    },
    handleBack() {
        const pages = getCurrentPages();
        if (pages.length > 1) {
            wx.navigateBack();
            return;
        }
        wx.reLaunch({ url: HOME_PAGE });
    },
    handleHistory() {
        wx.navigateTo({ url: SESSIONS_PAGE });
    },
    handleNewChat() {
        wx.reLaunch({ url: HOME_PAGE });
    },
    // ---- 侧滑抽屉（真实项目/会话数据来自 BFF） ----
    openDrawer() {
        if (this.data.drawerOpen)
            return;
        this.setData({ drawerOpen: true });
        void this.loadDrawer();
    },
    closeDrawer() {
        if (!this.data.drawerOpen)
            return;
        this.setData({ drawerOpen: false });
    },
    noop() { },
    async loadDrawer() {
        if (this.data.drawerLoading)
            return;
        this.setData({ drawerLoading: true, drawerError: '' });
        try {
            const result = await (0, chat_1.listProjects)(false);
            const projects = (result.items || []).filter((item) => item.status !== 'archived');
            const drawerProjects = projects.map((project) => ({
                id: project.id,
                name: project.name || '未命名项目',
            }));
            const groups = await Promise.all(projects.map(async (project) => {
                try {
                    const sessionsRes = await (0, chat_1.listProjectSessions)(project.id);
                    return (sessionsRes.items || []).map((session) => ({
                        sessionId: session.session_id,
                        projectId: project.id,
                        projectName: project.name || '未命名项目',
                        title: String(session.title || '').trim() || '未命名对话',
                        updatedAt: String(session.updated_at || ''),
                        timeLabel: (0, format_1.formatDateTime)(session.updated_at || ''),
                        current: session.session_id === this.data.sessionId,
                    }));
                }
                catch (error) {
                    return [];
                }
            }));
            const sessions = groups
                .reduce((list, group) => list.concat(group), [])
                .sort((a, b) => String(b.updatedAt || '').localeCompare(String(a.updatedAt || '')));
            this._drawerSessionsAll = sessions;
            this.setData({ drawerProjects, drawerLoading: false });
            this.applyDrawerFilter(this.data.drawerActiveProject);
        }
        catch (error) {
            this.setData({
                drawerLoading: false,
                drawerError: (0, format_1.getErrorMessage)(error, '会话列表加载失败'),
            });
        }
    },
    applyDrawerFilter(projectId) {
        const all = this._drawerSessionsAll || [];
        const valid = projectId && this.data.drawerProjects.some((item) => item.id === projectId)
            ? projectId
            : '';
        const visible = valid ? all.filter((item) => item.projectId === valid) : all;
        this.setData({
            drawerActiveProject: valid,
            drawerSessions: visible.slice(0, DRAWER_SESSION_LIMIT),
            drawerTotal: visible.length,
        });
    },
    handleDrawerRetry() {
        void this.loadDrawer();
    },
    handleDrawerProjectTap(event) {
        const projectId = String(event.currentTarget.dataset.id || '');
        this.applyDrawerFilter(projectId);
    },
    handleDrawerSessionTap(event) {
        const sessionId = String(event.currentTarget.dataset.id || '');
        const projectId = String(event.currentTarget.dataset.projectId || '');
        if (!sessionId)
            return;
        this.closeDrawer();
        if (sessionId === this.data.sessionId)
            return;
        const url = `${CHAT_PAGE}?session_id=${encodeURIComponent(sessionId)}&project_id=${encodeURIComponent(projectId)}`;
        wx.redirectTo({
            url,
            fail: () => {
                wx.reLaunch({ url });
            },
        });
    },
    handleDrawerNewChat() {
        this.closeDrawer();
        this.handleNewChat();
    },
    handleDrawerSessionsPage() {
        this.closeDrawer();
        wx.navigateTo({ url: SESSIONS_PAGE });
    },
    handleDrawerSchedules() {
        this.closeDrawer();
        wx.navigateTo({ url: constants_1.PAGES.MORE_SCHEDULES });
    },
    handleDrawerWorkspace() {
        this.closeDrawer();
        wx.navigateTo({ url: constants_1.PAGES.SPACE_PROJECTS });
    },
    handleDrawerMessages() {
        this.closeDrawer();
        wx.navigateTo({ url: constants_1.PAGES.MORE_MESSAGES });
    },
    handleDrawerMine() {
        this.closeDrawer();
        wx.switchTab({ url: constants_1.PAGES.MINE });
    },
    handleTouchStart(event) {
        const touch = (event.touches && event.touches[0]) || null;
        if (!touch)
            return;
        this._touchStartX = touch.clientX;
        this._touchStartY = touch.clientY;
    },
    handleTouchEnd(event) {
        const touch = (event.changedTouches && event.changedTouches[0]) || null;
        if (!touch)
            return;
        const dx = touch.clientX - this._touchStartX;
        const dy = touch.clientY - this._touchStartY;
        if (Math.abs(dy) > Math.abs(dx) * 1.2)
            return;
        if (!this.data.drawerOpen && this._touchStartX <= 28 && dx >= 60) {
            this.openDrawer();
            return;
        }
        if (this.data.drawerOpen && this._touchStartX > 300 && dx <= -60) {
            this.closeDrawer();
        }
    },
    onShareAppMessage() {
        const sessionId = String(this.data.sessionId || '');
        if (!sessionId) {
            return { title: '知题 AI', path: '/pages/home/index' };
        }
        const title = String(this.data.sessionTitle || '知题 AI · 对话').trim().slice(0, 40) || '知题 AI · 对话';
        return {
            title,
            path: `/pkg-chat/pages/chat/index?session_id=${encodeURIComponent(sessionId)}`,
        };
    },
    // 页面私有字段（非渲染数据）
    _drawerSessionsAll: [],
    _touchStartX: 0,
    _touchStartY: 0,
    _draftText: '',
    _draftSent: false,
    _reasoningLevel: 'auto',
    _pendingAttachments: [],
    _runId: '',
    _streamToken: 0,
    _streamingId: '',
    _streamingContent: '',
    _deltaBuffer: '',
    _flushTimer: null,
    _sessionSyncReady: false,
    _sessionSyncProjectId: '',
    _sessionSyncTimer: null,
    _sessionStream: null,
});
