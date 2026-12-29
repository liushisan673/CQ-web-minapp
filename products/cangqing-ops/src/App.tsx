import { useEffect, useState } from 'react'
import { App as AntdApp, ConfigProvider } from 'antd'
import zhCN from 'antd/locale/zh_CN'
import { adminTheme } from '@cangqing/ui-core'
import { AuthProvider } from './auth/AuthContext'
import ReauthProvider from './auth/ReauthProvider'
import RouterView from './router/RouterView'

const THEME_KEY = 'cq_ops_theme'

export default function App() {
  const [themeMode, setThemeMode] = useState<'light' | 'dark'>(() =>
    localStorage.getItem(THEME_KEY) === 'dark' ? 'dark' : 'light',
  )

  useEffect(() => {
    localStorage.setItem(THEME_KEY, themeMode)
    document.documentElement.setAttribute('data-theme', themeMode)
  }, [themeMode])

  return (
    <ConfigProvider locale={zhCN} theme={adminTheme(themeMode === 'dark')}>
      <AntdApp>
        <AuthProvider>
          <ReauthProvider>
            <RouterView
              themeMode={themeMode}
              onToggleTheme={() =>
                setThemeMode((value) => (value === 'dark' ? 'light' : 'dark'))
              }
            />
          </ReauthProvider>
        </AuthProvider>
      </AntdApp>
    </ConfigProvider>
  )
}
