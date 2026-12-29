"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const theme_1 = require("../../../utils/theme");
const format_1 = require("../../../utils/format");
const workspace_1 = require("../../../api/workspace");
/** 文本/Markdown 预览页（≤200KB，超限由服务端 400 提示下载） */
Page({
    data: {
        themeClass: '',
        loading: true,
        error: '',
        path: '',
        size: 0,
        text: '',
    },
    onLoad(query) {
        const path = String(query.path || '');
        const projectId = String(query.project_id || '');
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()), path });
        if (!projectId || !path) {
            this.setData({ loading: false, error: '缺少项目或文件参数' });
            return;
        }
        void this.loadText(projectId, path);
    },
    async loadText(projectId, path) {
        this.setData({ loading: true, error: '' });
        try {
            const result = await (0, workspace_1.workspaceFileText)(projectId, path);
            this.setData({ text: result.text || '', size: result.size || 0, loading: false });
        }
        catch (error) {
            this.setData({ loading: false, error: (0, format_1.getErrorMessage)(error, '读取失败（过大文件请下载查看）') });
        }
    },
    handleRetry() {
        const pages = getCurrentPages();
        const current = pages[pages.length - 1];
        const options = current?.options || {};
        const projectId = String(options.project_id || '');
        const path = String(options.path || '');
        if (projectId && path)
            void this.loadText(projectId, path);
    },
    handleBack() {
        const pages = getCurrentPages();
        if (pages.length > 1) {
            wx.navigateBack();
            return;
        }
        wx.reLaunch({ url: '/pages/home/index' });
    },
});
