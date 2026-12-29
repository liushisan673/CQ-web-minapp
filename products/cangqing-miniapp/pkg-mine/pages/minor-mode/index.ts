import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { loadAuthState } from '../../../utils/auth';
import type { UserInfo } from '../../../api/types';

Page({
  data: {
    themeClass: '',
    user: {} as UserInfo,
    loading: true,
  },

  onLoad() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
    void this.load();
  },

  onShow() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
  },

  async load() {
    try {
      const state = await loadAuthState(true);
      this.setData({ user: state.user || ({} as UserInfo), loading: false });
    } catch (error) {
      this.setData({ loading: false });
    }
  },

  handleDisabledTap() {
    wx.showToast({ title: '未成年模式规则待确认，暂未开通', icon: 'none' });
  },
});
