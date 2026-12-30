"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.getBillingAccount = getBillingAccount;
exports.getBillingBalance = getBillingBalance;
exports.getBillingLots = getBillingLots;
exports.getBillingTransactions = getBillingTransactions;
exports.getBillingUsage = getBillingUsage;
exports.getBillingRunBill = getBillingRunBill;
exports.getBillingPackages = getBillingPackages;
exports.createBillingOrder = createBillingOrder;
exports.listBillingOrders = listBillingOrders;
exports.getBillingOrder = getBillingOrder;
exports.payBillingOrder = payBillingOrder;
exports.getBillingPayment = getBillingPayment;
exports.cancelBillingOrder = cancelBillingOrder;
exports.sendMockBillingCallback = sendMockBillingCallback;
exports.listBillingRefunds = listBillingRefunds;
exports.createBillingRefund = createBillingRefund;
exports.cancelBillingRefund = cancelBillingRefund;
exports.getBillingMember = getBillingMember;
exports.getBillingCheckinStatus = getBillingCheckinStatus;
exports.postBillingCheckin = postBillingCheckin;
exports.listBillingCheckins = listBillingCheckins;
/** 消费端计费自助接口（W4 B5-1/B5-2/B5-3；仅 /api/billing/* 非运营路径，只认登录会话）。 */
const request_1 = require("../utils/request");
function getBillingAccount() {
    return (0, request_1.request)('/api/billing/account');
}
function getBillingBalance() {
    return (0, request_1.request)('/api/billing/balance');
}
function getBillingLots(page = 1, pageSize = 20) {
    return (0, request_1.request)(`/api/billing/lots?page=${page}&page_size=${pageSize}`);
}
function getBillingTransactions(page = 1, pageSize = 20) {
    return (0, request_1.request)(`/api/billing/transactions?page=${page}&page_size=${pageSize}`);
}
function getBillingUsage(page = 1, pageSize = 20) {
    return (0, request_1.request)(`/api/billing/usage?page=${page}&page_size=${pageSize}`);
}
function getBillingRunBill(contextId) {
    return (0, request_1.request)(`/api/billing/runs/${encodeURIComponent(contextId)}`);
}
function getBillingPackages(client = 'miniapp') {
    return (0, request_1.request)(`/api/billing/packages?client=${client}`);
}
function createBillingOrder(packageId, clientType = 'miniapp', channel) {
    const data = { package_id: packageId, client_type: clientType };
    if (channel) {
        data.channel = channel;
    }
    return (0, request_1.request)('/api/billing/orders', { method: 'POST', data });
}
function listBillingOrders(page = 1, pageSize = 20, status) {
    const query = status ? `&status=${encodeURIComponent(status)}` : '';
    return (0, request_1.request)(`/api/billing/orders?page=${page}&page_size=${pageSize}${query}`);
}
function getBillingOrder(orderId) {
    return (0, request_1.request)(`/api/billing/orders/${encodeURIComponent(orderId)}`);
}
function payBillingOrder(orderId, channel) {
    return (0, request_1.request)(`/api/billing/orders/${encodeURIComponent(orderId)}/pay`, {
        method: 'POST',
        data: { channel: channel || '' },
    });
}
function getBillingPayment(transactionId) {
    return (0, request_1.request)(`/api/billing/payments/${encodeURIComponent(transactionId)}`);
}
function cancelBillingOrder(orderId) {
    return (0, request_1.request)(`/api/billing/orders/${encodeURIComponent(orderId)}/cancel`, { method: 'POST', data: {} });
}
function sendMockBillingCallback(payload) {
    return (0, request_1.request)('/api/billing/payments/callback/mock', { method: 'POST', data: payload });
}
function listBillingRefunds(page = 1, pageSize = 20) {
    return (0, request_1.request)(`/api/billing/refunds?page=${page}&page_size=${pageSize}`);
}
function createBillingRefund(orderId, reason) {
    return (0, request_1.request)('/api/billing/refunds', {
        method: 'POST',
        data: { order_id: orderId, reason },
    });
}
function cancelBillingRefund(refundId, reason = '') {
    return (0, request_1.request)(`/api/billing/refunds/${encodeURIComponent(refundId)}/cancel`, {
        method: 'POST',
        data: { reason },
    });
}
function getBillingMember() {
    return (0, request_1.request)('/api/billing/member');
}
function getBillingCheckinStatus() {
    return (0, request_1.request)('/api/billing/checkin');
}
function postBillingCheckin() {
    return (0, request_1.request)('/api/billing/checkin', { method: 'POST', data: {} });
}
function listBillingCheckins(page = 1, pageSize = 20) {
    return (0, request_1.request)(`/api/billing/checkins?page=${page}&page_size=${pageSize}`);
}
