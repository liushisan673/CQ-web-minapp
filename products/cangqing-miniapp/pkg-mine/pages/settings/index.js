"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const constants_1 = require("../../../config/constants");
const auth_1 = require("../../../utils/auth");
const auth_2 = require("../../../api/auth");
const theme_1 = require("../../../utils/theme");
Page({
    data: {
        themeClass: '',
        themeLabel: (0, theme_1.getThemeLabel)((0, theme_1.getThemeMode)()),
        user: {},
        loading: true,
        error: '',
    },
    onLoad() {
        this.applyTheme();
    },
    onShow() {
        this.applyTheme();
        void this.load();
    },
    applyTheme() {
        const mode = (0, theme_1.getThemeMode)();
        this.setData({
            themeClass: (0, theme_1.getThemeClass)(mode),
            themeLabel: (0, theme_1.getThemeLabel)(mode),
        });
    },
    async load() {
        this.setData({ loading: true, error: '' });
        try {
            const state = await (0, auth_1.loadAuthState)(true);
            if (state.mode === 'error') {
                this.setData({ loading: false, error: state.errorText || '账号信息加载失败' });
                return;
            }
            this.setData({ user: state.user || {}, loading: false });
        }
        catch (error) {
            this.setData({ loading: false, error: '账号信息加载失败' });
        }
    },
    handleRetry() {
        void this.load();
    },
    handleThemeTap() {
        const options = (0, theme_1.listThemeOptions)();
        wx.showActionSheet({
            itemList: options.map((item) => item.label),
            success: (res) => {
                const selected = options[res.tapIndex];
                if (!selected)
                    return;
                (0, theme_1.setThemeMode)(selected.mode);
                this.applyTheme();
            },
        });
    },
    goPrivacy() {
        wx.navigateTo({ url: constants_1.PAGES.MINE_PRIVACY });
    },
    goSecurity() {
        wx.navigateTo({ url: constants_1.PAGES.MINE_SECURITY });
    },
    showAbout() {
        wx.showModal({
            title: '关于知题 AI',
            content: '知题 AI · 教育行业专用 AI 学习助手\n当前为小程序正式客户端，与网页端共用同一账号、数据与年级绑定。\n未就绪能力按阶段显示「暂未开通」。',
            showCancel: false,
            confirmText: '知道了',
        });
    },
    handleLogout() {
        wx.showModal({
            title: '退出登录？',
            content: '退出后需重新登录才能同步对话与学习记录。',
            confirmText: '退出登录',
            success: (res) => {
                if (!res.confirm)
                    return;
                void (0, auth_2.miniappLogout)().catch(() => null).then(() => {
                    (0, auth_1.clearTokens)();
                    wx.reLaunch({ url: constants_1.PAGES.LOGIN });
                });
            },
        });
    },
});
