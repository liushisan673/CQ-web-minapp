"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const agent_ui_1 = require("../../../config/agent-ui");
Component({
    options: {
        styleIsolation: 'apply-shared',
    },
    data: {
        showBotAvatar: agent_ui_1.AGENT_UI_CONFIG.showBotAvatar,
        title: '今天想学点什么？',
        description: '直接描述你的问题或学习任务，知题 AI 会按你的年级自动匹配合适的讲解与资料。',
    },
});
