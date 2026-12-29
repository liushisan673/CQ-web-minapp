import { Alert, Button, Tag } from 'antd'
import { navigate } from '../router/hash'

type Props = {
  permissions: string[]
}

export default function ForbiddenPage({ permissions }: Props) {
  return (
    <div className="cq-ops-stack">
      <Alert
        type="warning"
        showIcon
        title="当前账号无权访问该页面"
        description="前端隐藏菜单/按钮不是安全边界，服务端会再次校验运营身份与权限码。如确需访问请联系超级运营管理员分配权限。"
      />
      {permissions.length > 0 && (
        <div className="cq-ops-stack">
          <span className="cq-ops-page-desc">访问该页面需要以下权限之一：</span>
          <div className="cq-ops-tag-list">
            {permissions.map((code) => (
              <Tag key={code}>{code}</Tag>
            ))}
          </div>
        </div>
      )}
      <div>
        <Button onClick={() => navigate('/')}>返回可视化面板</Button>
      </div>
    </div>
  )
}
