import { PAGES, STORAGE_KEYS } from '../../../config/constants';
import { getThemeClass, getThemeMode } from '../../../utils/theme';
import { formatDateTime, getErrorMessage } from '../../../utils/format';
import { ApiError } from '../../../utils/request';
import {
  DEVICE_NOTICE_TYPE,
  PRIVACY_DOC_TYPES,
  acceptConsent,
  getCurrentDocument,
  listConsents,
  type PrivacyConsent,
  type PrivacyDocument,
} from '../../../api/privacy';
import {
  listDevices,
  registerDevice,
  removeDevice,
  type DeviceInfoItem,
} from '../../../api/devices';

interface DocView {
  type: string;
  label: string;
  hasDoc: boolean;
  version: string;
  title: string;
  effectiveAt: string;
  content: string;
  accepted: boolean;
  acceptedAt: string;
}

interface DeviceView extends DeviceInfoItem {
  seenLabel: string;
}

function getDeviceKey(): string {
  try {
    const existing = wx.getStorageSync(STORAGE_KEYS.DEVICE_KEY);
    if (existing) return String(existing);
    const key = `mini-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
    wx.setStorageSync(STORAGE_KEYS.DEVICE_KEY, key);
    return key;
  } catch (error) {
    return `mini-${Date.now()}`;
  }
}

Page({
  data: {
    themeClass: '',
    loading: true,
    error: '',
    docs: [] as DocView[],
    deviceNotice: null as DocView | null,
    consents: [] as Array<PrivacyConsent & { label: string; acceptedLabel: string }>,
    devices: [] as DeviceView[],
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
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
    void this.load();
  },

  onShow() {
    this.setData({ themeClass: getThemeClass(getThemeMode()) });
  },

  async fetchDoc(docType: string): Promise<PrivacyDocument | null> {
    try {
      const result = await getCurrentDocument(docType);
      return result.document;
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        return null;
      }
      throw error;
    }
  },

  async load() {
    this.setData({ loading: true, error: '' });
    try {
      const types = [...PRIVACY_DOC_TYPES.map((item) => ({ type: item.type, label: item.label })), {
        type: DEVICE_NOTICE_TYPE, label: '设备信息采集告知',
      }];
      const [docsRaw, consentResult, deviceResult] = await Promise.all([
        Promise.all(types.map(async (item) => ({ ...item, doc: await this.fetchDoc(item.type) }))),
        listConsents(),
        listDevices(),
      ]);
      const consents = consentResult.items || [];
      const acceptedFor = (docType: string, version: string): PrivacyConsent | undefined =>
        consents.find((item) => item.doc_type === docType && item.doc_version === version);
      const docs: DocView[] = [];
      let deviceNotice: DocView | null = null;
      for (const entry of docsRaw) {
        const doc = entry.doc;
        const accepted = doc ? acceptedFor(entry.type, doc.version) : undefined;
        const view: DocView = {
          type: entry.type,
          label: entry.label,
          hasDoc: Boolean(doc),
          version: doc?.version || '',
          title: doc?.title || entry.label,
          effectiveAt: doc ? formatDateTime(doc.effective_at || '') : '',
          content: doc?.content || '',
          accepted: Boolean(accepted),
          acceptedAt: accepted ? formatDateTime(accepted.accepted_at || '') : '',
        };
        if (entry.type === DEVICE_NOTICE_TYPE) {
          deviceNotice = view;
        } else {
          docs.push(view);
        }
      }
      let devices: DeviceView[] = (deviceResult.items || []).map((item) => ({
        ...item,
        seenLabel: formatDateTime(item.last_seen_at || ''),
      }));
      // 已同意当前设备告知版本 → 按需登记/刷新当前设备（幂等、最小字段）
      if (deviceNotice && deviceNotice.hasDoc && deviceNotice.accepted) {
        try {
          await this.registerCurrentDevice(deviceNotice.version);
          const refreshed = await listDevices();
          devices = (refreshed.items || []).map((item) => ({
            ...item,
            seenLabel: formatDateTime(item.last_seen_at || ''),
          }));
        } catch (error) {
          // 设备登记失败不阻断页面
        }
      }
      const labelOf = (docType: string): string => {
        if (docType === DEVICE_NOTICE_TYPE) return '设备信息采集告知';
        return PRIVACY_DOC_TYPES.find((item) => item.type === docType)?.label || docType;
      };
      this.setData({
        docs,
        deviceNotice,
        devices,
        consents: consents.map((item) => ({
          ...item,
          label: labelOf(item.doc_type),
          acceptedLabel: formatDateTime(item.accepted_at || ''),
        })),
        loading: false,
      });
    } catch (error) {
      this.setData({ loading: false, error: getErrorMessage(error, '隐私与设备信息加载失败') });
    }
  },

  async registerCurrentDevice(consentVersion: string) {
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
    } catch (error) {
      // 系统信息不可用时字段留空，服务端字段缺失不报错
    }
    let appVersion = '0.0.0';
    try {
      const account = wx.getAccountInfoSync();
      appVersion = String(account?.miniProgram?.version || 'dev');
    } catch (error) {
      appVersion = 'dev';
    }
    await registerDevice({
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

  openDoc(event: WechatMiniprogram.TouchEvent) {
    const type = String(event.currentTarget.dataset.type || '');
    const view = type === DEVICE_NOTICE_TYPE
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
    if (!type || !version || this.data.modalAccepted) return;
    try {
      await acceptConsent(type, version, 'miniapp');
      if (type === DEVICE_NOTICE_TYPE) {
        await this.registerCurrentDevice(version).catch(() => null);
      }
      wx.showToast({ title: '已接受当前版本', icon: 'success' });
      this.setData({ modalShow: false });
      await this.load();
    } catch (error) {
      wx.showToast({ title: getErrorMessage(error, '提交失败'), icon: 'none' });
    }
  },

  removeDevice(event: WechatMiniprogram.TouchEvent) {
    const deviceId = String(event.currentTarget.dataset.id || '');
    if (!deviceId) return;
    wx.showModal({
      title: '移除设备关联？',
      content: '移除后不再关联该设备；仅移除关联关系，不承诺彻底删除历史安全审计记录。',
      confirmText: '移除关联',
      success: (res) => {
        if (!res.confirm) return;
        void removeDevice(deviceId).then(() => {
          wx.showToast({ title: '已移除设备关联', icon: 'success' });
          void this.load();
        }).catch((error) => {
          wx.showToast({ title: getErrorMessage(error, '移除失败'), icon: 'none' });
        });
      },
    });
  },

  goLogin() {
    wx.navigateTo({ url: PAGES.LOGIN });
  },
});
