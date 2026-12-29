"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.fetchMe = fetchMe;
exports.getWechatLoginCode = getWechatLoginCode;
exports.miniappOneClickLogin = miniappOneClickLogin;
exports.miniappPhoneComplete = miniappPhoneComplete;
exports.miniappPhoneLogin = miniappPhoneLogin;
exports.miniappPhoneRegister = miniappPhoneRegister;
exports.sendPhoneCode = sendPhoneCode;
exports.passwordLogin = passwordLogin;
exports.passwordReset = passwordReset;
exports.passwordSet = passwordSet;
exports.reauthSendCode = reauthSendCode;
exports.reauthVerify = reauthVerify;
exports.fetchIdentities = fetchIdentities;
exports.unbindIdentity = unbindIdentity;
exports.miniappBind = miniappBind;
exports.phoneChange = phoneChange;
exports.deleteAccountRequest = deleteAccountRequest;
exports.deleteAccountWithdraw = deleteAccountWithdraw;
exports.miniappLogout = miniappLogout;
exports.fetchAuthSessions = fetchAuthSessions;
exports.revokeAuthSession = revokeAuthSession;
exports.revokeOtherSessions = revokeOtherSessions;
exports.fetchConsumerProfile = fetchConsumerProfile;
exports.updateConsumerGrade = updateConsumerGrade;
/** 身份探测、小程序登录与账号安全接口（M4 / B1 收尾 migration 074） */
const request_1 = require("../utils/request");
function fetchMe() {
    return (0, request_1.request)('/api/auth/me', { method: 'GET' });
}
function getWechatLoginCode() {
    return new Promise((resolve, reject) => {
        wx.login({
            success: (res) => {
                if (res.code) {
                    resolve(res.code);
                }
                else {
                    reject(new Error('获取微信登录凭证失败'));
                }
            },
            fail: () => {
                reject(new Error('获取微信登录凭证失败'));
            },
        });
    });
}
/** 小程序微信一键登录/注册（头像 + 微信昵称 + 手机号 → 绑定到统一 user_id，返回 Bearer 令牌） */
function miniappOneClickLogin(payload) {
    return (0, request_1.request)('/api/auth/miniapp/session', {
        method: 'POST',
        data: {
            code: payload.code,
            ...(payload.phone_code ? { phone_code: payload.phone_code } : {}),
            ...(payload.dev_phone ? { dev_phone: payload.dev_phone } : {}),
            ...(payload.nickname ? { nickname: payload.nickname } : {}),
            ...(payload.avatar_url ? { avatar_url: payload.avatar_url } : {}),
        },
        withAuth: false,
        timeoutMs: 20000,
    });
}
function miniappPhoneComplete(loginTicket, phone, code, purpose = 'login') {
    return (0, request_1.request)('/api/auth/miniapp/phone/complete', {
        method: 'POST',
        data: { login_ticket: loginTicket, phone, code, purpose },
        withAuth: false,
    });
}
function miniappPhoneLogin(phone, code) {
    return (0, request_1.request)('/api/auth/miniapp/phone/login', {
        method: 'POST',
        data: { phone, code },
        withAuth: false,
    });
}
function miniappPhoneRegister(phone, code, displayName) {
    return (0, request_1.request)('/api/auth/miniapp/phone/register', {
        method: 'POST',
        data: { phone, code, ...(displayName ? { display_name: displayName } : {}) },
        withAuth: false,
    });
}
function sendPhoneCode(phone, purpose) {
    return (0, request_1.request)('/api/auth/phone/send-code', {
        method: 'POST',
        data: { phone, purpose },
        withAuth: false,
    });
}
function passwordLogin(phone, password) {
    return (0, request_1.request)('/api/auth/password/login', {
        method: 'POST',
        data: { phone, password, client: 'miniapp' },
        withAuth: false,
    });
}
function passwordReset(phone, code, newPassword) {
    return (0, request_1.request)('/api/auth/password/reset', {
        method: 'POST',
        data: { phone, code, new_password: newPassword },
        withAuth: false,
    });
}
function passwordSet(password, reauthToken) {
    return (0, request_1.request)('/api/auth/password/set', {
        method: 'POST',
        data: { password, reauth_token: reauthToken },
    });
}
function reauthSendCode() {
    return (0, request_1.request)('/api/auth/reauth/send-code', {
        method: 'POST',
        data: {},
    });
}
function reauthVerify(body) {
    return (0, request_1.request)('/api/auth/reauth/verify', {
        method: 'POST',
        data: body,
    });
}
function fetchIdentities() {
    return (0, request_1.request)('/api/auth/identities');
}
function unbindIdentity(identityId, reauthToken) {
    return (0, request_1.request)(`/api/auth/identities/${encodeURIComponent(identityId)}`, {
        method: 'DELETE',
        data: { reauth_token: reauthToken },
        header: { 'X-Reauth-Token': reauthToken },
    });
}
function miniappBind(code) {
    return (0, request_1.request)('/api/auth/miniapp/bind', {
        method: 'POST',
        data: code ? { code } : {},
    });
}
function phoneChange(newPhone, code, reauthToken) {
    return (0, request_1.request)('/api/auth/phone/change', {
        method: 'POST',
        data: { new_phone: newPhone, code, reauth_token: reauthToken },
    });
}
function deleteAccountRequest(reauthToken) {
    return (0, request_1.request)('/api/auth/account/delete/request', {
        method: 'POST',
        data: { reauth_token: reauthToken },
    });
}
function deleteAccountWithdraw() {
    return (0, request_1.request)('/api/auth/account/delete/withdraw', {
        method: 'POST',
        data: {},
    });
}
function miniappLogout() {
    return (0, request_1.request)('/api/auth/miniapp/logout', {
        method: 'POST',
        data: {},
    });
}
function fetchAuthSessions() {
    return (0, request_1.request)('/api/auth/sessions');
}
function revokeAuthSession(sessionId) {
    return (0, request_1.request)(`/api/auth/sessions/${encodeURIComponent(sessionId)}`, {
        method: 'DELETE',
    });
}
function revokeOtherSessions() {
    return (0, request_1.request)('/api/auth/sessions/revoke-others', {
        method: 'POST',
        data: {},
    });
}
function fetchConsumerProfile() {
    return (0, request_1.request)('/api/consumer/profile');
}
function updateConsumerGrade(grade) {
    return (0, request_1.request)('/api/consumer/profile', {
        method: 'PUT',
        data: { grade },
    });
}
