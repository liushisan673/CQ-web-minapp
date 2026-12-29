"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const markdown_1 = require("../../../utils/markdown");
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
        blocks: [],
    },
    observers: {
        content(value) {
            const blocks = (0, markdown_1.parseMarkdown)(String(value || ''));
            this.setData({ blocks });
        },
    },
    lifetimes: {
        attached() {
            const blocks = (0, markdown_1.parseMarkdown)(String(this.data.content || ''));
            if (blocks.length) {
                this.setData({ blocks });
            }
        },
    },
    methods: {
        handleCopyCode(event) {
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
