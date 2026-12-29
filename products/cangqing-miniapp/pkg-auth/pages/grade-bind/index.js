"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const constants_1 = require("../../../config/constants");
const theme_1 = require("../../../utils/theme");
const format_1 = require("../../../utils/format");
const auth_1 = require("../../../utils/auth");
const auth_flow_1 = require("../../../utils/auth-flow");
const auth_2 = require("../../../api/auth");
Page({
    data: {
        themeClass: '',
        loading: true,
        saving: false,
        error: '',
        grade: '',
        gradeLabel: '',
        options: [],
        labels: [],
        index: 0,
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
            const profile = await (0, auth_2.fetchConsumerProfile)();
            const options = profile.grade_options || [];
            const currentIndex = Math.max(0, options.findIndex((item) => item.value === profile.grade));
            const selected = options[currentIndex] || options[0];
            this.setData({
                loading: false,
                options,
                labels: options.map((item) => item.label),
                index: currentIndex,
                grade: selected ? selected.value : '',
                gradeLabel: selected ? selected.label : '',
            });
        }
        catch (error) {
            this.setData({ loading: false, error: (0, format_1.getErrorMessage)(error, '年级选项加载失败') });
        }
    },
    onPickerChange(event) {
        const index = Number(event.detail.value) || 0;
        const selected = this.data.options[index];
        if (!selected) {
            return;
        }
        this.setData({ index, grade: selected.value, gradeLabel: selected.label, error: '' });
    },
    async handleSave() {
        if (this.data.saving) {
            return;
        }
        if (!this.data.grade) {
            this.setData({ error: '请选择当前年级' });
            return;
        }
        this.setData({ saving: true, error: '' });
        try {
            await (0, auth_2.updateConsumerGrade)(this.data.grade);
            await (0, auth_1.loadAuthState)(true);
            wx.showToast({ title: '年级已绑定', icon: 'success' });
            const redirect = (0, auth_flow_1.takeAuthRedirect)();
            setTimeout(() => {
                if (redirect && redirect.startsWith('/pages/')) {
                    wx.reLaunch({ url: redirect });
                }
                else {
                    wx.reLaunch({ url: constants_1.PAGES.HOME });
                }
            }, 300);
        }
        catch (error) {
            const detail = (0, format_1.getErrorMessage)(error, '保存失败，请重试');
            this.setData({ error: detail });
            wx.showToast({ title: detail, icon: 'none' });
        }
        finally {
            this.setData({ saving: false });
        }
    },
    handleBackHome() {
        wx.reLaunch({ url: constants_1.PAGES.HOME });
    },
});
