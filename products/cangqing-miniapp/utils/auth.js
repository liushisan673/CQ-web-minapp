"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.authStore = void 0;
exports.saveTokens = saveTokens;
exports.clearTokens = clearTokens;
exports.ensureLoggedIn = ensureLoggedIn;
exports.goLogin = goLogin;
exports.requireLogin = requireLogin;
exports.loadAuthState = loadAuthState;
/**
 * M0 身份守卫（不伪造登录态）：
 * - authenticated=true：真实用户
 * - auth_enabled=false 且未认证：本地开发身份（仅本地开发）
 * - auth_enabled=true 且未认证：待登录阻断态（M4 接入登录）
 * - 请求失败：错误态可重试，不渲染假用户
 */
const auth_1 = require("../api/auth");
const constants_1 = require("../config/constants");
const store_1 = require("./store");
const format_1 = require("./format");
const INITIAL_STATE = {
    mode: 'loading',
    userLabel: '',
    userSubLabel: '',
    user: null,
    errorText: '',
};
exports.authStore = (0, store_1.createStore)(INITIAL_STATE);
let inflight = null;
function resolveUserLabel(user) {
    if (!user) {
        return '已登录用户';
    }
    return user.display_name || user.masked_phone || user.username || (0, format_1.maskPhone)(user.mobile) || '已登录用户';
}
function resolveUserSubLabel(user) {
    if (!user) {
        return '';
    }
    const parts = [];
    const phone = user.masked_phone || (user.mobile ? (0, format_1.maskPhone)(user.mobile) : '');
    if (phone) {
        parts.push(phone);
    }
    if (user.grade_label) {
        parts.push(user.grade_label);
    }
    if (user.wechat_bound) {
        parts.push('已绑定微信');
    }
    if (!parts.length && user.role) {
        parts.push(user.role === 'admin' ? '管理员' : '成员');
    }
    return parts.join(' · ');
}
function mapResponse(me) {
    // 本地开发关闭认证开关（auth_enabled=false）时统一按 dev 身份处理，
    // 避免把 dev 占位用户当作真实账号触发年级门/账号安全接口。
    if (me.auth_enabled === false) {
        return {
            mode: 'dev',
            userLabel: '本地开发身份',
            userSubLabel: 'member',
            user: null,
            errorText: '',
        };
    }
    if (me.authenticated && me.user) {
        return {
            mode: 'authenticated',
            userLabel: resolveUserLabel(me.user),
            userSubLabel: resolveUserSubLabel(me.user),
            user: me.user,
            errorText: '',
        };
    }
    return {
        mode: 'blocked',
        userLabel: '',
        userSubLabel: constants_1.ERROR_TEXT.AUTH_BLOCKED,
        user: null,
        errorText: '',
    };
}
function saveTokens(accessToken, refreshToken) {
    try {
        if (accessToken) {
            wx.setStorageSync(constants_1.STORAGE_KEYS.ACCESS_TOKEN, accessToken);
        }
        if (refreshToken) {
            wx.setStorageSync(constants_1.STORAGE_KEYS.REFRESH_TOKEN, refreshToken);
        }
    }
    catch (error) {
        // 本地存储失败时由后续请求自然失败，不伪造登录态
    }
}
function clearTokens() {
    try {
        wx.removeStorageSync(constants_1.STORAGE_KEYS.ACCESS_TOKEN);
        wx.removeStorageSync(constants_1.STORAGE_KEYS.REFRESH_TOKEN);
    }
    catch (error) {
        // 忽略清理异常
    }
}
async function ensureLoggedIn() {
    const state = await loadAuthState(true);
    return state.mode === 'authenticated' || state.mode === 'dev';
}
function goLogin(redirectPath) {
    const suffix = redirectPath ? `?redirect=${encodeURIComponent(redirectPath)}` : '';
    wx.navigateTo({ url: `${constants_1.PAGES.LOGIN}${suffix}` });
}
/** 点击需要登录的功能时调用：已登录返回 true；未登录跳转独立登录页并返回 false */
async function requireLogin(redirectPath) {
    if (await ensureLoggedIn()) {
        return true;
    }
    goLogin(redirectPath);
    return false;
}
function loadAuthState(force = false) {
    const current = exports.authStore.get();
    if (!force && current.mode !== 'loading' && current.mode !== 'error') {
        return Promise.resolve(current);
    }
    if (inflight) {
        return inflight;
    }
    exports.authStore.set({ ...current, mode: 'loading', errorText: '' });
    inflight = (0, auth_1.fetchMe)()
        .then((me) => {
        const next = mapResponse(me);
        exports.authStore.set(next);
        return next;
    })
        .catch((error) => {
        const next = {
            mode: 'error',
            userLabel: '',
            userSubLabel: '',
            user: null,
            errorText: (0, format_1.getErrorMessage)(error, constants_1.ERROR_TEXT.NETWORK),
        };
        exports.authStore.set(next);
        return next;
    })
        .finally(() => {
        inflight = null;
    });
    return inflight;
}
