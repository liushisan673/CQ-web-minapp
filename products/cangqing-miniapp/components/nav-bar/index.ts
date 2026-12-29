import { PAGES } from '../../config/constants';
import { getNavMetrics, NavMetrics } from '../../utils/nav';

Component({
  options: {
    multipleSlots: true,
    styleIsolation: 'apply-shared',
  },
  properties: {
    title: {
      type: String,
      value: '',
    },
    subtitle: {
      type: String,
      value: '',
    },
    showBack: {
      type: Boolean,
      value: false,
    },
    rightText: {
      type: String,
      value: '',
    },
  },
  data: {
    metrics: getNavMetrics() as NavMetrics,
  },
  lifetimes: {
    attached() {
      this.setData({ metrics: getNavMetrics() });
    },
  },
  methods: {
    handleBack() {
      const pages = getCurrentPages();
      if (pages.length > 1) {
        wx.navigateBack();
        return;
      }
      wx.reLaunch({ url: PAGES.HOME });
    },
    handleRight() {
      this.triggerEvent('right');
    },
  },
});
