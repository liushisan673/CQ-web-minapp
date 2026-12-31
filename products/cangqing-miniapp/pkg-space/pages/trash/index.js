"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const constants_1 = require("../../../config/constants");
const theme_1 = require("../../../utils/theme");
const nav_1 = require("../../../utils/nav");
const format_1 = require("../../../utils/format");
const workspace_1 = require("../../../api/workspace");
const TYPE_LABELS = {
    project: '项目',
    session: '对话',
    file: '文件',
};
function remainingLabel(seconds) {
    if (!Number.isFinite(seconds) || seconds <= 0)
        return '即将清理';
    const days = Math.floor(seconds / 86400);
    const hours = Math.floor((seconds % 86400) / 3600);
    if (days > 0)
        return `${days} 天 ${hours} 小时`;
    return `${hours} 小时 ${Math.floor((seconds % 3600) / 60)} 分钟`;
}
/** 回收站（M3，对齐网页版 P2）：保留期内可恢复到原位置；到期由后端清理消费端数据。 */
Page({
    data: {
        themeClass: '',
        loading: true,
        error: '',
        items: [],
        retentionLabel: '',
        restoring: '',
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.loadTrash();
    },
    async loadTrash() {
        const silent = this.data.items.length > 0;
        if (!silent) {
            this.setData({ loading: true, error: '' });
        }
        try {
            const result = await (0, workspace_1.workspaceTrash)();
            const items = (result.items || []).map((entry) => ({
                id: entry.id,
                entryType: entry.entry_type,
                typeLabel: TYPE_LABELS[entry.entry_type] || entry.entry_type,
                refId: entry.ref_id,
                projectId: entry.project_id || '',
                title: entry.title || '(未命名)',
                deletedLabel: (0, format_1.formatDateTime)(entry.deleted_at || ''),
                remaining: remainingLabel(Number(entry.remaining_seconds) || 0),
            }));
            const retention = Number(result.retention_days) || 0;
            this.setData({
                items,
                retentionLabel: retention > 0 ? `当前保留期 ${retention} 天（服务端配置）` : '',
                loading: false,
                error: '',
            });
        }
        catch (error) {
            if (silent)
                return;
            this.setData({ loading: false, error: (0, format_1.getErrorMessage)(error, '回收站加载失败') });
        }
    },
    handleRetry() {
        void this.loadTrash();
    },
    handleRestore(event) {
        const entryId = String(event.currentTarget.dataset.id || '');
        const item = this.data.items.find((entry) => entry.id === entryId);
        if (!item)
            return;
        wx.showModal({
            title: `恢复${item.typeLabel}？`,
            content: `将恢复「${item.title}」到原位置；如原位置已有同名内容将提示无法恢复。`,
            confirmText: '恢复',
            success: (res) => {
                if (!res.confirm)
                    return;
                void this.doRestore(entryId);
            },
        });
    },
    async doRestore(entryId) {
        this.setData({ restoring: entryId });
        try {
            await (0, workspace_1.restoreTrashEntry)(entryId);
            wx.showToast({ title: '已恢复到原位置', icon: 'success' });
            void this.loadTrash();
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '恢复失败'), icon: 'none' });
        }
        finally {
            this.setData({ restoring: '' });
        }
    },
    handleGoProjects() {
        if ((0, nav_1.getPreviousRoute)() === constants_1.PAGES.SPACE_PROJECTS) {
            wx.navigateBack();
            return;
        }
        wx.redirectTo({ url: constants_1.PAGES.SPACE_PROJECTS });
    },
    handleBack() {
        (0, nav_1.goBackOr)(constants_1.PAGES.MINE);
    },
});
