"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.REASONING_LEVELS = exports.ERROR_TEXT = exports.STORAGE_KEYS = exports.PAGES = void 0;
/** 页面路径与本地存储键统一常量（M0） */
exports.PAGES = {
    HOME: '/pages/home/index',
    MINE: '/pages/mine/index',
    LOGIN: '/pages/login/index',
    NOT_FOUND: '/pages/not-found/index',
    SPACE_PROJECTS: '/pkg-space/pages/projects/index',
    SPACE_PROJECT: '/pkg-space/pages/project/index',
    SPACE_FILE_PREVIEW: '/pkg-space/pages/file-preview/index',
    SPACE_FILE_VERSIONS: '/pkg-space/pages/file-versions/index',
    SPACE_TRASH: '/pkg-space/pages/trash/index',
    AUTH_PHONE_BIND: '/pkg-auth/pages/phone-bind/index',
    AUTH_GRADE_BIND: '/pkg-auth/pages/grade-bind/index',
    MINE_SECURITY: '/pkg-mine/pages/account-security/index',
    MINE_PRIVACY: '/pkg-mine/pages/privacy/index',
    MINE_SETTINGS: '/pkg-mine/pages/settings/index',
    MINE_MINOR_MODE: '/pkg-mine/pages/minor-mode/index',
    MINE_DELETE_ACCOUNT: '/pkg-mine/pages/delete-account/index',
    MORE_MESSAGES: '/pkg-more/pages/messages/index',
    MORE_SCHEDULES: '/pkg-more/pages/schedules/index',
    CREDITS: '/pkg-credits/pages/credits/index',
    CREDITS_RECHARGE: '/pkg-credits/pages/recharge/index',
    CREDITS_ORDER_DETAIL: '/pkg-credits/pages/order-detail/index',
    CREDITS_MEMBER: '/pkg-credits/pages/member/index',
    CREDITS_CHECKIN: '/pkg-credits/pages/checkin/index',
};
exports.STORAGE_KEYS = {
    THEME: 'cq_mini_theme',
    LAST_PROJECT: 'cq_mini_last_project',
    ACTIVE_RUN: 'cq_mini_active_run',
    ACCESS_TOKEN: 'cq_mini_access_token',
    REFRESH_TOKEN: 'cq_mini_refresh_token',
    DEVICE_KEY: 'cq_mini_device_key',
};
exports.ERROR_TEXT = {
    NETWORK: '网络连接失败，请检查本地服务或网络后重试',
    TIMEOUT: '请求超时，请稍后重试',
    CONFIG: '当前环境未配置接口地址',
    AUTH_BLOCKED: '当前需要登录后使用',
    FEATURE_UNAVAILABLE: '该功能暂未开通，将在后续阶段接入',
};
exports.REASONING_LEVELS = [
    { key: 'auto', label: '自动' },
    { key: 'off', label: '关闭' },
    { key: 'low', label: '低' },
    { key: 'medium', label: '中' },
    { key: 'high', label: '高' },
];
