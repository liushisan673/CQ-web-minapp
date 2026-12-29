import { AGENT_UI_CONFIG } from '../../../config/agent-ui';
import { getNavMetrics, NavMetrics } from '../../../utils/nav';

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
    metrics: getNavMetrics() as NavMetrics,
    showBotAvatar: AGENT_UI_CONFIG.showBotAvatar,
    showBotName: AGENT_UI_CONFIG.showBotName,
    allowMultiConversation: AGENT_UI_CONFIG.allowMultiConversation,
  },
  lifetimes: {
    attached() {
      this.setData({ metrics: getNavMetrics() });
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
