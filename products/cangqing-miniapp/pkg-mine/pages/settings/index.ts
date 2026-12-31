import { PAGES } from '../../../config/constants';
import { clearTokens, loadAuthState } from '../../../utils/auth';
import { miniappLogout } from '../../../api/auth';
import {
  CqThemeMode,
  getThemeClass,
  getThemeLabel,
  getThemeMode,
  listThemeOptions,
  setThemeMode,
} from '../../../utils/theme';
import type { UserInfo } from '../../../api/types';

Page({
  data: {
    themeClass: '',
    themeLabel: getThemeLabel(getThemeMode()),
    user: {} as UserInfo,
    loading: true,
    error: '',
  },

  onLoad() {
    this.applyTheme();
  },

  onShow() {
    this.applyTheme();
    void this.load();
  },

  applyTheme() {
    const mode = getThemeMode();
    this.setData({
      themeClass: getThemeClass(mode),
      themeLabel: getThemeLabel(mode),
    });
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

  handleThemeTap() {
    const options = listThemeOptions();
    wx.showActionSheet({
      itemList: options.map((item) => item.label),
      success: (res) => {
        const selected = options[res.tapIndex];
        if (!selected) return;
        setThemeMode(selected.mode as CqThemeMode);
        this.applyTheme();
      },
    });
  },

  goPrivacy() {
    wx.navigateTo({ url: PAGES.MINE_PRIVACY });
  },

  goSecurity() {
    wx.navigateTo({ url: PAGES.MINE_SECURITY });
  },

  showAbout() {
    wx.showModal({
      title: '关于知题 AI',
      content: '知题 AI · 教育行业专用 AI 学习助手\n当前为小程序正式客户端，与网页端共用同一账号、数据与年级绑定。\n未就绪能力按阶段显示「暂未开通」。',
      showCancel: false,
      confirmText: '知道了',
    });
  },

  handleLogout() {
    wx.showModal({
      title: '退出登录？',
      content: '退出后需重新登录才能同步对话与学习记录。',
      confirmText: '退出登录',
      success: (res) => {
        if (!res.confirm) return;
        void miniappLogout().catch(() => null).then(() => {
          clearTokens();
          wx.reLaunch({ url: PAGES.LOGIN });
        });
      },
    });
  },
});
