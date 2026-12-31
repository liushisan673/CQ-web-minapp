"use strict";
Object.defineProperty(exports, "__esModule", { value: true });
exports.getNavMetrics = getNavMetrics;
exports.getPreviousRoute = getPreviousRoute;
exports.goBackOr = goBackOr;
function getNavMetrics() {
    let statusBarHeight = 20;
    let windowWidth = 375;
    try {
        const info = (wx.getWindowInfo ? wx.getWindowInfo() : wx.getSystemInfoSync());
        statusBarHeight = typeof info.statusBarHeight === 'number' ? info.statusBarHeight : statusBarHeight;
        windowWidth = typeof info.windowWidth === 'number' ? info.windowWidth : windowWidth;
    }
    catch (error) {
        // 使用保守回退值，交给渲染时自适应
    }
    let navBarHeight = 44;
    let rightPadding = 16;
    try {
        const rect = wx.getMenuButtonBoundingClientRect();
        if (rect && rect.height && rect.top) {
            navBarHeight = Math.max(36, (rect.top - statusBarHeight) * 2 + rect.height);
            rightPadding = Math.max(16, windowWidth - rect.left + 8);
        }
    }
    catch (error) {
        // 胶囊信息不可用时不阻断页面
    }
    return {
        statusBarHeight,
        navBarHeight,
        rightPadding,
        totalHeight: statusBarHeight + navBarHeight,
    };
}
/** 当前页面栈中的上一页路由（含前导 /）；无上一页返回空串。 */
function getPreviousRoute() {
    try {
        const pages = getCurrentPages();
        if (pages.length < 2)
            return '';
        const prev = pages[pages.length - 2];
        const route = String(prev && prev.route ? prev.route : '');
        return route ? `/${route.replace(/^\/+/, '')}` : '';
    }
    catch (error) {
        return '';
    }
}
/** 返回上一页；若当前为直达页则回到指定兜底页（避免重复入栈）。 */
function goBackOr(fallbackUrl) {
    const pages = getCurrentPages();
    if (pages.length > 1) {
        wx.navigateBack();
        return;
    }
    wx.reLaunch({ url: fallbackUrl });
}
