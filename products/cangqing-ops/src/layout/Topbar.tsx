import { Button, Dropdown, Tag, Tooltip } from 'antd'
import type { MenuProps } from 'antd'
import {
  BulbFilled,
  BulbOutlined,
  DownOutlined,
  LogoutOutlined,
  ReloadOutlined,
  SettingOutlined,
  UserOutlined,
} from '@ant-design/icons'
import { useAuth } from '../auth/AuthContext'
import { navigate } from '../router/hash'
import type { RouteMeta } from '../router/routes'
import { BILLING_MODE_MAP, statusLabel } from '../utils/statusMaps'

type Props = {
  route: RouteMeta | null
  themeMode: 'light' | 'dark'
  onToggleTheme: () => void
  onRefresh: () => void
}

export default function Topbar({ route, themeMode, onToggleTheme, onRefresh }: Props) {
  const { user, logout, devMode, systemStatus, systemStatusError } = useAuth()
  const breadcrumb = route?.breadcrumb?.length
    ? route.breadcrumb.join(' / ')
    : '知题 AI · 平台运营'
  const title = route?.title ?? '页面不存在'
  const isDark = themeMode === 'dark'

  const accountItems: MenuProps['items'] = [
    {
      key: 'settings',
      icon: <SettingOutlined />,
      label: '个人设置',
    },
    ...(devMode
      ? []
      : [
          {
            type: 'divider' as const,
          },
          {
            key: 'logout',
            icon: <LogoutOutlined />,
            label: '退出登录',
            danger: true,
          },
        ]),
  ]

  const onAccountMenuClick: MenuProps['onClick'] = ({ key }) => {
    if (key === 'settings') navigate('/settings')
    if (key === 'logout') void logout()
  }

  const billingMode = systemStatus?.billing_mode
  const billingModeLabel = billingMode
    ? statusLabel(BILLING_MODE_MAP, billingMode)
    : '计费模式未就绪'

  return (
    <header className="cq-ops-topbar">
      <div className="cq-ops-heading">
        <span className="cq-ops-eyebrow">{breadcrumb}</span>
        <h1>{title}</h1>
      </div>

      <div className="cq-ops-topbar-actions">
        <Tooltip
          title={
            devMode
              ? '本地开发只读壳（CQ_OPS_DEV_MODE=1）未连接运营后端'
              : billingMode
                ? '计费模式来自 GET /api/ops/system/status（只读）'
                : (systemStatusError ?? '系统状态接口 /api/ops/system/status 未就绪')
          }
        >
          <Tag color={billingMode ? 'blue' : 'default'}>{billingModeLabel}</Tag>
        </Tooltip>

        <Button
          type="text"
          size="small"
          icon={<ReloadOutlined />}
          onClick={onRefresh}
          title="刷新状态与当前页"
          aria-label="刷新状态与当前页"
        />
        <Button
          type="text"
          size="small"
          icon={isDark ? <BulbFilled /> : <BulbOutlined />}
          onClick={onToggleTheme}
          title={isDark ? '切换为浅色主题' : '切换为深色主题'}
          aria-label={isDark ? '切换为浅色主题' : '切换为深色主题'}
        />

        <Dropdown menu={{ items: accountItems, onClick: onAccountMenuClick }} trigger={['click']}>
          <Button type="text" size="small" icon={<UserOutlined />}>
            {user?.display_name || user?.username || '未登录'}
            {user?.role_label ? ` · ${user.role_label}` : ''}
            <DownOutlined />
          </Button>
        </Dropdown>
      </div>
    </header>
  )
}
