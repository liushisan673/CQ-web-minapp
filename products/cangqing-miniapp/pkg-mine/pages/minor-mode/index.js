"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const theme_1 = require("../../../utils/theme");
const auth_1 = require("../../../utils/auth");
Page({
    data: {
        themeClass: '',
        user: {},
        loading: true,
    },
    onLoad() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.load();
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
    },
    async load() {
        try {
            const state = await (0, auth_1.loadAuthState)(true);
            this.setData({ user: state.user || {}, loading: false });
        }
        catch (error) {
            this.setData({ loading: false });
        }
    },
    handleDisabledTap() {
        wx.showToast({ title: '未成年模式规则待确认，暂未开通', icon: 'none' });
    },
});
