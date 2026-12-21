import type { ThemeConfig } from 'antd'
import { theme } from 'antd'

/** 两个产品共用的品牌基色与圆角（登录页、外层壳、工作区共用）。 */
export const baseTheme: ThemeConfig = {
  token: { colorPrimary: '#2c61b6', borderRadius: 10 },
}

/** 工作区（对话页）主题：只覆盖必要 token，保持轻量。 */
export function workspaceTheme(isDark: boolean): ThemeConfig {
  return {
    algorithm: isDark ? theme.darkAlgorithm : theme.defaultAlgorithm,
    token: {
      colorPrimary: isDark ? '#6e9be8' : '#2c61b6',
      borderRadius: 10,
      colorBgBase: isDark ? '#151517' : '#ffffff',
    },
  }
}

/** 管理后台主题：菜单/表格/表单密度与暗色适配在此统一维护。 */
export function adminTheme(isDark: boolean): ThemeConfig {
  return {
    algorithm: isDark ? theme.darkAlgorithm : theme.defaultAlgorithm,
    token: {
      colorPrimary: isDark ? '#6e9be8' : '#2c61b6',
      colorInfo: isDark ? '#6e9be8' : '#2c61b6',
      colorTextBase: isDark ? '#f5f5f7' : '#151517',
      colorBgBase: isDark ? '#151517' : '#ffffff',
      colorBgLayout: isDark ? '#151517' : '#fafafa',
      colorBorder: isDark ? '#2a2a2e' : '#e8e8ea',
      colorBorderSecondary: isDark ? '#232327' : '#f0f0f2',
      borderRadius: 10,
      controlHeight: 36,
      controlHeightLG: 42,
      controlHeightSM: 28,
      lineWidth: 1,
      fontFamily:
        '"MiSans","PingFang SC","HarmonyOS Sans SC","Microsoft YaHei",system-ui,sans-serif',
      fontSize: 13.5,
    },
    components: {
      Card: { headerFontSize: 14.5, headerHeight: 54, paddingLG: 22 },
      Button: { fontWeight: 500, primaryShadow: 'none', defaultShadow: 'none' },
      Menu: isDark
        ? {
            darkItemBg: 'transparent',
            darkSubMenuItemBg: 'transparent',
            darkItemColor: '#a1a1a8',
            darkItemHoverColor: '#f5f5f7',
            darkItemSelectedBg: 'rgba(110,155,232,0.16)',
            darkItemSelectedColor: '#ffffff',
            itemBorderRadius: 9,
            itemHeight: 38,
            itemMarginInline: 10,
            itemMarginBlock: 2,
          }
        : {
            itemBg: 'transparent',
            subMenuItemBg: 'transparent',
            itemColor: '#5c6270',
            itemHoverColor: '#151517',
            itemHoverBg: 'rgba(21,21,23,0.05)',
            itemSelectedBg: 'rgba(44,97,182,0.10)',
            itemSelectedColor: '#2c61b6',
            itemBorderRadius: 9,
            itemHeight: 38,
            itemMarginInline: 10,
            itemMarginBlock: 2,
          },
      Table: {
        headerBg: isDark ? '#1f1f23' : '#fafafa',
        headerColor: isDark ? '#a1a1a8' : '#6b6b70',
        rowHoverBg: isDark ? '#232327' : '#f7f7f8',
        borderColor: isDark ? '#2a2a2e' : '#f0f0f2',
        headerSplitColor: 'transparent',
      },
      Select: { optionSelectedBg: isDark ? '#26324a' : '#eef2fa' },
      Tag: isDark
        ? { defaultBg: '#232327', defaultColor: '#c3c4ca' }
        : { defaultBg: '#f4f4f5', defaultColor: '#5b606b' },
    },
  }
}
