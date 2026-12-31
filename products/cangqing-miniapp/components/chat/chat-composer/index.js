"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const agent_ui_1 = require("../../../config/agent-ui");
const constants_1 = require("../../../config/constants");
const PLACEHOLDER_DEFAULT = '描述你的学习问题或任务，例如：帮我讲解这道二次函数题…';
const PLACEHOLDER_STEER = '输入内容将作为插话发送到当前任务…';
Component({
    options: {
        styleIsolation: 'apply-shared',
    },
    properties: {
        hero: {
            type: Boolean,
            value: false,
        },
        attachments: {
            type: Array,
            value: [],
        },
        disabled: {
            type: Boolean,
            value: false,
        },
        sending: {
            type: Boolean,
            value: false,
        },
        stageHint: {
            type: String,
            value: '',
        },
    },
    data: {
        value: '',
        focused: false,
        levelIndex: 0,
        levelLabel: constants_1.REASONING_LEVELS[0].label,
        allowUploadFile: agent_ui_1.AGENT_UI_CONFIG.allowUploadFile,
        placeholder: PLACEHOLDER_DEFAULT,
    },
    observers: {
        'sending, disabled': function (sending, disabled) {
            const nextPlaceholder = sending ? PLACEHOLDER_STEER : PLACEHOLDER_DEFAULT;
            if (nextPlaceholder !== this.data.placeholder) {
                this.setData({ placeholder: nextPlaceholder });
            }
            if (disabled && !sending) {
                // 保留输入内容，仅禁用发送
            }
        },
    },
    methods: {
        handleInput(event) {
            this.setData({ value: event.detail.value || '' });
        },
        handleFocus() {
            this.setData({ focused: true });
        },
        handleBlur() {
            this.setData({ focused: false });
        },
        handleUpload() {
            if (this.data.disabled) {
                return;
            }
            this.triggerEvent('upload');
        },
        handleRemoveAttachment(event) {
            const index = Number(event.currentTarget.dataset.index);
            if (Number.isNaN(index)) {
                return;
            }
            this.triggerEvent('remove', { index });
        },
        handleCycleLevel() {
            if (this.data.disabled) {
                return;
            }
            const nextIndex = (this.data.levelIndex + 1) % constants_1.REASONING_LEVELS.length;
            this.setData({
                levelIndex: nextIndex,
                levelLabel: constants_1.REASONING_LEVELS[nextIndex].label,
            });
            this.triggerEvent('levelchange', { level: constants_1.REASONING_LEVELS[nextIndex].key });
        },
        handleStop() {
            if (!this.data.sending) {
                return;
            }
            this.triggerEvent('stop');
        },
        handleSend() {
            if (this.data.disabled) {
                return;
            }
            const text = String(this.data.value || '').trim();
            if (!text) {
                if (!this.data.sending) {
                    wx.showToast({ title: '请输入内容', icon: 'none' });
                }
                return;
            }
            const level = constants_1.REASONING_LEVELS[this.data.levelIndex].key;
            this.setData({ value: '' });
            if (this.data.sending) {
                this.triggerEvent('steer', { text, level });
            }
            else {
                this.triggerEvent('send', { text, level });
            }
        },
        /** 发送失败（未登录/创建会话失败）时由页面回填原文，避免用户输入丢失 */
        restoreValue(text) {
            if (!text)
                return;
            if (String(this.data.value || '').trim())
                return;
            this.setData({ value: text });
        },
    },
});
