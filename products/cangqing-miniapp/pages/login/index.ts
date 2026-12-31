import { PAGES } from '../../config/constants';
import { ENV_CONFIG } from '../../config/env';
import { getThemeClass, getThemeMode } from '../../utils/theme';
import { clearTokens, loadAuthState, saveTokens } from '../../utils/auth';
import {
  getWechatLoginCode,
  miniappOneClickLogin,
  miniappPhoneLogin,
  miniappPhoneRegister,
  passwordLogin,
  passwordReset,
  sendPhoneCode,
  type MiniappLoginResponse,
} from '../../api/auth';
import {
  PRIVACY_DOC_TYPES,
  acceptConsent,
  getCurrentDocument,
} from '../../api/privacy';
import { ApiError } from '../../utils/request';
import { getErrorMessage } from '../../utils/format';
import { safeRedirectPath, setAuthRedirect, setPendingLoginTicket } from '../../utils/auth-flow';

Page({
  data: {
    themeClass: '',
    avatarUrl: '',
    nickname: '',
    phoneCode: '',
    phoneAuthorized: false,
    agreed: false,
    loading: false,
    error: '',
    /** 仅开发环境显示：本地未配置微信小程序凭据时用联调手机号完成一键登录 */
    isDevelop: ENV_CONFIG.envVersion === 'develop',
    devPhone: '',
    showOtp: false,
    otpMode: 'login' as 'login' | 'register' | 'password' | 'reset',
    otpPhone: '',
    otpCode: '',
    otpPassword: '',
    otpConfirmPassword: '',
    otpDevCode: '',
    otpCooldown: 0,
    otpSending: false,
    otpSubmitting: false,
    agreementShow: false,
    agreementTitle: '',
    agreementMeta: '',
    agreementContent: '',
  },

  onLoad(options: Record<string, string | undefined>) {
    this._redirect = options && options.redirect ? decodeURIComponent(options.redirect) : '';
    this.applyTheme();
  },

  onShow() {
    this.applyTheme();
  },

  applyTheme() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
  },

  onChooseAvatar(event: WechatMiniprogram.CustomEvent<{ avatarUrl?: string }>) {
    const avatarUrl = String(event.detail.avatarUrl || '');
    if (avatarUrl) {
      this.setData({ avatarUrl });
    }
  },

  onNicknameInput(event: WechatMiniprogram.CustomEvent<{ value: string }>) {
    this.setData({ nickname: String(event.detail.value || '') });
  },

  onNicknameBlur(event: WechatMiniprogram.CustomEvent<{ value: string }>) {
    const value = String(event.detail.value || '').trim();
    if (value !== this.data.nickname) {
      this.setData({ nickname: value });
    }
  },

  onGetPhoneNumber(event: WechatMiniprogram.CustomEvent<{ code?: string; errMsg?: string }>) {
    const detail = event.detail || {};
    if (detail.code) {
      this.setData({ phoneCode: detail.code, phoneAuthorized: true, error: '' });
      return;
    }
    const errMsg = String(detail.errMsg || '');
    if (errMsg) {
      wx.showToast({ title: '需要授权手机号后才能登录', icon: 'none' });
    }
  },

  onDevPhoneInput(event: WechatMiniprogram.Input) {
    this.setData({ devPhone: String(event.detail.value || '') });
  },

  toggleAgree() {
    this.setData({ agreed: !this.data.agreed });
  },

  async openAgreement(event: WechatMiniprogram.TouchEvent) {
    const type = String(event.currentTarget.dataset.type || 'terms');
    const docType = type === 'privacy' ? 'privacy_policy' : 'user_agreement';
    const title = type === 'privacy' ? '隐私政策' : '用户服务协议';
    try {
      const result = await getCurrentDocument(docType);
      const doc = result.document;
      this.setData({
        agreementShow: true,
        agreementTitle: doc.title || title,
        agreementMeta: `版本 ${doc.version} · 生效时间 ${doc.effective_at || '—'}`,
        agreementContent: doc.content || '',
      });
    } catch (error) {
      wx.showModal({
        title,
        content: '协议文本暂未开通：运营端尚未发布当前生效版本，暂不展示占位文本。',
        showCancel: false,
        confirmText: '知道了',
      });
    }
  },

  closeAgreement() {
    this.setData({ agreementShow: false });
  },

  noop() {},

  async applyLoginResult(result: MiniappLoginResponse) {
    if (result.need_phone_verification && result.login_ticket) {
      setPendingLoginTicket(result.login_ticket);
      setAuthRedirect(this._redirect || '');
      wx.navigateTo({ url: PAGES.AUTH_PHONE_BIND });
      return;
    }
    const accessToken = result.access_token || (result.tokens && result.tokens.access_token) || '';
    const refreshToken = result.refresh_token || (result.tokens && result.tokens.refresh_token) || '';
    if (!accessToken) {
      throw new Error(result.detail || '登录服务暂未开通，请稍后重试');
    }
    saveTokens(accessToken, refreshToken);
    const state = await loadAuthState(true);
    if (state.mode !== 'authenticated' && state.mode !== 'dev') {
      clearTokens();
      throw new Error('登录状态校验失败，请重试');
    }
    await this.recordConsentsBestEffort();
    const user = state.user;
    if (user && !user.grade_bound) {
      if (this._redirect) {
        setAuthRedirect(this._redirect);
      }
      wx.reLaunch({ url: PAGES.AUTH_GRADE_BIND });
      return;
    }
    wx.showToast({ title: '登录成功', icon: 'success' });
    setTimeout(() => this.finishLogin(), 400);
  },

  async recordConsentsBestEffort() {
    try {
      await Promise.allSettled(PRIVACY_DOC_TYPES.map(async (item) => {
        const current = await getCurrentDocument(item.type);
        if (current.document && current.document.version) {
          await acceptConsent(item.type, current.document.version, 'miniapp');
        }
      }));
    } catch (error) {
      // 协议未发布或接受失败不阻断登录
    }
  },

  toggleOtp() {
    this.setData({ showOtp: !this.data.showOtp, error: '' });
  },

  setOtpMode(event: WechatMiniprogram.TouchEvent) {
    const mode = String(event.currentTarget.dataset.mode || 'login');
    const next = mode === 'register' || mode === 'password' || mode === 'reset' ? mode : 'login';
    this.setData({ otpMode: next, error: '' });
  },

  onOtpPhoneInput(event: WechatMiniprogram.Input) {
    this.setData({ otpPhone: String(event.detail.value || '') });
  },

  onOtpCodeInput(event: WechatMiniprogram.Input) {
    this.setData({ otpCode: String(event.detail.value || '') });
  },

  onOtpPasswordInput(event: WechatMiniprogram.Input) {
    this.setData({ otpPassword: String(event.detail.value || '') });
  },

  onOtpConfirmPasswordInput(event: WechatMiniprogram.Input) {
    this.setData({ otpConfirmPassword: String(event.detail.value || '') });
  },

  startOtpCooldown(seconds: number) {
    if (this._otpTimer) {
      clearInterval(this._otpTimer);
    }
    this.setData({ otpCooldown: seconds });
    this._otpTimer = setInterval(() => {
      const next = Math.max(0, Number(this.data.otpCooldown) - 1);
      this.setData({ otpCooldown: next });
      if (next <= 0 && this._otpTimer) {
        clearInterval(this._otpTimer);
        this._otpTimer = null;
      }
    }, 1000);
  },

  async handleOtpSendCode() {
    if (!this.data.agreed) {
      wx.showToast({ title: '请先阅读并同意用户协议和隐私政策', icon: 'none' });
      return;
    }
    const phone = String(this.data.otpPhone || '').trim();
    if (!/^1[3-9]\d{9}$/.test(phone)) {
      wx.showToast({ title: '请输入正确的中国大陆手机号', icon: 'none' });
      return;
    }
    if (this.data.otpSending || this.data.otpCooldown > 0) {
      return;
    }
    this.setData({ otpSending: true, error: '' });
    try {
      const purpose = this.data.otpMode === 'register'
        ? 'register'
        : this.data.otpMode === 'reset' ? 'reset_password' : 'login';
      const result = await sendPhoneCode(phone, purpose);
      if (result.dev_code) {
        this.setData({ otpDevCode: result.dev_code });
        wx.showToast({ title: `开发模式验证码：${result.dev_code}`, icon: 'none' });
      } else {
        this.setData({ otpDevCode: '' });
        wx.showToast({ title: '验证码已发送', icon: 'none' });
      }
      this.startOtpCooldown(60);
    } catch (error) {
      const detail = getErrorMessage(error, '验证码发送失败');
      this.setData({ error: detail });
      wx.showToast({ title: detail, icon: 'none' });
    } finally {
      this.setData({ otpSending: false });
    }
  },

  async handleOtpSubmit() {
    if (!this.data.agreed) {
      wx.showToast({ title: '请先阅读并同意用户协议和隐私政策', icon: 'none' });
      return;
    }
    const phone = String(this.data.otpPhone || '').trim();
    const code = String(this.data.otpCode || '').trim();
    if (!/^1[3-9]\d{9}$/.test(phone)) {
      this.setData({ error: '请输入正确的中国大陆手机号' });
      return;
    }
    if (this.data.otpMode !== 'password' && this.data.otpMode !== 'reset' && !code) {
      this.setData({ error: '请输入短信验证码' });
      return;
    }
    if (this.data.otpMode === 'reset') {
      if (!code) {
        this.setData({ error: '请输入短信验证码' });
        return;
      }
      if (String(this.data.otpPassword || '').length < 6) {
        this.setData({ error: '新密码至少 6 位' });
        return;
      }
      if (this.data.otpPassword !== this.data.otpConfirmPassword) {
        this.setData({ error: '两次输入的新密码不一致' });
        return;
      }
    }
    if (this.data.otpMode === 'password' && !String(this.data.otpPassword || '')) {
      this.setData({ error: '请输入密码' });
      return;
    }
    if (this.data.otpSubmitting) {
      return;
    }
    this.setData({ otpSubmitting: true, error: '' });
    try {
      if (this.data.otpMode === 'reset') {
        await passwordReset(phone, code, String(this.data.otpPassword || ''));
        wx.showToast({ title: '密码已重置，请使用新密码登录', icon: 'none' });
        this.setData({
          otpMode: 'password',
          otpCode: '',
          otpDevCode: '',
          otpConfirmPassword: '',
        });
        return;
      }
      const result = this.data.otpMode === 'password'
        ? await passwordLogin(phone, String(this.data.otpPassword || ''))
        : this.data.otpMode === 'register'
          ? await miniappPhoneRegister(phone, code, String(this.data.nickname || '').trim() || undefined)
          : await miniappPhoneLogin(phone, code);
      await this.applyLoginResult(result);
    } catch (error) {
      const detail = getErrorMessage(error, '登录失败，请稍后重试');
      this.setData({ error: detail });
      wx.showToast({ title: detail, icon: 'none' });
    } finally {
      this.setData({ otpSubmitting: false });
    }
  },

  async handleLogin() {
    if (this.data.loading) {
      return;
    }
    const nickname = String(this.data.nickname || '').trim();
    if (!this.data.agreed) {
      wx.showToast({ title: '请先阅读并同意用户使用协议和隐私政策', icon: 'none' });
      return;
    }
    if (!nickname) {
      wx.showToast({ title: '请填写或获取微信昵称', icon: 'none' });
      return;
    }
    const devPhone = String(this.data.devPhone || '').trim();
    const devPhoneValid = this.data.isDevelop && /^1[3-9]\d{9}$/.test(devPhone);
    if (!this.data.phoneCode && !devPhoneValid) {
      if (this.data.isDevelop) {
        wx.showToast({ title: '请授权手机号，或在开发环境填写联调手机号', icon: 'none' });
      } else {
        wx.showToast({ title: '请先授权手机号', icon: 'none' });
      }
      return;
    }
    this.setData({ loading: true, error: '' });
    try {
      const code = await getWechatLoginCode();
      const result = await miniappOneClickLogin({
        code,
        ...(this.data.phoneCode ? { phone_code: this.data.phoneCode } : {}),
        ...(devPhoneValid ? { dev_phone: devPhone } : {}),
        nickname,
        avatar_url: this.data.avatarUrl,
      });
      await this.applyLoginResult(result);
    } catch (error) {
      let detail = getErrorMessage(error, '登录失败，请稍后重试');
      if (error instanceof ApiError && (error.status === 404 || error.status === 501)) {
        detail = '登录服务暂未开通，请稍后重试';
      }
      this.setData({ error: detail });
      wx.showToast({ title: detail, icon: 'none' });
    } finally {
      this.setData({ loading: false });
    }
  },

  finishLogin() {
    const redirect = safeRedirectPath(this._redirect);
    if (redirect) {
      wx.reLaunch({ url: redirect });
      return;
    }
    const pages = getCurrentPages();
    if (pages.length > 1) {
      wx.navigateBack();
      return;
    }
    wx.reLaunch({ url: PAGES.HOME });
  },

  onUnload() {
    if (this._otpTimer) {
      clearInterval(this._otpTimer);
      this._otpTimer = null;
    }
  },

  _redirect: '',
  _otpTimer: null as ReturnType<typeof setInterval> | null,
});
