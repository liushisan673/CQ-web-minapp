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
        ticket: '',
        phone: '',
        code: '',
        devCode: '',
        purpose: 'login',
        cooldown: 0,
        sending: false,
        submitting: false,
        error: '',
    },
    onLoad() {
        this.setData({
            themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()),
            ticket: (0, auth_flow_1.takePendingLoginTicket)(),
        });
        if (!this.data.ticket) {
            this.setData({ error: '登录票据已失效，请返回登录页重新发起微信登录' });
        }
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
    onPhoneInput(event) {
        this.setData({ phone: String(event.detail.value || '') });
    },
    onCodeInput(event) {
        this.setData({ code: String(event.detail.value || '') });
    },
    switchPurpose(event) {
        const purpose = String(event.currentTarget.dataset.purpose || 'login');
        this.setData({ purpose: purpose === 'register' ? 'register' : 'login' });
    },
    startCooldown(seconds) {
        if (this._timer) {
            clearInterval(this._timer);
        }
        this.setData({ cooldown: seconds });
        this._timer = setInterval(() => {
            const next = Math.max(0, Number(this.data.cooldown) - 1);
            this.setData({ cooldown: next });
            if (next <= 0 && this._timer) {
                clearInterval(this._timer);
                this._timer = null;
            }
        }, 1000);
    },
    async handleSendCode() {
        const phone = String(this.data.phone || '').trim();
        if (!/^1[3-9]\d{9}$/.test(phone)) {
            this.setData({ error: '请输入正确的中国大陆手机号' });
            return;
        }
        if (this.data.sending || this.data.cooldown > 0) {
            return;
        }
        this.setData({ sending: true, error: '' });
        try {
            const result = await (0, auth_2.sendPhoneCode)(phone, this.data.purpose);
            if (result.dev_code) {
                this.setData({ devCode: result.dev_code });
                wx.showToast({ title: `开发模式验证码：${result.dev_code}`, icon: 'none' });
            }
            else {
                this.setData({ devCode: '' });
                wx.showToast({ title: '验证码已发送', icon: 'none' });
            }
            this.startCooldown(60);
        }
        catch (error) {
            const detail = (0, format_1.getErrorMessage)(error, '验证码发送失败');
            this.setData({ error: detail });
            wx.showToast({ title: detail, icon: 'none' });
        }
        finally {
            this.setData({ sending: false });
        }
    },
    async handleSubmit() {
        if (this.data.submitting) {
            return;
        }
        const phone = String(this.data.phone || '').trim();
        const code = String(this.data.code || '').trim();
        if (!/^1[3-9]\d{9}$/.test(phone)) {
            this.setData({ error: '请输入正确的中国大陆手机号' });
            return;
        }
        if (!code) {
            this.setData({ error: '请输入短信验证码' });
            return;
        }
        if (!this.data.ticket) {
            this.setData({ error: '登录票据已失效，请返回登录页重新发起微信登录' });
            return;
        }
        this.setData({ submitting: true, error: '' });
        try {
            const result = await (0, auth_2.miniappPhoneComplete)(this.data.ticket, phone, code, this.data.purpose);
            const accessToken = result.access_token || (result.tokens && result.tokens.access_token) || '';
            if (!accessToken) {
                throw new Error(result.detail || '登录失败，请重试');
            }
            (0, auth_1.saveTokens)(accessToken, result.refresh_token || (result.tokens && result.tokens.refresh_token) || '');
            const state = await (0, auth_1.loadAuthState)(true);
            if (state.mode !== 'authenticated' && state.mode !== 'dev') {
                throw new Error('登录状态校验失败，请重试');
            }
            const user = state.user;
            if (user && !user.grade_bound) {
                wx.reLaunch({ url: constants_1.PAGES.AUTH_GRADE_BIND });
                return;
            }
            wx.showToast({ title: '登录成功', icon: 'success' });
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
            const detail = (0, format_1.getErrorMessage)(error, '登录失败，请稍后重试');
            this.setData({ error: detail });
            wx.showToast({ title: detail, icon: 'none' });
        }
        finally {
            this.setData({ submitting: false });
        }
    },
    _timer: null,
});
