"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
const constants_1 = require("../../../config/constants");
const theme_1 = require("../../../utils/theme");
const format_1 = require("../../../utils/format");
const request_1 = require("../../../utils/request");
const privacy_1 = require("../../../api/privacy");
const devices_1 = require("../../../api/devices");
function getDeviceKey() {
    try {
        const existing = wx.getStorageSync(constants_1.STORAGE_KEYS.DEVICE_KEY);
        if (existing)
            return String(existing);
        const key = `mini-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
        wx.setStorageSync(constants_1.STORAGE_KEYS.DEVICE_KEY, key);
        return key;
    }
    catch (error) {
        return `mini-${Date.now()}`;
    }
}
Page({
    data: {
        themeClass: '',
        loading: true,
        error: '',
        docs: [],
        deviceNotice: null,
        consents: [],
        devices: [],
        modalShow: false,
        modalType: '',
        modalTitle: '',
        modalVersion: '',
        modalEffectiveAt: '',
        modalContent: '',
        modalHasDoc: false,
        modalAccepted: false,
    },
    onLoad() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
        void this.load();
    },
    onShow() {
        this.setData({ themeClass: (0, theme_1.getThemeClass)((0, theme_1.getThemeMode)()) });
    },
    async fetchDoc(docType) {
        try {
            const result = await (0, privacy_1.getCurrentDocument)(docType);
            return result.document;
        }
        catch (error) {
            if (error instanceof request_1.ApiError && error.status === 404) {
                return null;
            }
            throw error;
        }
    },
    async load() {
        this.setData({ loading: true, error: '' });
        try {
            const types = [...privacy_1.PRIVACY_DOC_TYPES.map((item) => ({ type: item.type, label: item.label })), {
                    type: privacy_1.DEVICE_NOTICE_TYPE, label: '设备信息采集告知',
                }];
            const [docsRaw, consentResult, deviceResult] = await Promise.all([
                Promise.all(types.map(async (item) => ({ ...item, doc: await this.fetchDoc(item.type) }))),
                (0, privacy_1.listConsents)(),
                (0, devices_1.listDevices)(),
            ]);
            const consents = consentResult.items || [];
            const acceptedFor = (docType, version) => consents.find((item) => item.doc_type === docType && item.doc_version === version);
            const docs = [];
            let deviceNotice = null;
            for (const entry of docsRaw) {
                const doc = entry.doc;
                const accepted = doc ? acceptedFor(entry.type, doc.version) : undefined;
                const view = {
                    type: entry.type,
                    label: entry.label,
                    hasDoc: Boolean(doc),
                    version: doc?.version || '',
                    title: doc?.title || entry.label,
                    effectiveAt: doc ? (0, format_1.formatDateTime)(doc.effective_at || '') : '',
                    content: doc?.content || '',
                    accepted: Boolean(accepted),
                    acceptedAt: accepted ? (0, format_1.formatDateTime)(accepted.accepted_at || '') : '',
                };
                if (entry.type === privacy_1.DEVICE_NOTICE_TYPE) {
                    deviceNotice = view;
                }
                else {
                    docs.push(view);
                }
            }
            let devices = (deviceResult.items || []).map((item) => ({
                ...item,
                seenLabel: (0, format_1.formatDateTime)(item.last_seen_at || ''),
            }));
            // 已同意当前设备告知版本 → 按需登记/刷新当前设备（幂等、最小字段）
            if (deviceNotice && deviceNotice.hasDoc && deviceNotice.accepted) {
                try {
                    await this.registerCurrentDevice(deviceNotice.version);
                    const refreshed = await (0, devices_1.listDevices)();
                    devices = (refreshed.items || []).map((item) => ({
                        ...item,
                        seenLabel: (0, format_1.formatDateTime)(item.last_seen_at || ''),
                    }));
                }
                catch (error) {
                    // 设备登记失败不阻断页面
                }
            }
            const labelOf = (docType) => {
                if (docType === privacy_1.DEVICE_NOTICE_TYPE)
                    return '设备信息采集告知';
                return privacy_1.PRIVACY_DOC_TYPES.find((item) => item.type === docType)?.label || docType;
            };
            this.setData({
                docs,
                deviceNotice,
                devices,
                consents: consents.map((item) => ({
                    ...item,
                    label: labelOf(item.doc_type),
                    acceptedLabel: (0, format_1.formatDateTime)(item.accepted_at || ''),
                })),
                loading: false,
            });
        }
        catch (error) {
            this.setData({ loading: false, error: (0, format_1.getErrorMessage)(error, '隐私与设备信息加载失败') });
        }
    },
    async registerCurrentDevice(consentVersion) {
        let deviceModel = '';
        let osName = '';
        let osVersion = '';
        try {
            const info = wx.getSystemInfoSync();
            deviceModel = String(info.model || '');
            const system = String(info.system || '');
            const parts = system.split(' ');
            osName = parts[0] || '';
            osVersion = parts[1] || '';
        }
        catch (error) {
            // 系统信息不可用时字段留空，服务端字段缺失不报错
        }
        let appVersion = '0.0.0';
        try {
            const account = wx.getAccountInfoSync();
            appVersion = String(account?.miniProgram?.version || 'dev');
        }
        catch (error) {
            appVersion = 'dev';
        }
        await (0, devices_1.registerDevice)({
            client_type: 'miniapp',
            device_key: getDeviceKey(),
            device_type: 'mobile',
            device_model: deviceModel,
            os_name: osName,
            os_version: osVersion,
            app_version: appVersion,
            consent_version: consentVersion,
        });
    },
    openDoc(event) {
        const type = String(event.currentTarget.dataset.type || '');
        const view = type === privacy_1.DEVICE_NOTICE_TYPE
            ? this.data.deviceNotice
            : this.data.docs.find((item) => item.type === type) || null;
        if (!view || !view.hasDoc) {
            wx.showModal({
                title: view?.label || '协议文档',
                content: '协议文本暂未开通：运营端尚未发布当前生效版本，暂不展示占位文本。',
                showCancel: false,
                confirmText: '知道了',
            });
            return;
        }
        this.setData({
            modalShow: true,
            modalType: view.type,
            modalTitle: view.title,
            modalVersion: view.version,
            modalEffectiveAt: view.effectiveAt,
            modalContent: view.content,
            modalHasDoc: view.hasDoc,
            modalAccepted: view.accepted,
        });
    },
    closeDoc() {
        this.setData({ modalShow: false });
    },
    noop() {
        // 阻止点击面板关闭
    },
    async acceptCurrentDoc() {
        const type = this.data.modalType;
        const version = this.data.modalVersion;
        if (!type || !version || this.data.modalAccepted)
            return;
        try {
            await (0, privacy_1.acceptConsent)(type, version, 'miniapp');
            if (type === privacy_1.DEVICE_NOTICE_TYPE) {
                await this.registerCurrentDevice(version).catch(() => null);
            }
            wx.showToast({ title: '已接受当前版本', icon: 'success' });
            this.setData({ modalShow: false });
            await this.load();
        }
        catch (error) {
            wx.showToast({ title: (0, format_1.getErrorMessage)(error, '提交失败'), icon: 'none' });
        }
    },
    removeDevice(event) {
        const deviceId = String(event.currentTarget.dataset.id || '');
        if (!deviceId)
            return;
        wx.showModal({
            title: '移除设备关联？',
            content: '移除后不再关联该设备；仅移除关联关系，不承诺彻底删除历史安全审计记录。',
            confirmText: '移除关联',
            success: (res) => {
                if (!res.confirm)
                    return;
                void (0, devices_1.removeDevice)(deviceId).then(() => {
                    wx.showToast({ title: '已移除设备关联', icon: 'success' });
                    void this.load();
                }).catch((error) => {
                    wx.showToast({ title: (0, format_1.getErrorMessage)(error, '移除失败'), icon: 'none' });
                });
            },
        });
    },
    goLogin() {
        wx.navigateTo({ url: constants_1.PAGES.LOGIN });
    },
});
