/** 自定义导航栏尺寸计算（依据窗口信息与胶囊位置，不写死高度） */
export interface NavMetrics {
  statusBarHeight: number;
  navBarHeight: number;
  rightPadding: number;
  totalHeight: number;
}

interface WindowLike {
  statusBarHeight?: number;
  windowWidth?: number;
}

export function getNavMetrics(): NavMetrics {
  let statusBarHeight = 20;
  let windowWidth = 375;
  try {
    const info = (wx.getWindowInfo ? wx.getWindowInfo() : wx.getSystemInfoSync()) as unknown as WindowLike;
    statusBarHeight = typeof info.statusBarHeight === 'number' ? info.statusBarHeight : statusBarHeight;
    windowWidth = typeof info.windowWidth === 'number' ? info.windowWidth : windowWidth;
  } catch (error) {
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
  } catch (error) {
    // 胶囊信息不可用时不阻断页面
  }
  return {
    statusBarHeight,
    navBarHeight,
    rightPadding,
    totalHeight: statusBarHeight + navBarHeight,
  };
}
