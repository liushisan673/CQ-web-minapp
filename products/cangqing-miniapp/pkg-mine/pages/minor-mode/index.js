"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const theme_1 = require("../../../utils/theme");
const auth_1 = require("../../../utils/auth");
Page({
    data: {
        themeClass: '',
        user: {},
        loading: true,
        error: '',
    },
    onLoad() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.load();
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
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
    handleDisabledTap() {
        wx.showToast({ title: '未成年模式规则待确认，暂未开通', icon: 'none' });
    },
});
