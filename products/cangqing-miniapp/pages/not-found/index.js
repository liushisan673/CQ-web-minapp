"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const constants_1 = require("../../config/constants");
const theme_1 = require("../../utils/theme");
Page({
    data: {
        themeClass: '',
    },
    onShow() {
        this.applyTheme();
    },
    applyTheme() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
    },
    handleBackHome() {
        wx.reLaunch({ url: constants_1.PAGES.HOME });
    },
});
