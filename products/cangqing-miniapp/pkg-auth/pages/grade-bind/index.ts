import { PAGES } from '../../../config/constants';
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { getErrorMessage } from '../../../utils/format';
import { loadAuthState } from '../../../utils/auth';
import { takeAuthRedirect } from '../../../utils/auth-flow';
import { fetchConsumerProfile, updateConsumerGrade } from '../../../api/auth';

Page({
  data: {
    themeClass: '',
    loading: true,
    saving: false,
    error: '',
    grade: '',
    gradeLabel: '',
    options: [] as Array<{ value: string; label: string }>,
    labels: [] as string[],
    index: 0,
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
      const profile = await fetchConsumerProfile();
      const options = profile.grade_options || [];
      const currentIndex = Math.max(0, options.findIndex((item) => item.value === profile.grade));
      const selected = options[currentIndex] || options[0];
      this.setData({
        loading: false,
        options,
        labels: options.map((item) => item.label),
        index: currentIndex,
        grade: selected ? selected.value : '',
        gradeLabel: selected ? selected.label : '',
      });
    } catch (error) {
      this.setData({ loading: false, error: getErrorMessage(error, '年级选项加载失败') });
    }
  },

  onPickerChange(event: WechatMiniprogram.PickerChange) {
    const index = Number(event.detail.value) || 0;
    const selected = this.data.options[index];
    if (!selected) {
      return;
    }
    this.setData({ index, grade: selected.value, gradeLabel: selected.label, error: '' });
  },

  async handleSave() {
    if (this.data.saving) {
      return;
    }
    if (!this.data.grade) {
      this.setData({ error: '请选择当前年级' });
      return;
    }
    this.setData({ saving: true, error: '' });
    try {
      await updateConsumerGrade(this.data.grade);
      await loadAuthState(true);
      wx.showToast({ title: '年级已绑定', icon: 'success' });
      const redirect = takeAuthRedirect();
      setTimeout(() => {
        if (redirect && redirect.startsWith('/pages/')) {
          wx.reLaunch({ url: redirect });
        } else {
          wx.reLaunch({ url: PAGES.HOME });
        }
      }, 300);
    } catch (error) {
      const detail = getErrorMessage(error, '保存失败，请重试');
      this.setData({ error: detail });
      wx.showToast({ title: detail, icon: 'none' });
    } finally {
      this.setData({ saving: false });
    }
  },

  handleBackHome() {
    wx.reLaunch({ url: PAGES.HOME });
  },
});
