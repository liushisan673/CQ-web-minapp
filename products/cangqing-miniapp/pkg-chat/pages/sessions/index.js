"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const constants_1 = require("../../../config/constants");
const theme_1 = require("../../../utils/theme");
const format_1 = require("../../../utils/format");
const chat_1 = require("../../../api/chat");
const CHAT_PAGE = '/pkg-chat/pages/chat/index';
Page({
    data: {
        themeClass: '',
        loading: true,
        error: '',
        items: [],
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.loadSessions();
    },
    async loadSessions() {
        const silent = this.data.items.length > 0;
        if (!silent) {
            this.setData({ loading: true, error: '' });
        }
        try {
            const projects = (await (0, chat_1.listProjects)(false)).items || [];
            const active = projects.filter((item) => item.status !== 'archived');
            const groups = await Promise.all(active.map(async (project) => {
                try {
                    const sessions = (await (0, chat_1.listProjectSessions)(project.id)).items || [];
                    return sessions.map((session) => ({
                        sessionId: session.session_id,
                        projectId: project.id,
                        projectName: project.name || '',
                        title: String(session.title || '').trim() || '未命名对话',
                        timeLabel: (0, format_1.formatDateTime)(session.updated_at || ''),
                    }));
                }
                catch (error) {
                    return [];
                }
            }));
            const items = groups.reduce((list, group) => list.concat(group), []);
            items.sort((a, b) => String(b.timeLabel).localeCompare(String(a.timeLabel)));
            this.setData({ items, loading: false, error: '' });
        }
        catch (error) {
            if (silent)
                return;
            this.setData({ loading: false, error: (0, format_1.getErrorMessage)(error, '历史对话加载失败') });
        }
    },
    handleRetry() {
        void this.loadSessions();
    },
    handleTap(event) {
        const sessionId = String(event.currentTarget.dataset.sessionId || '');
        const projectId = String(event.currentTarget.dataset.projectId || '');
        if (!sessionId) {
            return;
        }
        wx.navigateTo({
            url: `${CHAT_PAGE}?session_id=${encodeURIComponent(sessionId)}&project_id=${encodeURIComponent(projectId)}`,
        });
    },
    handleGoHome() {
        wx.reLaunch({ url: constants_1.PAGES.HOME });
    },
    handleBack() {
        const pages = getCurrentPages();
        if (pages.length > 1) {
            wx.navigateBack();
            return;
        }
        wx.reLaunch({ url: constants_1.PAGES.HOME });
    },
});
