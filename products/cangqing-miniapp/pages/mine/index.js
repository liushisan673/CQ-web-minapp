"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const constants_1 = require("../../config/constants");
const auth_1 = require("../../utils/auth");
const notifications_1 = require("../../api/notifications");
const billing_access_1 = require("../../utils/billing-access");
const format_1 = require("../../utils/format");
const theme_1 = require("../../utils/theme");
const MINE_GROUPS = [
    { title: '学习与成长', layout: 'grid', items: [
            { key: 'grade', icon: '年', title: '年级绑定', desc: '匹配学习内容与练习难度', status: '' },
            { key: 'minor', icon: '护', title: '未成年模式', desc: '账号级学习保护设置', status: '暂未开通' },
        ] },
    { title: '会员与权益', layout: 'quick', items: [
            { key: 'member', icon: '会', title: '会员中心', desc: '会员身份与套餐', status: '暂未开通' },
            { key: 'credits', icon: '积', title: '积分中心', desc: '余额、充值与明细', status: '暂未开通' },
            { key: 'checkin', icon: '签', title: '每日签到', desc: '签到奖励与记录', status: '暂未开通' },
        ] },
    { title: '工作空间与消息', layout: 'grid', items: [
            { key: 'workspace', icon: '区', title: '我的工作区', desc: '个人项目与文件', status: '' },
            { key: 'trash', icon: '收', title: '回收站', desc: '查看与恢复已删除内容', status: '' },
            { key: 'edu', icon: '稿', title: '文稿 / 组稿', desc: '教育文稿与组稿项目', status: '暂未开通' },
            { key: 'messages', icon: '信', title: '消息中心', desc: '公告与个人通知', status: '' },
            { key: 'schedules', icon: '时', title: '定时任务', desc: '任务列表与运行记录', status: '' },
        ] },
    { title: '账号与设置', layout: 'grid', items: [
            { key: 'security', icon: '安', title: '账号与安全', desc: '手机号、微信与登录设备', status: '' },
            { key: 'privacy', icon: '私', title: '隐私与协议', desc: '协议记录与设备管理', status: '' },
            { key: 'settings', icon: '设', title: '通用设置', desc: '主题、协议与退出登录', status: '' },
            { key: 'about', icon: '知', title: '关于知题 AI', desc: '版本信息与产品说明', status: '' },
        ] },
];
Page({
    data: { themeClass: '', themeLabel: (0, theme_1.getThemeLabel)((0, theme_1.getThemeMode)()), authLoading: true, authMode: 'loading', authError: '', userLabel: '', userSubLabel: '', messagesUnread: 0, groups: MINE_GROUPS },
    onLoad() { this.applyTheme(); },
    onShow() { this.applyTheme(); this.refreshAuth(false); void this.refreshUnread(); },
    async refreshBilling() {
        const state = auth_1.authStore.get();
        if (state.mode !== 'authenticated' && state.mode !== 'dev')
            return;
        const access = await (0, billing_access_1.probeBillingAccess)();
        const nextGroups = MINE_GROUPS.map(group => ({ ...group, items: group.items.map(item => {
                if (item.key !== 'member' && item.key !== 'credits' && item.key !== 'checkin')
                    return item;
                if (!access.available)
                    return { ...item, status: '暂未开通' };
                if (item.key === 'credits' && access.balance)
                    return { ...item, status: '', desc: `可用积分 ${(0, format_1.formatCredits)(access.balance.available_micro)} · 充值 / 订单 / 明细` };
                return { ...item, status: '' };
            }) }));
        this.setData({ groups: nextGroups });
    },
    async refreshUnread() {
        const state = auth_1.authStore.get();
        if (state.mode !== 'authenticated' && state.mode !== 'dev') {
            this.setData({ messagesUnread: 0 });
            return;
        }
        try {
            const result = await (0, notifications_1.getUnreadCount)('miniapp');
            this.setData({ messagesUnread: Number(result.total_unread || 0) });
        }
        catch (error) {
            this.setData({ messagesUnread: 0 });
        }
    },
    applyTheme() { const mode = (0, theme_1.getThemeMode)(); this.setData({ themeClass: (0, theme_1.getThemeClass)(mode), themeLabel: (0, theme_1.getThemeLabel)(mode) }); },
    async refreshAuth(force) {
        const cached = auth_1.authStore.get();
        if (cached.mode === 'loading')
            this.setData({ authLoading: true });
        const state = await (0, auth_1.loadAuthState)(force);
        this.setData({ authLoading: state.mode === 'loading', authMode: state.mode, authError: state.errorText, userLabel: state.userLabel, userSubLabel: state.userSubLabel });
        void this.refreshUnread();
        if (state.mode === 'authenticated' || state.mode === 'dev') {
            void this.refreshBilling();
        }
    },
    handleRetry() { this.refreshAuth(true); },
    goPage(url) {
        wx.navigateTo({ url, fail: (err) => {
                console.error('[mine] navigateTo failed', url, err);
                wx.redirectTo({ url, fail: (redirectErr) => {
                        console.error('[mine] redirectTo failed', url, redirectErr);
                        wx.showToast({ title: '页面暂时无法打开，请稍后重试', icon: 'none' });
                    } });
            } });
    },
    handleGoLogin() { this.goPage(constants_1.PAGES.LOGIN); },
    handleThemeTap() {
        const options = (0, theme_1.listThemeOptions)();
        wx.showActionSheet({ itemList: options.map(item => item.label), success: (res) => {
                const selected = options[res.tapIndex];
                if (!selected)
                    return;
                (0, theme_1.setThemeMode)(selected.mode);
                this.applyTheme();
            } });
    },
    async handleEntryTap(event) {
        const key = String(event.currentTarget.dataset.key || '');
        if (key === 'about') {
            wx.showModal({ title: '关于知题 AI', content: '知题 AI · 教育行业专用 AI 学习助手\n网页端与小程序共用同一账号、数据与年级绑定。', showCancel: false, confirmText: '知道了' });
            return;
        }
        if (!(await (0, auth_1.requireLogin)(constants_1.PAGES.MINE)))
            return;
        if (key === 'workspace') {
            this.goPage(constants_1.PAGES.SPACE_PROJECTS);
            return;
        }
        if (key === 'trash') {
            this.goPage(constants_1.PAGES.SPACE_TRASH);
            return;
        }
        if (key === 'grade') {
            this.goPage(constants_1.PAGES.AUTH_GRADE_BIND);
            return;
        }
        if (key === 'minor') {
            this.goPage(constants_1.PAGES.MINE_MINOR_MODE);
            return;
        }
        if (key === 'security') {
            this.goPage(constants_1.PAGES.MINE_SECURITY);
            return;
        }
        if (key === 'privacy') {
            this.goPage(constants_1.PAGES.MINE_PRIVACY);
            return;
        }
        if (key === 'settings') {
            this.goPage(constants_1.PAGES.MINE_SETTINGS);
            return;
        }
        if (key === 'messages') {
            this.goPage(constants_1.PAGES.MORE_MESSAGES);
            return;
        }
        if (key === 'schedules') {
            this.goPage(constants_1.PAGES.MORE_SCHEDULES);
            return;
        }
        if (key === 'credits') {
            this.goPage(constants_1.PAGES.CREDITS);
            return;
        }
        if (key === 'member') {
            this.goPage(constants_1.PAGES.CREDITS_MEMBER);
            return;
        }
        if (key === 'checkin') {
            this.goPage(constants_1.PAGES.CREDITS_CHECKIN);
            return;
        }
        const entry = MINE_GROUPS.reduce((list, group) => list.concat(group.items), []).find(item => item.key === key);
        wx.showToast({ title: entry ? `${entry.title}将在后续阶段接入` : '该功能将在后续阶段接入', icon: 'none' });
    },
});
