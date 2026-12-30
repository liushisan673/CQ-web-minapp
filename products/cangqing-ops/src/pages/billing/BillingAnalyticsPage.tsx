import { Tag } from 'antd'
import { useAuth } from '../../auth/AuthContext'
import DetailPanel from '../../components/common/DetailPanel'
import ModuleUnavailableNotice from '../../components/common/ModuleUnavailableNotice'
import PageHeader from '../../components/common/PageHeader'
import RelatedLinks from '../../components/common/RelatedLinks'
import { navigate } from '../../router/hash'
import { opsLink } from '../../utils/links'

type PlannedMetric = {
  key: string
  title: string
  description: string
  /** 当前可查询的已有明细页面（真实可用入口）。 */
  currentSource?: string
}

const PLANNED_METRICS: PlannedMetric[] = [
  {
    key: 'revenue',
    title: '充值收入',
    description: '按订单实收/退款口径汇总充值收入，需明确统计时间范围与是否含测试单。',
    currentSource: '当前可通过「订单与支付」「退款管理」按笔查询，尚无汇总指标接口。',
  },
  {
    key: 'credits',
    title: '积分消耗',
    description: '按积分流水消费/发放/回收口径汇总积分变动。',
    currentSource: '当前可通过「账户管理」查看单账户批次与流水，尚无跨账户汇总接口。',
  },
  {
    key: 'model-cost',
    title: '模型成本',
    description: '基于模型倍率与运营成本字段汇总模型调用成本，成本口径与币种待确认。',
  },
  {
    key: 'resource-cost',
    title: '资源成本',
    description: '基于资源定价与资源调用量汇总资源成本，需后端提供资源用量汇总数据。',
  },
  {
    key: 'gross-profit',
    title: '毛利分析',
    description: '收入减成本形成毛利分析；成本与收入口径未确认前不展示任何毛利数值。',
  },
  {
    key: 'package-ranking',
    title: '套餐销售排行',
    description: '按套餐/版本汇总销量与金额，需后端统计接口支持。',
  },
  {
    key: 'trend',
    title: '交易趋势',
    description: '按日/周/月展示订单、支付、退款趋势，需真实统计接口与空数据态处理。',
  },
  {
    key: 'anomaly',
    title: '异常交易分析',
    description: '汇总待履约、履约失败、退款失败、对账差异等异常，需后端统一异常口径。',
  },
]

export default function BillingAnalyticsPage() {
  const { hasAnyPerm } = useAuth()
  const canReadOrders = hasAnyPerm(['billing.read'])
  const canReadAccounts = hasAnyPerm(['billing.read'])
  const canReadRefunds = hasAnyPerm(['billing.read'])
  const canReadReconciliation = hasAnyPerm(['billing.read'])

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="经营分析"
        description="计费经营情况的统一分析入口。当前后端报表统计接口尚未实现，本页仅说明规划能力与现有明细查询入口，不展示任何虚构统计数据、趋势图或排行榜。"
      />

      <ModuleUnavailableNotice
        title="经营分析报表暂未开通（后端统计接口未实现）"
        description="本页面为经营分析骨架：不展示虚构营业额、收入趋势、成本、毛利、排行或模拟统计数字；账务、订单、退款与对账事实可通过下方已有页面查询。"
        apiDeps={[
          'GET /api/billing/ops/reports/summary（规划未实现）',
          'GET /api/billing/ops/reports/trends（规划未实现）',
          'GET /api/billing/ops/reports/cost-breakdown（规划未实现）',
          'GET /api/billing/ops/reports/package-ranking（规划未实现）',
          'GET /api/billing/ops/reports/usage（规划未实现）',
          'GET /api/billing/ops/reports/exceptions（规划未实现）',
          'POST /api/billing/ops/reports/export（规划未实现）',
        ]}
        notes={[
          '所有经营指标必须具备明确统计口径、数据来源和统计时间范围；口径确认前不接入任何估算值。',
          '成本与毛利依赖成本字段/币种类别/计算口径确认（当前待确认）。',
          '当前账号对快捷入口页面的访问仍受原有页面权限约束。',
        ]}
      />

      <DetailPanel
        title="规划中的经营分析能力"
        description="以下能力全部处于“规划中”，不代表当前可用；待后端统计接口落地后接入真实数据。"
      >
        <div className="cq-ops-analytics-grid">
          {PLANNED_METRICS.map((metric) => (
            <div className="cq-ops-analytics-item" key={metric.key}>
              <div className="cq-ops-analytics-item-head">
                <strong>{metric.title}</strong>
                <Tag>规划中 · 未开通</Tag>
              </div>
              <div className="cq-ops-analytics-item-desc">{metric.description}</div>
              {metric.currentSource && (
                <div className="cq-ops-analytics-item-source">{metric.currentSource}</div>
              )}
            </div>
          ))}
        </div>
      </DetailPanel>

      <DetailPanel
        title="现有可查询的明细入口"
        description="报表接口就绪前，可通过以下已接入后端真实接口的页面按笔/按账户查询。"
      >
        <RelatedLinks
          items={[
            {
              key: 'orders',
              title: '订单与支付',
              description: '查询订单、支付交易、回调摘要、履约 Outbox 与退款记录',
              disabled: !canReadOrders,
              disabledReason: '缺少 billing.read 权限',
              onClick: () => navigate(opsLink('/billing/orders')),
            },
            {
              key: 'accounts',
              title: '账户管理',
              description: '查询用户积分账户、积分批次、append-only 流水与预扣记录',
              disabled: !canReadAccounts,
              disabledReason: '缺少 billing.read 权限',
              onClick: () => navigate(opsLink('/billing/accounts')),
            },
            {
              key: 'refunds',
              title: '退款管理',
              description: '查询退款申请、支付退款轴与积分回收轴',
              disabled: !canReadRefunds,
              disabledReason: '缺少 billing.read 权限',
              onClick: () => navigate(opsLink('/billing/refunds')),
            },
            {
              key: 'reconciliation',
              title: '对账管理',
              description: '查询对账批次、差异登记与处置记录',
              disabled: !canReadReconciliation,
              disabledReason: '缺少 billing.read 权限',
              onClick: () => navigate(opsLink('/billing/reconciliation')),
            },
          ]}
        />
      </DetailPanel>
    </div>
  )
}
