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
    /** 为 true 时不执行默认返回，仅触发 back 事件由页面自行处理 */
    customBack: {
      type: Boolean,
      value: false,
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
      if (this.data.customBack) {
        this.triggerEvent('back');
        return;
      }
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
