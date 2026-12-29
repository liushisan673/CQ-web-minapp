"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
/** 首页公告弹窗（M6）：仅展示后端返回的展示中且 popup_enabled=true 的最新一条未读公告。 */
const theme_1 = require("../../utils/theme");
Component({
    options: {
        styleIsolation: 'apply-shared',
    },
    properties: {
        visible: {
            type: Boolean,
            value: false,
        },
        announcement: {
            type: Object,
            value: undefined,
        },
        themeClass: {
            type: String,
            value: '',
        },
    },
    data: {
        resolvedThemeClass: '',
        levelLabel: '公告',
        levelClass: 'is-info',
    },
    observers: {
        'announcement': function (item) {
            const level = item && item.level ? item.level : 'info';
            const levelLabel = level === 'warning' ? '重要提醒' : (level === 'notice' ? '通知' : '公告');
            this.setData({ levelLabel, levelClass: `is-${level}` });
        },
        'visible, themeClass': function (visible, themeClass) {
            if (visible) {
                this.setData({ resolvedThemeClass: themeClass || (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
            }
        },
    },
    methods: {
        handleAcknowledge() {
            const item = this.data.announcement;
            if (!item || !item.announcement_id) {
                return;
            }
            this.triggerEvent('close', { announcementId: item.announcement_id });
        },
        handleMaskTap() {
            this.handleAcknowledge();
        },
        noop() {
            // 阻止点击内容区透传关闭
        },
    },
});
