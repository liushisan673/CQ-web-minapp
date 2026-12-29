import { Switch } from 'antd'
import { SafetyCertificateOutlined } from '@ant-design/icons'
import type { AuthUser } from '../types'

export default function MinorModePage({ user }: { user?: AuthUser | null }) {
  return (
    <div className="cq-page">
      <div className="cq-page-inner">
        <div className="cq-page-head">
          <div>
            <h1 className="cq-page-title">未成年模式</h1>
            <p className="cq-page-desc">
              开启后可按平台规则限制充值付费、部分内容与使用时长；网页端不提供切换入口。
            </p>
          </div>
        </div>

        <div className="cq-card">
          <div className="cq-row-between">
            <div className="cq-row">
              <SafetyCertificateOutlined style={{ fontSize: 20 }} />
              <div>
                <div className="cq-card-title" style={{ marginBottom: 2 }}>未成年模式状态（只读）</div>
                <div className="cq-card-desc">
                  当前账号：{user?.display_name || user?.masked_phone || '已登录用户'} · 状态以服务端账号级配置为准；规则待确认。
                </div>
              </div>
            </div>
            <div className="cq-row">
              <Switch disabled checked={false} aria-label="未成年模式开关（暂未开通）" />
              <span className="cq-pill is-muted">暂未开通</span>
            </div>
          </div>
          <div className="cq-soon-banner" style={{ marginTop: 14 }}>
            未成年模式的切换入口仅在微信小程序设置中提供；网页端不提供开启/关闭操作，
            账号开启后两端执行相同限制。当前版本未成年模式规则（P-01）与后端接口尚未确认，
            因此网页端仅保留只读占位，不伪造开启状态；如需开启或关闭请前往微信小程序设置。
          </div>
        </div>
      </div>
    </div>
  )
}
