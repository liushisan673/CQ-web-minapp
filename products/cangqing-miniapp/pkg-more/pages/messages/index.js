"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
/** 消息中心（M6）：站内公告与个人通知分开展示，已读状态与网页端共用。 */
const theme_1 = require("../../../utils/theme");
const format_1 = require("../../../utils/format");
const notifications_1 = require("../../../api/notifications");
const PAGE_SIZE = 20;
function levelInfo(level) {
    if (level === 'warning')
        return { label: '重要', className: 'is-warning' };
    if (level === 'notice')
        return { label: '通知', className: 'is-notice' };
    return { label: '公告', className: 'is-info' };
}
Page({
    data: {
        themeClass: '',
        tab: 'announcements',
        tabs: [
            { key: 'announcements', label: '公告', unread: 0 },
            { key: 'notifications', label: '通知', unread: 0 },
        ],
        totalUnread: 0,
        announcements: [],
        notifications: [],
        annPage: 1,
        annHasMore: false,
        notifPage: 1,
        notifHasMore: false,
        loading: true,
        loadingMore: false,
        refreshing: false,
        error: '',
        busy: false,
        detailOpen: false,
        detailType: '',
        detailId: '',
        detailTitle: '',
        detailBody: '',
        detailMeta: '',
        detailLevelLabel: '',
        detailLevelClass: 'is-info',
        detailRead: true,
    },
    onLoad() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.load();
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.refreshUnread();
    },
    applyTheme() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
    },
    async refreshUnread() {
        try {
            const counts = await (0, notifications_1.getUnreadCount)('miniapp');
            const annUnread = Number(counts.announcements_unread || 0);
            const notifUnread = Number(counts.notifications_unread || 0);
            this.setData({
                totalUnread: Number(counts.total_unread || 0),
                tabs: [
                    { key: 'announcements', label: '公告', unread: annUnread },
                    { key: 'notifications', label: '通知', unread: notifUnread },
                ],
            });
        }
        catch (error) {
            // 未读数刷新失败不阻断已有列表展示
        }
    },
    async load(refreshing = false) {
        this.setData({ loading: !refreshing, refreshing, error: '' });
        try {
            await Promise.all([this.refreshUnread(), this.loadFirstPage()]);
        }
        catch (error) {
            this.setData({ error: (0, format_1.getErrorMessage)(error, '消息加载失败，请重试') });
        }
        finally {
            this.setData({ loading: false, refreshing: false });
        }
    },
    async loadFirstPage() {
        if (this.data.tab === 'announcements') {
            const result = await (0, notifications_1.listAnnouncements)(1, PAGE_SIZE, 'miniapp');
            const items = (result.items || []).map((item) => {
                const level = levelInfo(item.level);
                return {
                    ...item,
                    timeLabel: (0, format_1.formatDateTime)(item.published_at || item.start_at || ''),
                    levelLabel: level.label,
                    levelClass: level.className,
                };
            });
            this.setData({
                announcements: items,
                annPage: 1,
                annHasMore: items.length < Number(result.total || items.length),
            });
        }
        else {
            const result = await (0, notifications_1.listNotifications)('all', 1, PAGE_SIZE);
            const items = (result.items || []).map((item) => {
                const level = levelInfo(item.level);
                return {
                    ...item,
                    timeLabel: (0, format_1.formatDateTime)(item.created_at || ''),
                    levelLabel: level.label,
                    levelClass: level.className,
                };
            });
            this.setData({
                notifications: items,
                notifPage: 1,
                notifHasMore: items.length < Number(result.total || items.length),
            });
        }
    },
    async loadMore() {
        if (this.data.loading || this.data.loadingMore || this.data.error) {
            return;
        }
        if (this.data.tab === 'announcements') {
            if (!this.data.annHasMore)
                return;
            const nextPage = this.data.annPage + 1;
            this.setData({ loadingMore: true });
            try {
                const result = await (0, notifications_1.listAnnouncements)(nextPage, PAGE_SIZE, 'miniapp');
                const items = (result.items || []).map((item) => {
                    const level = levelInfo(item.level);
                    return {
                        ...item,
                        timeLabel: (0, format_1.formatDateTime)(item.published_at || item.start_at || ''),
                        levelLabel: level.label,
                        levelClass: level.className,
                    };
                });
                const merged = this.data.announcements.concat(items);
                this.setData({
                    announcements: merged,
                    annPage: nextPage,
                    annHasMore: merged.length < Number(result.total || merged.length),
                });
            }
            catch (error) {
                wx.showToast({ title: (0, format_1.getErrorMessage)(error, '加载更多失败'), icon: 'none' });
            }
            finally {
                this.setData({ loadingMore: false });
            }
        }
        else {
            if (!this.data.notifHasMore)
                return;
            const nextPage = this.data.notifPage + 1;
            this.setData({ loadingMore: true });
            try {
                const result = await (0, notifications_1.listNotifications)('all', nextPage, PAGE_SIZE);
                const items = (result.items || []).map((item) => {
                    const level = levelInfo(item.level);
                    return {
                        ...item,
                        timeLabel: (0, format_1.formatDateTime)(item.created_at || ''),
                        levelLabel: level.label,
                        levelClass: level.className,
                    };
                });
                const merged = this.data.notifications.concat(items);
                this.setData({
                    notifications: merged,
                    notifPage: nextPage,
                    notifHasMore: merged.length < Number(result.total || merged.length),
                });
            }
            catch (error) {
                wx.showToast({ title: (0, format_1.getErrorMessage)(error, '加载更多失败'), icon: 'none' });
            }
            finally {
                this.setData({ loadingMore: false });
            }
        }
    },
    switchTab(event) {
        const tab = String(event.currentTarget.dataset.tab || '');
        if (tab !== 'announcements' && tab !== 'notifications')
            return;
        if (tab === this.data.tab)
            return;
        this.setData({ tab, error: '' });
        void this.loadFirstPage().catch((error) => {
            this.setData({ error: (0, format_1.getErrorMessage)(error, '消息加载失败，请重试') });
        });
    },
    handleRefresh() {
        void this.load(true);
    },
    handleRetry() {
        void this.load();
    },
    async openDetail(event) {
        const id = String(event.currentTarget.dataset.id || '');
        const type = String(event.currentTarget.dataset.type || '');
        if (!id || !type || this.data.busy)
            return;
        this.setData({ busy: true });
        try {
            const item = type === 'announcements'
                ? await (0, notifications_1.getAnnouncement)(id, 'miniapp')
                : await (0, notifications_1.getNotification)(id);
            const level = levelInfo(item.level);
            this.setData({
                detailOpen: true,
                detailType: type,
                detailId: id,
                detailTitle: String(item.title || '').trim() || '消息详情',
                detailBody: String(item.body || ''),
                detailMeta: (0, format_1.formatDateTime)(type === 'announcements'
                    ? (item.published_at || '')
                    : (item.created_at || '')),
                detailLevelLabel: level.label,
                detailLevelClass: level.className,
                detailRead: Boolean(item.is_read),
            });
            if (!item.is_read) {
                await this.markOneRead(type, id);
            }
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '消息详情加载失败'), icon: 'none' });
        }
        finally {
            this.setData({ busy: false });
        }
    },
    async markOneRead(type, id) {
        try {
            if (type === 'announcements') {
                await (0, notifications_1.readAnnouncement)(id, 'miniapp');
                this.setData({
                    announcements: this.data.announcements.map((item) => item.announcement_id === id ? { ...item, is_read: true } : item),
                });
            }
            else {
                await (0, notifications_1.readNotification)(id);
                this.setData({
                    notifications: this.data.notifications.map((item) => item.notification_id === id ? { ...item, is_read: true } : item),
                });
            }
            this.setData({ detailRead: true });
            await this.refreshUnread();
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '已读状态同步失败'), icon: 'none' });
        }
    },
    markAllRead() {
        if (this.data.busy)
            return;
        const type = this.data.tab;
        const label = type === 'announcements' ? '公告' : '通知';
        wx.showModal({
            title: `全部标为已读？`,
            content: `将当前账号的全部${label}标为已读，已读状态与网页端同步。`,
            confirmText: '全部已读',
            success: (res) => {
                if (!res.confirm)
                    return;
                void (async () => {
                    this.setData({ busy: true });
                    try {
                        if (type === 'announcements') {
                            await (0, notifications_1.readAllAnnouncements)('miniapp');
                        }
                        else {
                            await (0, notifications_1.readAllNotifications)();
                        }
                        await this.loadFirstPage();
                        await this.refreshUnread();
                        wx.showToast({ title: '已全部标为已读', icon: 'success' });
                    }
                    catch (error) {
                        wx.showToast({ title: (0, format_1.getErrorMessage)(error, '操作失败，请重试'), icon: 'none' });
                    }
                    finally {
                        this.setData({ busy: false });
                    }
                })();
            },
        });
    },
    closeDetail() {
        this.setData({ detailOpen: false });
    },
    noop() {
        // 阻止点击详情面板关闭
    },
});
