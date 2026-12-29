import { Button, Tabs, Tooltip } from 'antd'
import { AccountBookOutlined, PlusCircleOutlined } from '@ant-design/icons'

function ComingSoonBlock({
  title,
  description,
}: {
  title: string
  description: string
}) {
  return (
    <div className="cq-empty-box">
      <AccountBookOutlined className="cq-empty-icon" />
      <div className="cq-empty-title">{title}</div>
      <div className="cq-empty-desc">{description}</div>
      <span className="cq-pill is-muted">暂未开通</span>
    </div>
  )
}

export default function BillingPage() {
  return (
    <div className="cq-page">
      <div className="cq-page-inner">
        <div className="cq-page-head">
          <div>
            <h1 className="cq-page-title">消费记录</h1>
            <p className="cq-page-desc">
              查看账单记录、充值记录，并进入充值入口。积分与计费能力尚未上线，以下内容暂未开通。
            </p>
          </div>
        </div>

        <div className="cq-stat-grid">
          <div className="cq-stat-card">
            <div className="cq-stat-label">当前积分</div>
            <div className="cq-stat-value is-muted">暂未开通</div>
            <div className="cq-stat-hint">积分余额与明细将在计费中心上线后展示</div>
          </div>
          <div className="cq-stat-card">
            <div className="cq-stat-label">累计充值</div>
            <div className="cq-stat-value is-muted">暂未开通</div>
            <div className="cq-stat-hint">充值套餐与支付渠道由运营端统一配置</div>
          </div>
          <div className="cq-stat-card">
            <div className="cq-stat-label">会员状态</div>
            <div className="cq-stat-value is-muted">暂未开通</div>
            <div className="cq-stat-hint">会员套餐与签到加成暂未开放</div>
          </div>
        </div>

        <div className="cq-soon-banner">
          消费记录与在线充值均依赖统一积分计费能力，目前尚未落地；本页不展示任何模拟账单、模拟余额或伪造充值结果。
        </div>

        <div className="cq-card">
          <Tabs
            defaultActiveKey="bills"
            items={[
              {
                key: 'bills',
                label: '账单记录',
                children: (
                  <ComingSoonBlock
                    title="账单记录暂未开通"
                    description="上线后将按时间展示每次对话/任务的积分扣费明细与计费状态。"
                  />
                ),
              },
              {
                key: 'recharges',
                label: '充值记录',
                children: (
                  <ComingSoonBlock
                    title="充值记录暂未开通"
                    description="上线后将展示充值套餐、支付状态、积分到账情况与退款记录。"
                  />
                ),
              },
              {
                key: 'recharge',
                label: '充值入口',
                children: (
                  <div className="cq-empty-box">
                    <PlusCircleOutlined className="cq-empty-icon" />
                    <div className="cq-empty-title">充值入口暂未开通</div>
                    <div className="cq-empty-desc">
                      充值套餐、支付方式与兑换比例由运营端配置，当前暂不支持在线充值。
                    </div>
                    <Tooltip title="暂未开通">
                      <span>
                        <Button type="primary" disabled>立即充值</Button>
                      </span>
                    </Tooltip>
                  </div>
                ),
              },
            ]}
          />
        </div>
      </div>
    </div>
  )
}
