"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const constants_1 = require("../../../config/constants");
const theme_1 = require("../../../utils/theme");
const format_1 = require("../../../utils/format");
const auth_1 = require("../../../utils/auth");
const auth_2 = require("../../../api/auth");
Page({
    data: {
        themeClass: '',
        loading: true,
        error: '',
        user: {},
        pending: false,
        requestedLabel: '',
        effectiveLabel: '',
        coolingDays: 30,
        reauthShow: false,
        phoneBound: true,
        passwordUsable: false,
        withdrawing: false,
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
                throw new Error(state.errorText || '账号状态加载失败');
            }
            const user = state.user || {};
            this.setData({
                user,
                loading: false,
                pending: Boolean(user.deletion_pending),
                requestedLabel: (0, format_1.formatDateTime)(user.deletion_requested_at || ''),
                effectiveLabel: (0, format_1.formatDateTime)(user.deletion_effective_at || ''),
                phoneBound: Boolean(user.phone_bound),
                passwordUsable: Boolean(user.password_usable),
            });
        }
        catch (error) {
            this.setData({ loading: false, error: (0, format_1.getErrorMessage)(error, '账号状态加载失败') });
        }
    },
    startDelete() {
        this.setData({ reauthShow: true });
    },
    onReauthCancel() {
        this.setData({ reauthShow: false });
    },
    async onReauthSuccess(event) {
        const token = String(event.detail && event.detail.reauth_token ? event.detail.reauth_token : '');
        this.setData({ reauthShow: false });
        if (!token)
            return;
        try {
            const result = await (0, auth_2.deleteAccountRequest)(token);
            (0, auth_1.clearTokens)();
            wx.showModal({
                title: '已提交注销申请',
                content: `冷静期 ${result.cooling_off_days} 天，期间可重新登录撤销；冷静期满后消费端个人数据按规则清理，Core 执行数据与财务/审计必要记录保留，不承诺彻底删除。`,
                showCancel: false,
                confirmText: '知道了',
                complete: () => {
                    wx.reLaunch({ url: constants_1.PAGES.LOGIN });
                },
            });
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '注销申请失败'), icon: 'none' });
        }
    },
    async handleWithdraw() {
        if (this.data.withdrawing)
            return;
        this.setData({ withdrawing: true });
        try {
            await (0, auth_2.deleteAccountWithdraw)();
            wx.showToast({ title: '已撤销注销申请', icon: 'success' });
            await this.load();
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '撤销失败'), icon: 'none' });
        }
        finally {
            this.setData({ withdrawing: false });
        }
    },
});
