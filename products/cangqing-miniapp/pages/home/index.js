"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const agent_ui_1 = require("../../config/agent-ui");
const constants_1 = require("../../config/constants");
const auth_1 = require("../../utils/auth");
const theme_1 = require("../../utils/theme");
const format_1 = require("../../utils/format");
const chat_transfer_1 = require("../../utils/chat-transfer");
const chat_1 = require("../../api/chat");
const workspace_1 = require("../../api/workspace");
const notifications_1 = require("../../api/notifications");
const CHAT_PAGE = '/pkg-chat/pages/chat/index';
const SESSIONS_PAGE = '/pkg-chat/pages/sessions/index';
function fileExt(name) {
    const base = name.split('/').pop() || name;
    const index = base.lastIndexOf('.');
    return index > 0 ? base.slice(index + 1).toLowerCase() : '';
}
Page({
    data: {
        themeClass: '',
        creating: false,
        uploading: false,
        recent: [],
        attachments: [],
        popupVisible: false,
        popupAnnouncement: null,
    },
    onLoad() {
        this.applyTheme();
    },
    onShow() {
        this.applyTheme();
        void this.syncLoginAndRecent();
        void this.checkPopupAnnouncement();
    },
    onHide() {
        this._popupCheckedThisShow = false;
    },
    applyTheme() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
    },
    /** 每次进入首页只检查并展示一条未读弹窗公告；无数据/接口不可用时静默不弹。 */
    async checkPopupAnnouncement() {
        if (this._popupCheckedThisShow) {
            return;
        }
        this._popupCheckedThisShow = true;
        try {
            const state = await (0, auth_1.loadAuthState)(false);
            if (state.mode !== 'authenticated' && state.mode !== 'dev') {
                return;
            }
            const item = await (0, notifications_1.getPopupAnnouncement)('miniapp');
            if (!item || !item.announcement_id) {
                return;
            }
            this.setData({
                popupAnnouncement: {
                    announcement_id: item.announcement_id,
                    title: String(item.title || '').trim() || '平台公告',
                    body: String(item.body || ''),
                    level: item.level === 'warning' ? 'warning' : (item.level === 'notice' ? 'notice' : 'info'),
                    publishedLabel: (0, format_1.formatDateTime)(item.published_at || ''),
                },
                popupVisible: true,
            });
        }
        catch (error) {
            // 未就绪/网络异常不弹窗、不写死公告
        }
    },
    async handlePopupClose(event) {
        const announcementId = String(event.detail && event.detail.announcementId || '');
        this.setData({ popupVisible: false });
        if (!announcementId) {
            return;
        }
        try {
            await (0, notifications_1.readAnnouncement)(announcementId, 'miniapp');
        }
        catch (error) {
            wx.showToast({ title: '已读状态同步失败，请稍后重试', icon: 'none' });
        }
    },
    async syncLoginAndRecent() {
        const state = await (0, auth_1.loadAuthState)(false);
        if (state.mode === 'authenticated' || state.mode === 'dev') {
            void this.loadRecent();
        }
        else {
            this.setData({ recent: [] });
        }
    },
    async loadRecent() {
        try {
            const items = await (0, chat_1.listRecentSessions)(3);
            const recent = items.map((item) => ({
                sessionId: item.session.session_id,
                projectId: item.projectId,
                title: String(item.session.title || '').trim() || '未命名对话',
                timeLabel: (0, format_1.formatDateTime)(item.session.updated_at || ''),
            }));
            this.setData({ recent });
        }
        catch (error) {
            this.setData({ recent: [] });
        }
    },
    async handleHistory() {
        if (!(await (0, auth_1.requireLogin)(constants_1.PAGES.HOME))) {
            return;
        }
        wx.navigateTo({ url: SESSIONS_PAGE });
    },
    async handleRecentTap(event) {
        const sessionId = String(event.currentTarget.dataset.sessionId || '');
        const projectId = String(event.currentTarget.dataset.projectId || '');
        if (!sessionId) {
            return;
        }
        if (!(await (0, auth_1.requireLogin)(constants_1.PAGES.HOME))) {
            return;
        }
        wx.navigateTo({
            url: `${CHAT_PAGE}?session_id=${encodeURIComponent(sessionId)}&project_id=${encodeURIComponent(projectId)}`,
        });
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
        if (this.data.creating || this.data.uploading) {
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
        let projectId = '';
        let failed = 0;
        const added = [];
        try {
            projectId = await (0, chat_1.resolveActiveProjectId)();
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
    async handleSend(event) {
        const text = String(event.detail.text || '').trim();
        const level = String(event.detail.level || 'auto');
        if (!text) {
            return;
        }
        if (this.data.creating) {
            return;
        }
        if (!(await (0, auth_1.requireLogin)(constants_1.PAGES.HOME))) {
            return;
        }
        this.setData({ creating: true });
        wx.showLoading({ title: '正在创建对话', mask: true });
        const attachments = this.data.attachments.slice();
        try {
            const projectId = await (0, chat_1.resolveActiveProjectId)();
            const created = await (0, chat_1.createProjectSession)(projectId);
            const sessionId = created.session.session_id;
            const pendingId = (0, chat_transfer_1.putPendingChatInput)({ text, level, attachments });
            this.setData({ attachments: [] });
            wx.navigateTo({
                url: `${CHAT_PAGE}?session_id=${encodeURIComponent(sessionId)}&project_id=${encodeURIComponent(projectId)}&pending_id=${encodeURIComponent(pendingId)}`,
            });
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '创建对话失败，请稍后重试'), icon: 'none' });
        }
        finally {
            wx.hideLoading();
            this.setData({ creating: false });
        }
    },
    _popupCheckedThisShow: false,
});
