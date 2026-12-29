"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.registerDevice = registerDevice;
exports.listDevices = listDevices;
exports.removeDevice = removeDevice;
/** 设备信息登记与管理（B9-1 / migration 075；最小必要字段，服务端哈希存储） */
const request_1 = require("../utils/request");
function registerDevice(payload) {
    return (0, request_1.request)('/api/devices/register', {
        method: 'POST',
        data: { ...payload },
    });
}
function listDevices() {
    return (0, request_1.request)('/api/devices');
}
function removeDevice(deviceId) {
    return (0, request_1.request)(`/api/devices/${encodeURIComponent(deviceId)}`, {
        method: 'DELETE',
    });
}
