"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.ApiError = void 0;
exports.idempotencyKey = idempotencyKey;
exports.getStoredAccessToken = getStoredAccessToken;
exports.request = request;
/**
 * wx.request 封装（M0/M4）：
 * - 错误归一化 ApiError；Bearer 头自动携带
 * - 写操作自动生成 Idempotency-Key（重试复用同一键）
 * - 401 单飞 Refresh Token 轮换并重放原请求一次（并发共享同一 refresh Promise）
 * - 刷新失败清理本地令牌并回到登录流程；不打印 Token/手机号/验证码/敏感请求体
 */
const env_1 = require("../config/env");
const constants_1 = require("../config/constants");
class ApiError extends Error {
    constructor(message, status = 0, code, payload) {
        super(message);
        this.name = 'ApiError';
        this.status = status;
        this.code = code;
        this.payload = payload;
    }
}
exports.ApiError = ApiError;
const NO_REFRESH_PREFIXES = [
    '/api/auth/miniapp/session',
    '/api/auth/miniapp/refresh',
    '/api/auth/miniapp/phone/',
    '/api/auth/phone/',
    '/api/auth/password/login',
    '/api/auth/password/reset',
    '/api/auth/wechat/',
    '/api/auth/login',
    '/api/auth/register',
];
function idempotencyKey() {
    const random = Math.random().toString(36).slice(2, 10);
    return `cq-mini-${Date.now().toString(36)}-${random}`;
}
function getStoredAccessToken() {
    try {
        const token = wx.getStorageSync(constants_1.STORAGE_KEYS.ACCESS_TOKEN);
        return typeof token === 'string' ? token : '';
    }
    catch (error) {
        return '';
    }
}
function getOrCreateDeviceKey() {
    try {
        const existing = wx.getStorageSync(constants_1.STORAGE_KEYS.DEVICE_KEY);
        if (existing) {
            return String(existing);
        }
        const key = `mini-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
        wx.setStorageSync(constants_1.STORAGE_KEYS.DEVICE_KEY, key);
        return key;
    }
    catch (error) {
        return 'mini-local';
    }
}
function getStoredRefreshToken() {
    try {
        const token = wx.getStorageSync(constants_1.STORAGE_KEYS.REFRESH_TOKEN);
        return typeof token === 'string' ? token : '';
    }
    catch (error) {
        return '';
    }
}
function clearStoredTokens() {
    try {
        wx.removeStorageSync(constants_1.STORAGE_KEYS.ACCESS_TOKEN);
        wx.removeStorageSync(constants_1.STORAGE_KEYS.REFRESH_TOKEN);
    }
    catch (error) {
        // 忽略清理异常
    }
}
let refreshInflight = null;
/** 单飞刷新：并发 401 共享同一次 refresh，轮换后立即覆盖本地令牌。 */
function refreshAccessToken() {
    if (refreshInflight) {
        return refreshInflight;
    }
    const baseUrl = env_1.ENV_CONFIG.apiBaseUrl;
    const refreshToken = getStoredRefreshToken();
    if (!baseUrl || !refreshToken) {
        clearStoredTokens();
        return Promise.reject(new ApiError('登录状态已失效，请重新登录', 401, 'unauthorized'));
    }
    refreshInflight = new Promise((resolve, reject) => {
        wx.request({
            url: `${baseUrl.replace(/\/$/, '')}/api/auth/miniapp/refresh`,
            method: 'POST',
            data: { refresh_token: refreshToken },
            header: { Accept: 'application/json', 'Content-Type': 'application/json' },
            timeout: env_1.ENV_CONFIG.requestTimeoutMs,
            success: (res) => {
                const statusCode = res.statusCode || 0;
                const body = (res.data || {});
                if (statusCode >= 200 && statusCode < 300 && body.access_token) {
                    try {
                        wx.setStorageSync(constants_1.STORAGE_KEYS.ACCESS_TOKEN, body.access_token);
                        if (body.refresh_token) {
                            wx.setStorageSync(constants_1.STORAGE_KEYS.REFRESH_TOKEN, body.refresh_token);
                        }
                    }
                    catch (error) {
                        // 本地存储失败时仍返回令牌供本次请求重放
                    }
                    resolve(body.access_token);
                    return;
                }
                clearStoredTokens();
                reject(new ApiError('登录状态已失效，请重新登录', 401, 'unauthorized'));
            },
            fail: () => {
                reject(new ApiError(constants_1.ERROR_TEXT.NETWORK, 0, 'network_error'));
            },
        });
    }).finally(() => {
        refreshInflight = null;
    });
    return refreshInflight;
}
function shouldRefresh(path) {
    return !NO_REFRESH_PREFIXES.some((prefix) => path.startsWith(prefix));
}
function buildHeaders(options) {
    const method = options.method || 'GET';
    const headers = {
        Accept: 'application/json',
        ...(options.header || {}),
    };
    if (method !== 'GET' && !headers['Content-Type'] && typeof options.data !== 'string') {
        headers['Content-Type'] = 'application/json';
    }
    if (!headers['X-Device-Key']) {
        headers['X-Device-Key'] = getOrCreateDeviceKey();
    }
    if (options.withAuth !== false) {
        const token = getStoredAccessToken();
        if (token) {
            headers.Authorization = `Bearer ${token}`;
        }
    }
    if (method !== 'GET' && options.idempotency !== false && !headers['Idempotency-Key']) {
        headers['Idempotency-Key'] = idempotencyKey();
    }
    return headers;
}
function messageFromPayload(payload, statusCode) {
    const body = payload;
    if (body) {
        if (typeof body.detail === 'string' && body.detail.trim()) {
            return body.detail.trim();
        }
        if (body.detail && typeof body.detail === 'object' && !Array.isArray(body.detail)) {
            const obj = body.detail;
            if (typeof obj.message === 'string' && obj.message.trim()) {
                return obj.message.trim();
            }
            if (typeof obj.detail === 'string' && obj.detail.trim()) {
                return obj.detail.trim();
            }
        }
        if (Array.isArray(body.detail) && body.detail.length > 0) {
            const first = body.detail[0];
            if (first && typeof first.msg === 'string' && first.msg.trim()) {
                return first.msg.trim();
            }
            if (first && typeof first.message === 'string' && first.message.trim()) {
                return first.message.trim();
            }
        }
        if (typeof body.message === 'string' && body.message.trim()) {
            return body.message.trim();
        }
    }
    if (statusCode >= 500) {
        return '服务暂时不可用，请稍后重试';
    }
    if (statusCode === 404) {
        return '请求的接口不存在';
    }
    if (statusCode === 401) {
        return '登录状态已失效，请重新登录';
    }
    if (statusCode === 403) {
        return '暂无权限执行该操作';
    }
    if (statusCode === 429) {
        return '操作过于频繁，请稍后重试';
    }
    return `请求失败（${statusCode}）`;
}
function payloadCode(payload) {
    const body = payload;
    if (body && typeof body.code === 'string' && body.code) {
        return body.code;
    }
    if (body && body.detail && typeof body.detail === 'object' && !Array.isArray(body.detail)) {
        const detail = body.detail;
        if (typeof detail.code === 'string' && detail.code) {
            return detail.code;
        }
    }
    return undefined;
}
function request(path, options = {}) {
    const baseUrl = env_1.ENV_CONFIG.apiBaseUrl;
    if (!baseUrl) {
        return Promise.reject(new ApiError(constants_1.ERROR_TEXT.CONFIG, 0, 'config_missing'));
    }
    const url = `${baseUrl.replace(/\/$/, '')}${path.startsWith('/') ? path : `/${path}`}`;
    const method = options.method || 'GET';
    const headers = buildHeaders(options);
    return new Promise((resolve, reject) => {
        const send = (retried) => {
            wx.request({
                url,
                method: method,
                data: options.data,
                header: headers,
                timeout: options.timeoutMs ?? env_1.ENV_CONFIG.requestTimeoutMs,
                success: (res) => {
                    const statusCode = res.statusCode || 0;
                    if (statusCode >= 200 && statusCode < 300) {
                        resolve(res.data);
                        return;
                    }
                    if (statusCode === 401
                        && !retried
                        && options.withAuth !== false
                        && shouldRefresh(path)
                        && getStoredRefreshToken()) {
                        refreshAccessToken()
                            .then((token) => {
                            headers.Authorization = `Bearer ${token}`;
                            send(true);
                        })
                            .catch((refreshError) => {
                            reject(refreshError instanceof ApiError
                                ? refreshError
                                : new ApiError('登录状态已失效，请重新登录', 401, 'unauthorized'));
                        });
                        return;
                    }
                    if (statusCode === 401) {
                        clearStoredTokens();
                    }
                    const message = messageFromPayload(res.data, statusCode);
                    reject(new ApiError(message, statusCode, statusCode === 401 ? 'unauthorized' : payloadCode(res.data), res.data));
                },
                fail: (err) => {
                    const errMsg = (err && err.errMsg) || '';
                    const isTimeout = errMsg.toLowerCase().includes('timeout');
                    reject(new ApiError(isTimeout ? constants_1.ERROR_TEXT.TIMEOUT : constants_1.ERROR_TEXT.NETWORK, 0, isTimeout ? 'timeout' : 'network_error'));
                },
            });
        };
        send(false);
    });
}
