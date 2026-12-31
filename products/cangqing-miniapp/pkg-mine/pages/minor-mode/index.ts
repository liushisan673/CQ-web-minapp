import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { loadAuthState } from '../../../utils/auth';
import type { UserInfo } from '../../../api/types';

Page({
  data: {
    themeClass: '',
    user: {} as UserInfo,
    loading: true,
    error: '',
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
        this.setData({ loading: false, error: state.errorText || '账号信息加载失败' });
        return;
      }
      this.setData({ user: state.user || ({} as UserInfo), loading: false });
    } catch (error) {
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
