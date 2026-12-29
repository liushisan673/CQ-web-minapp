import { Button, Menu } from 'antd'
import type { MenuProps } from 'antd'
import { MenuFoldOutlined, MenuUnfoldOutlined } from '@ant-design/icons'
import { useAuth } from '../auth/AuthContext'
import { navigate } from '../router/hash'
import { MENU_GROUPS, ROUTES, findRouteByKey, type RouteMeta } from '../router/routes'

type Props = {
  route: RouteMeta | null
  collapsed: boolean
  onToggleCollapsed: () => void
}

export default function Sidebar({ route, collapsed, onToggleCollapsed }: Props) {
  const { hasAnyPerm } = useAuth()
  const activeKey = route?.menuKey ?? route?.key ?? ''

  const items: NonNullable<MenuProps['items']> = []
  for (const group of MENU_GROUPS) {
    const children = ROUTES
      .map((item, index) => ({ item, index }))
      .filter(({ item }) => item.menu && item.group === group.key && hasAnyPerm(item.permission))
      .sort(
        (a, b) =>
          (a.item.order ?? Number.MAX_SAFE_INTEGER) -
            (b.item.order ?? Number.MAX_SAFE_INTEGER) || a.index - b.index,
      )
      .map(({ item }) => ({
        key: item.key,
        icon: item.icon,
        label: item.title,
      }))
    if (children.length === 0) continue
    if (collapsed) {
      items.push(...children)
    } else {
      items.push({
        type: 'group',
        key: group.key,
        label: group.label,
        children,
      })
    }
  }

  return (
    <aside className={`cq-ops-sider${collapsed ? ' is-collapsed' : ''}`}>
      <div className="cq-ops-brand">
        <span className="cq-ops-brand-mark">知</span>
        {!collapsed && (
          <span className="cq-ops-brand-text">
            <strong>知题 AI</strong>
            <small>平台运营</small>
          </span>
        )}
      </div>

      <div className="cq-ops-menu-wrap">
        <Menu
          mode="inline"
          inlineCollapsed={collapsed}
          inlineIndent={12}
          selectedKeys={activeKey ? [activeKey] : []}
          items={items}
          onClick={({ key }) => {
            const target = findRouteByKey(key)
            if (target) navigate(target.path)
          }}
        />
      </div>

      <div className={`cq-ops-sider-footer${collapsed ? ' is-collapsed' : ''}`}>
        <Button
          type="text"
          icon={collapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
          onClick={onToggleCollapsed}
          title={collapsed ? '展开侧栏' : '折叠侧栏'}
          aria-label={collapsed ? '展开侧栏' : '折叠侧栏'}
        />
      </div>
    </aside>
  )
}
