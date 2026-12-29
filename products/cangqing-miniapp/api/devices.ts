/** 设备信息登记与管理（B9-1 / migration 075；最小必要字段，服务端哈希存储） */
import { request } from '../utils/request';

export interface DeviceInfoItem {
  device_id: string;
  client_type: string;
  device_type?: string;
  device_model?: string;
  os_name?: string;
  os_version?: string;
  browser_name?: string;
  browser_version?: string;
  app_version?: string;
  first_seen_at: string;
  last_seen_at: string;
  status: string;
  consent_version?: string;
  device_label?: string;
}

export interface RegisterDevicePayload {
  client_type: 'web' | 'miniapp';
  device_key?: string;
  device_type?: string;
  device_model?: string;
  os_name?: string;
  os_version?: string;
  app_version?: string;
  consent_version?: string;
}

export function registerDevice(payload: RegisterDevicePayload): Promise<{ detail: string; device: DeviceInfoItem }> {
  return request<{ detail: string; device: DeviceInfoItem }>('/api/devices/register', {
    method: 'POST',
    data: { ...payload },
  });
}

export function listDevices(): Promise<{ items: DeviceInfoItem[] }> {
  return request<{ items: DeviceInfoItem[] }>('/api/devices');
}

export function removeDevice(deviceId: string): Promise<{ detail: string }> {
  return request<{ detail: string }>(`/api/devices/${encodeURIComponent(deviceId)}`, {
    method: 'DELETE',
  });
}
