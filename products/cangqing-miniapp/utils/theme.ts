/** 本地主题偏好（仅非敏感 UI 偏好，键：cq_mini_theme） */
import { STORAGE_KEYS } from '../config/constants';

export type CqThemeMode = 'light' | 'dark' | 'system';

const THEME_MODES: CqThemeMode[] = ['light', 'dark', 'system'];

export function getThemeMode(): CqThemeMode {
  try {
    const raw = wx.getStorageSync(STORAGE_KEYS.THEME);
    if (typeof raw === 'string' && (THEME_MODES as string[]).includes(raw)) {
      return raw as CqThemeMode;
    }
  } catch (error) {
    // 本地存储异常不影响启动
  }
  return 'system';
}

export function setThemeMode(mode: CqThemeMode): void {
  try {
    wx.setStorageSync(STORAGE_KEYS.THEME, mode);
  } catch (error) {
    wx.showToast({ title: '主题偏好保存失败', icon: 'none' });
  }
}

export function getThemeClass(mode: CqThemeMode): string {
  if (mode === 'light') {
    return 'cq-mini-theme-light';
  }
  if (mode === 'dark') {
    return 'cq-mini-theme-dark';
  }
  return '';
}

export function getThemeLabel(mode: CqThemeMode): string {
  if (mode === 'light') {
    return '浅色';
  }
  if (mode === 'dark') {
    return '深色';
  }
  return '跟随系统';
}

export function listThemeOptions(): Array<{ mode: CqThemeMode; label: string }> {
  return [
    { mode: 'light', label: '浅色' },
    { mode: 'dark', label: '深色' },
    { mode: 'system', label: '跟随系统' },
  ];
}
