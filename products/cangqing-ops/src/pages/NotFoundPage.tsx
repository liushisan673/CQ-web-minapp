import { Button } from 'antd'
import { navigate } from '../router/hash'

export default function NotFoundPage() {
  return (
    <div className="cq-ops-state-block">
      <strong>页面不存在</strong>
      <span>请检查访问地址，或返回可视化面板。</span>
      <Button type="primary" onClick={() => navigate('/')}>
        返回可视化面板
      </Button>
    </div>
  )
}
