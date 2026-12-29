"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.listAnnouncements = listAnnouncements;
exports.getAnnouncement = getAnnouncement;
exports.getPopupAnnouncement = getPopupAnnouncement;
exports.readAnnouncement = readAnnouncement;
exports.readAllAnnouncements = readAllAnnouncements;
exports.listNotifications = listNotifications;
exports.getNotification = getNotification;
exports.readNotification = readNotification;
exports.readAllNotifications = readAllNotifications;
exports.getUnreadCount = getUnreadCount;
/** 消息中心：公告与个人通知（B4 统一通知服务；与网页端共用已读状态） */
const request_1 = require("../utils/request");
function listAnnouncements(page = 1, pageSize = 20, client = 'miniapp') {
    return (0, request_1.request)(`/api/announcements?client=${client}&page=${page}&page_size=${pageSize}`);
}
function getAnnouncement(announcementId, client = 'miniapp') {
    return (0, request_1.request)(`/api/announcements/${encodeURIComponent(announcementId)}?client=${client}`);
}
function getPopupAnnouncement(client = 'miniapp') {
    return (0, request_1.request)(`/api/announcements/popup?client=${client}`);
}
function readAnnouncement(announcementId, client = 'miniapp') {
    return (0, request_1.request)(`/api/announcements/${encodeURIComponent(announcementId)}/read?client=${client}`, { method: 'POST' });
}
function readAllAnnouncements(client = 'miniapp') {
    return (0, request_1.request)(`/api/announcements/read-all?client=${client}`, {
        method: 'POST',
    });
}
function listNotifications(status = 'all', page = 1, pageSize = 20) {
    return (0, request_1.request)(`/api/notifications?status=${status}&page=${page}&page_size=${pageSize}`);
}
function getNotification(notificationId) {
    return (0, request_1.request)(`/api/notifications/${encodeURIComponent(notificationId)}`);
}
function readNotification(notificationId) {
    return (0, request_1.request)(`/api/notifications/${encodeURIComponent(notificationId)}/read`, { method: 'POST' });
}
function readAllNotifications() {
    return (0, request_1.request)('/api/notifications/read-all', { method: 'POST' });
}
function getUnreadCount(client = 'miniapp') {
    return (0, request_1.request)(`/api/notifications/unread-count?client=${client}`);
}
