"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.DEVICE_NOTICE_TYPE = exports.PRIVACY_DOC_TYPES = void 0;
exports.getCurrentDocument = getCurrentDocument;
exports.acceptConsent = acceptConsent;
exports.listConsents = listConsents;
/** 隐私协议当前版本与接受记录（B9-1 / migration 075） */
const request_1 = require("../utils/request");
exports.PRIVACY_DOC_TYPES = [
    { type: 'privacy_policy', label: '隐私政策' },
    { type: 'user_agreement', label: '用户服务协议' },
    { type: 'third_party_services', label: '第三方服务说明' },
    { type: 'personal_info_collection_list', label: '个人信息收集清单' },
];
exports.DEVICE_NOTICE_TYPE = 'device_info_notice';
function getCurrentDocument(docType) {
    return (0, request_1.request)(`/api/privacy/documents/${encodeURIComponent(docType)}/current`, { withAuth: false });
}
function acceptConsent(docType, docVersion, clientType = 'miniapp') {
    return (0, request_1.request)('/api/privacy/consents', {
        method: 'POST',
        data: { doc_type: docType, doc_version: docVersion, client_type: clientType },
    });
}
function listConsents(docType) {
    const query = docType ? `?doc_type=${encodeURIComponent(docType)}` : '';
    return (0, request_1.request)(`/api/privacy/consents${query}`);
}
