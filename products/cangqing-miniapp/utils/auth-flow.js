"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.setPendingLoginTicket = setPendingLoginTicket;
exports.takePendingLoginTicket = takePendingLoginTicket;
exports.peekPendingLoginTicket = peekPendingLoginTicket;
exports.setAuthRedirect = setAuthRedirect;
exports.takeAuthRedirect = takeAuthRedirect;
/** 登录流程内存中转（login_ticket / 待跳转路径；不落 storage、不放 URL）。 */
let pendingLoginTicket = '';
let pendingRedirect = '';
function setPendingLoginTicket(ticket) {
    pendingLoginTicket = String(ticket || '');
}
function takePendingLoginTicket() {
    const value = pendingLoginTicket;
    pendingLoginTicket = '';
    return value;
}
function peekPendingLoginTicket() {
    return pendingLoginTicket;
}
function setAuthRedirect(path) {
    pendingRedirect = String(path || '');
}
function takeAuthRedirect() {
    const value = pendingRedirect;
    pendingRedirect = '';
    return value;
}
