import { PAGES } from '../../../config/constants';
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { getErrorMessage } from '../../../utils/format';
import { loadAuthState, saveTokens } from '../../../utils/auth';
import { takeAuthRedirect, takePendingLoginTicket } from '../../../utils/auth-flow';
import {
  miniappPhoneComplete,
  sendPhoneCode,
  type MiniappLoginResponse,
} from '../../../api/auth';

Page({
  data: {
    themeClass: '',
    ticket: '',
    phone: '',
    code: '',
    devCode: '',
    purpose: 'login' as 'login' | 'register',
    cooldown: 0,
    sending: false,
    submitting: false,
    error: '',
  },

  onLoad() {
    this.setData({
      themeClass: getThemeClass(getThemeMode()),
      ticket: takePendingLoginTicket(),
    });
    if (!this.data.ticket) {
      this.setData({ error: '登录票据已失效，请返回登录页重新发起微信登录' });
    }
  },

  onShow() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
  },

  onUnload() {
    if (this._timer) {
      clearInterval(this._timer);
      this._timer = null;
    }
  },

  onPhoneInput(event: WechatMiniprogram.Input) {
    this.setData({ phone: String(event.detail.value || '') });
  },

  onCodeInput(event: WechatMiniprogram.Input) {
    this.setData({ code: String(event.detail.value || '') });
  },

  switchPurpose(event: WechatMiniprogram.TouchEvent) {
    const purpose = String(event.currentTarget.dataset.purpose || 'login');
    this.setData({ purpose: purpose === 'register' ? 'register' : 'login' });
  },

  startCooldown(seconds: number) {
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
      const result = await sendPhoneCode(phone, this.data.purpose);
      if (result.dev_code) {
        this.setData({ devCode: result.dev_code });
        wx.showToast({ title: `开发模式验证码：${result.dev_code}`, icon: 'none' });
      } else {
        this.setData({ devCode: '' });
        wx.showToast({ title: '验证码已发送', icon: 'none' });
      }
      this.startCooldown(60);
    } catch (error) {
      const detail = getErrorMessage(error, '验证码发送失败');
      this.setData({ error: detail });
      wx.showToast({ title: detail, icon: 'none' });
    } finally {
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
      const result: MiniappLoginResponse = await miniappPhoneComplete(
        this.data.ticket,
        phone,
        code,
        this.data.purpose,
      );
      const accessToken = result.access_token || (result.tokens && result.tokens.access_token) || '';
      if (!accessToken) {
        throw new Error(result.detail || '登录失败，请重试');
      }
      saveTokens(accessToken, result.refresh_token || (result.tokens && result.tokens.refresh_token) || '');
      const state = await loadAuthState(true);
      if (state.mode !== 'authenticated' && state.mode !== 'dev') {
        throw new Error('登录状态校验失败，请重试');
      }
      const user = state.user;
      if (user && !user.grade_bound) {
        wx.reLaunch({ url: PAGES.AUTH_GRADE_BIND });
        return;
      }
      wx.showToast({ title: '登录成功', icon: 'success' });
      const redirect = takeAuthRedirect();
      setTimeout(() => {
        if (redirect && redirect.startsWith('/pages/')) {
          wx.reLaunch({ url: redirect });
        } else {
          wx.reLaunch({ url: PAGES.HOME });
        }
      }, 300);
    } catch (error) {
      const detail = getErrorMessage(error, '登录失败，请稍后重试');
      this.setData({ error: detail });
      wx.showToast({ title: detail, icon: 'none' });
    } finally {
      this.setData({ submitting: false });
    }
  },

  _timer: null as ReturnType<typeof setInterval> | null,
});
