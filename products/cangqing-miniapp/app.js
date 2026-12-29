"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
/**
 * 知题 AI 小程序 · 应用入口（M0/M4）
 * 初始化本地偏好与版本更新管理；前台恢复时检查登录态与首次登录年级绑定门。
 */
const constants_1 = require("./config/constants");
const auth_1 = require("./utils/auth");
const theme_1 = require("./utils/theme");
let gradeGateBusy = false;
function currentRoute() {
    const pages = getCurrentPages();
    if (!pages || !pages.length) {
        return '';
    }
    return String(pages[pages.length - 1].route || '');
}
function maybeRedirectGradeGate() {
    if (gradeGateBusy) {
        return;
    }
    const state = auth_1.authStore.get();
    if (state.mode !== 'authenticated' || !state.user) {
        return;
    }
    if (state.user.grade_bound || state.user.grade) {
        return;
    }
    const route = currentRoute();
    if (!route
        || route === 'pages/login/index'
        || route === 'pkg-auth/pages/grade-bind/index'
        || route === 'pkg-auth/pages/phone-bind/index') {
        return;
    }
    gradeGateBusy = true;
    wx.navigateTo({
        url: constants_1.PAGES.AUTH_GRADE_BIND,
        complete: () => {
            setTimeout(() => { gradeGateBusy = false; }, 600);
        },
    });
}
App({
    onLaunch() {
        // 读取已保存的非敏感 UI 偏好；具体主题类在各页面 onShow 时应用
        (0, theme_1.getThemeMode)();
        if (wx.getUpdateManager) {
            const updateManager = wx.getUpdateManager();
            updateManager.onUpdateReady(() => {
                wx.showModal({
                    title: '发现新版本',
                    content: '新版本已准备好，是否立即重启应用？',
                    confirmText: '立即重启',
                    cancelText: '稍后',
                    success: (res) => {
                        if (res.confirm) {
                            updateManager.applyUpdate();
                        }
                    },
                });
            });
        }
    },
    onShow() {
        setTimeout(() => {
            const state = auth_1.authStore.get();
            if (state.mode === 'loading') {
                void (0, auth_1.loadAuthState)(false).then(() => maybeRedirectGradeGate());
            }
            else {
                maybeRedirectGradeGate();
            }
        }, 400);
    },
});
