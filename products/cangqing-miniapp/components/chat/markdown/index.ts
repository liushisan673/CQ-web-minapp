import { MarkdownBlock, parseMarkdown } from '../../../utils/markdown';

Component({
  options: {
    styleIsolation: 'apply-shared',
  },
  properties: {
    content: {
      type: String,
      value: '',
    },
  },
  data: {
    blocks: [] as MarkdownBlock[],
  },
  observers: {
    content(value: string) {
      const blocks = parseMarkdown(String(value || ''));
      this.setData({ blocks });
    },
  },
  lifetimes: {
    attached() {
      const blocks = parseMarkdown(String(this.data.content || ''));
      if (blocks.length) {
        this.setData({ blocks });
      }
    },
  },
  methods: {
    handleCopyCode(event: WechatMiniprogram.TouchEvent) {
      const code = String(event.currentTarget.dataset.code || '');
      if (!code) {
        return;
      }
      wx.setClipboardData({
        data: code,
        fail: () => {
          wx.showToast({ title: '复制失败，请长按选择复制', icon: 'none' });
        },
      });
    },
  },
});
