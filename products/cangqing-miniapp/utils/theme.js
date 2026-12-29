"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.getThemeMode = getThemeMode;
exports.setThemeMode = setThemeMode;
exports.getThemeClass = getThemeClass;
exports.getThemeLabel = getThemeLabel;
exports.listThemeOptions = listThemeOptions;
/** 本地主题偏好（仅非敏感 UI 偏好，键：cq_mini_theme） */
const constants_1 = require("../config/constants");
const THEME_MODES = ['light', 'dark', 'system'];
function getThemeMode() {
    try {
        const raw = wx.getStorageSync(constants_1.STORAGE_KEYS.THEME);
        if (typeof raw === 'string' && THEME_MODES.includes(raw)) {
            return raw;
        }
    }
    catch (error) {
        // 本地存储异常不影响启动
    }
    return 'system';
}
function setThemeMode(mode) {
    try {
        wx.setStorageSync(constants_1.STORAGE_KEYS.THEME, mode);
    }
    catch (error) {
        wx.showToast({ title: '主题偏好保存失败', icon: 'none' });
    }
}
function getThemeClass(mode) {
    if (mode === 'light') {
        return 'cq-mini-theme-light';
    }
    if (mode === 'dark') {
        return 'cq-mini-theme-dark';
    }
    return '';
}
function getThemeLabel(mode) {
    if (mode === 'light') {
        return '浅色';
    }
    if (mode === 'dark') {
        return '深色';
    }
    return '跟随系统';
}
function listThemeOptions() {
    return [
        { mode: 'light', label: '浅色' },
        { mode: 'dark', label: '深色' },
        { mode: 'system', label: '跟随系统' },
    ];
}
