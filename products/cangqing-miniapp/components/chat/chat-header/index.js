"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const agent_ui_1 = require("../../../config/agent-ui");
const nav_1 = require("../../../utils/nav");
Component({
    options: {
        styleIsolation: 'apply-shared',
    },
    properties: {
        title: {
            type: String,
            value: '知题 AI',
        },
        subtitle: {
            type: String,
            value: '教育专用 AI 助手',
        },
        showBrandLogo: {
            type: Boolean,
            value: true,
        },
        showBack: {
            type: Boolean,
            value: false,
        },
        showHistory: {
            type: Boolean,
            value: true,
        },
        showNew: {
            type: Boolean,
            value: true,
        },
    },
    data: {
        metrics: (0, nav_1.getNavMetrics)(),
        showBotAvatar: agent_ui_1.AGENT_UI_CONFIG.showBotAvatar,
        showBotName: agent_ui_1.AGENT_UI_CONFIG.showBotName,
        allowMultiConversation: agent_ui_1.AGENT_UI_CONFIG.allowMultiConversation,
    },
    lifetimes: {
        attached() {
            this.setData({ metrics: (0, nav_1.getNavMetrics)() });
        },
    },
    methods: {
        handleBack() {
            this.triggerEvent('back');
        },
        handleHistory() {
            this.triggerEvent('history');
        },
        handleNewChat() {
            this.triggerEvent('newchat');
        },
    },
});
