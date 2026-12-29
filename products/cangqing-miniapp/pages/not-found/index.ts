import { PAGES } from '../../config/constants';
import { getThemeClass, getThemeMode } from '../../utils/theme';

Page({
  data: {
    themeClass: '',
  },

  onShow() {
    this.applyTheme();
  },

  applyTheme() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
  },

  handleBackHome() {
    wx.reLaunch({ url: PAGES.HOME });
  },
});
