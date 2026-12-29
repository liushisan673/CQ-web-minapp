import { Button } from 'antd'
import { navigate } from '../router'

export default function NotFoundPage() {
  return (
    <div className="cq-not-found">
      <div className="cq-not-found-code">404</div>
      <div className="cq-empty-title">页面不存在</div>
      <div className="cq-empty-desc">你访问的页面可能已被移除或链接有误。</div>
      <Button type="primary" onClick={() => navigate('/')}>返回首页</Button>
    </div>
  )
}
