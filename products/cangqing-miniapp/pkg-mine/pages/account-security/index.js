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
        maskedPhone: '',
        phoneBound: false,
        passwordUsable: false,
        wechatBound: false,
        identities: [],
        sessions: [],
        passwordEditing: false,
        newPassword: '',
        confirmPassword: '',
        phoneEditing: false,
        newPhone: '',
        newPhoneCode: '',
        changeDevCode: '',
        changeCooldown: 0,
        changeSending: false,
        reauthShow: false,
        reauthTitle: '安全验证',
    },
    onLoad() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.loadAll();
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
    },
    onUnload() {
        if (this._timer) {
            clearInterval(this._timer);
            this._timer = null;
        }
    },
    async loadAll() {
        this.setData({ loading: true, error: '' });
        try {
            const state = await (0, auth_1.loadAuthState)(true);
            if (state.mode === 'error') {
                throw new Error(state.errorText || '账号信息加载失败');
            }
            const user = state.user || {};
            this.setData({
                user,
                maskedPhone: user.masked_phone || '',
                phoneBound: Boolean(user.phone_bound),
                passwordUsable: Boolean(user.password_usable),
                wechatBound: Boolean(user.wechat_bound),
            });
            await Promise.all([this.loadIdentities(), this.loadSessions()]);
        }
        catch (error) {
            this.setData({ error: (0, format_1.getErrorMessage)(error, '账号信息加载失败') });
        }
        finally {
            this.setData({ loading: false });
        }
    },
    async loadIdentities() {
        try {
            const result = await (0, auth_2.fetchIdentities)();
            this.setData({ identities: result.items || [] });
        }
        catch (error) {
            this.setData({ identities: [] });
        }
    },
    async loadSessions() {
        try {
            const result = await (0, auth_2.fetchAuthSessions)();
            const sessions = (result.items || []).map((item) => ({
                ...item,
                createdLabel: (0, format_1.formatDateTime)(item.created_at || ''),
                seenLabel: (0, format_1.formatDateTime)(item.last_seen_at || ''),
            }));
            this.setData({ sessions });
        }
        catch (error) {
            this.setData({ sessions: [] });
        }
    },
    togglePasswordForm() {
        this.setData({
            passwordEditing: !this.data.passwordEditing,
            newPassword: '',
            confirmPassword: '',
        });
    },
    onNewPasswordInput(event) {
        this.setData({ newPassword: String(event.detail.value || '') });
    },
    onConfirmPasswordInput(event) {
        this.setData({ confirmPassword: String(event.detail.value || '') });
    },
    savePassword() {
        const password = String(this.data.newPassword || '');
        if (password.length < 6) {
            wx.showToast({ title: '密码至少 6 位', icon: 'none' });
            return;
        }
        if (password !== this.data.confirmPassword) {
            wx.showToast({ title: '两次输入的密码不一致', icon: 'none' });
            return;
        }
        this.openReauth(this.data.passwordUsable ? '修改登录密码' : '设置登录密码', {
            type: 'password', password,
        });
    },
    togglePhoneForm() {
        this.setData({
            phoneEditing: !this.data.phoneEditing,
            newPhone: '',
            newPhoneCode: '',
            changeDevCode: '',
        });
    },
    onNewPhoneInput(event) {
        this.setData({ newPhone: String(event.detail.value || '') });
    },
    onNewPhoneCodeInput(event) {
        this.setData({ newPhoneCode: String(event.detail.value || '') });
    },
    async sendChangePhoneCode() {
        const phone = String(this.data.newPhone || '').trim();
        if (!/^1[3-9]\d{9}$/.test(phone)) {
            wx.showToast({ title: '请输入正确的中国大陆手机号', icon: 'none' });
            return;
        }
        if (this.data.changeSending || this.data.changeCooldown > 0)
            return;
        this.setData({ changeSending: true });
        try {
            const result = await (0, auth_2.sendPhoneCode)(phone, 'change_phone_new');
            if (result.dev_code) {
                this.setData({ changeDevCode: result.dev_code });
                wx.showToast({ title: `开发模式验证码：${result.dev_code}`, icon: 'none' });
            }
            else {
                this.setData({ changeDevCode: '' });
                wx.showToast({ title: '验证码已发送', icon: 'none' });
            }
            this.startChangeCooldown(60);
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '验证码发送失败'), icon: 'none' });
        }
        finally {
            this.setData({ changeSending: false });
        }
    },
    startChangeCooldown(seconds) {
        if (this._timer)
            clearInterval(this._timer);
        this.setData({ changeCooldown: seconds });
        this._timer = setInterval(() => {
            const next = Math.max(0, Number(this.data.changeCooldown) - 1);
            this.setData({ changeCooldown: next });
            if (next <= 0 && this._timer) {
                clearInterval(this._timer);
                this._timer = null;
            }
        }, 1000);
    },
    savePhoneChange() {
        const phone = String(this.data.newPhone || '').trim();
        const code = String(this.data.newPhoneCode || '').trim();
        if (!/^1[3-9]\d{9}$/.test(phone)) {
            wx.showToast({ title: '请输入正确的中国大陆手机号', icon: 'none' });
            return;
        }
        if (!code) {
            wx.showToast({ title: '请输入新手机号验证码', icon: 'none' });
            return;
        }
        this.openReauth('换绑手机号', { type: 'phone', phone, code });
    },
    async bindWechat() {
        try {
            const code = await (0, auth_2.getWechatLoginCode)();
            await (0, auth_2.miniappBind)(code);
            wx.showToast({ title: '已绑定当前微信', icon: 'success' });
            await this.loadAll();
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '绑定微信失败'), icon: 'none' });
        }
    },
    unbindWechat(event) {
        const identityId = String(event.currentTarget.dataset.id || '');
        const canUnbind = Number(event.currentTarget.dataset.can) === 1;
        if (!identityId)
            return;
        if (!canUnbind) {
            wx.showToast({ title: '当前微信是唯一登录方式，请先绑定手机号', icon: 'none' });
            return;
        }
        this.openReauth('解绑微信登录', { type: 'unbind', identityId });
    },
    revoke(event) {
        const sessionId = String(event.currentTarget.dataset.id || '');
        const current = Boolean(event.currentTarget.dataset.current);
        if (!sessionId)
            return;
        wx.showModal({
            title: current ? '退出当前设备？' : '退出该设备？',
            content: current ? '当前小程序将退出登录并返回登录页。' : '该设备的登录会话将立即失效。',
            confirmText: '退出',
            success: (res) => {
                if (!res.confirm)
                    return;
                if (current) {
                    void this.logout();
                    return;
                }
                void (0, auth_2.revokeAuthSession)(sessionId).then(() => {
                    wx.showToast({ title: '已退出该设备', icon: 'success' });
                    void this.loadSessions();
                }).catch((error) => {
                    wx.showToast({ title: (0, format_1.getErrorMessage)(error, '操作失败'), icon: 'none' });
                });
            },
        });
    },
    revokeOthers() {
        wx.showModal({
            title: '退出其他全部设备？',
            content: '除当前小程序外的其他登录会话将立即失效。',
            confirmText: '退出其他设备',
            success: (res) => {
                if (!res.confirm)
                    return;
                void (0, auth_2.revokeOtherSessions)().then((result) => {
                    wx.showToast({ title: `已退出 ${result.revoked || 0} 个其他设备`, icon: 'none' });
                    void this.loadSessions();
                }).catch((error) => {
                    wx.showToast({ title: (0, format_1.getErrorMessage)(error, '操作失败'), icon: 'none' });
                });
            },
        });
    },
    logout() {
        void (0, auth_2.miniappLogout)().catch(() => null).then(() => {
            (0, auth_1.clearTokens)();
            wx.reLaunch({ url: constants_1.PAGES.LOGIN });
        });
    },
    goDeleteAccount() {
        wx.navigateTo({ url: constants_1.PAGES.MINE_DELETE_ACCOUNT });
    },
    openReauth(title, action) {
        this._pending = action;
        this.setData({ reauthTitle: title, reauthShow: true });
    },
    onReauthCancel() {
        this._pending = null;
        this.setData({ reauthShow: false });
    },
    async onReauthSuccess(event) {
        const token = String(event.detail && event.detail.reauth_token ? event.detail.reauth_token : '');
        const action = this._pending;
        this._pending = null;
        this.setData({ reauthShow: false });
        if (!token || !action)
            return;
        try {
            if (action.type === 'password') {
                await (0, auth_2.passwordSet)(String(action.password || ''), token);
                wx.showToast({ title: '密码已更新', icon: 'success' });
                this.setData({ passwordEditing: false, newPassword: '', confirmPassword: '' });
            }
            else if (action.type === 'phone') {
                const result = await (0, auth_2.phoneChange)(String(action.phone || ''), String(action.code || ''), token);
                wx.showToast({ title: result.detail || '手机号已更换', icon: 'none' });
                this.setData({ phoneEditing: false, newPhone: '', newPhoneCode: '', changeDevCode: '' });
            }
            else if (action.type === 'unbind') {
                await (0, auth_2.unbindIdentity)(String(action.identityId || ''), token);
                wx.showToast({ title: '已解绑微信登录', icon: 'success' });
            }
            await this.loadAll();
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '操作失败'), icon: 'none' });
        }
    },
    _timer: null,
    _pending: null,
});
