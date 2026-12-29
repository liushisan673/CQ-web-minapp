/**
 * Agent UI 样式基线能力开关（集中配置，不散落在业务代码）。
 * 依据 docs/CQ-Web-miniapp/minipp/页面样式.md 与 00-阶段总览 §2.2：
 * - 只落地知题真实能力：chatMode 固定 bot，不接入 model 模式/CloudBase/前端工具执行；
 * - 后端未就绪或平台不支持的能力（语音/图片/联网搜索）默认关闭隐藏；
 * - 首期规划的会话入口、上传入口、过程摘要先以界面骨架形式呈现，交互在 M1 接入。
 */
export interface AgentUiConfig {
  chatMode: 'bot';
  showBotAvatar: boolean;
  showBotName: boolean;
  allowWebSearch: boolean;
  allowUploadFile: boolean;
  allowUploadImage: boolean;
  allowPullRefresh: boolean;
  allowMultiConversation: boolean;
  showToolCallDetail: boolean;
  allowVoice: boolean;
  uploadMaxCount: number;
  uploadMaxSizeMb: number;
  uploadAcceptedTypes: string[];
}

export const AGENT_UI_CONFIG: AgentUiConfig = {
  chatMode: 'bot',
  showBotAvatar: true,
  showBotName: true,
  allowWebSearch: false,
  allowUploadFile: true,
  allowUploadImage: false,
  allowPullRefresh: true,
  allowMultiConversation: true,
  showToolCallDetail: true,
  allowVoice: false,
  uploadMaxCount: 5,
  uploadMaxSizeMb: 10,
  uploadAcceptedTypes: ['pdf', 'txt', 'doc', 'docx', 'ppt', 'pptx', 'xls', 'xlsx', 'csv'],
};
