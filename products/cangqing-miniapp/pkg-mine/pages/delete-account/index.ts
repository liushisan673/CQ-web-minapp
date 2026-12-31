import { PAGES } from '../../../config/constants';
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { getErrorMessage, formatDateTime } from '../../../utils/format';
import { clearTokens, loadAuthState } from '../../../utils/auth';
import {
  deleteAccountRequest,
  deleteAccountWithdraw,
} from '../../../api/auth';
import type { UserInfo } from '../../../api/types';

Page({
  data: {
    themeClass: '',
    loading: true,
    error: '',
    user: {} as UserInfo,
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
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
    void this.load();
  },

  onShow() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
  },

  async load() {
    this.setData({ loading: true, error: '' });
    try {
      const state = await loadAuthState(true);
      if (state.mode === 'error') {
        throw new Error(state.errorText || '账号状态加载失败');
      }
      const user = state.user || ({} as UserInfo);
      this.setData({
        user,
        loading: false,
        pending: Boolean(user.deletion_pending),
        requestedLabel: formatDateTime(user.deletion_requested_at || ''),
        effectiveLabel: formatDateTime(user.deletion_effective_at || ''),
        phoneBound: Boolean(user.phone_bound),
        passwordUsable: Boolean(user.password_usable),
      });
    } catch (error) {
      this.setData({ loading: false, error: getErrorMessage(error, '账号状态加载失败') });
    }
  },

  startDelete() {
    this.setData({ reauthShow: true });
  },

  onReauthCancel() {
    this.setData({ reauthShow: false });
  },

  async onReauthSuccess(event: WechatMiniprogram.CustomEvent<{ reauth_token: string }>) {
    const token = String(event.detail && event.detail.reauth_token ? event.detail.reauth_token : '');
    this.setData({ reauthShow: false });
    if (!token) return;
    try {
      const result = await deleteAccountRequest(token);
      clearTokens();
      wx.showModal({
        title: '已提交注销申请',
        content: `冷静期 ${result.cooling_off_days} 天，期间可重新登录撤销；冷静期满后消费端个人数据按规则清理，Core 执行数据与财务/审计必要记录保留，不承诺彻底删除。`,
        showCancel: false,
        confirmText: '知道了',
        complete: () => {
          wx.reLaunch({ url: PAGES.LOGIN });
        },
      });
    } catch (error) {
      wx.showToast({ title: getErrorMessage(error, '注销申请失败'), icon: 'none' });
    }
  },

  async handleWithdraw() {
    if (this.data.withdrawing) return;
    this.setData({ withdrawing: true });
    try {
      await deleteAccountWithdraw();
      wx.showToast({ title: '已撤销注销申请', icon: 'success' });
      await this.load();
    } catch (error) {
      wx.showToast({ title: getErrorMessage(error, '撤销失败'), icon: 'none' });
    } finally {
      this.setData({ withdrawing: false });
    }
  },
});
