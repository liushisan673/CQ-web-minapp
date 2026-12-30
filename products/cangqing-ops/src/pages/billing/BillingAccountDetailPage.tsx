import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App, Button, Descriptions, Select, Space, Table, Tabs, Tag, Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, AuditOutlined, ReloadOutlined } from '@ant-design/icons'
import {
  billingOpsApi,
  type BillingAccountDetail,
  type CreditAdjustResult,
} from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import { CreditsText } from '../../components/common/AmountText'
import DetailPanel from '../../components/common/DetailPanel'
import FilterBar, { FilterField } from '../../components/common/FilterBar'
import PageHeader from '../../components/common/PageHeader'
import RelatedLinks from '../../components/common/RelatedLinks'
import SummaryStrip from '../../components/common/SummaryStrip'
import { useUrlQuery } from '../../hooks/useUrlQuery'
import { navigate } from '../../router/hash'
import {
  formatCredits,
  formatCreditsUnit,
  formatDateTime,
  formatNumber,
} from '../../utils/format'
import { listBackLink } from '../../utils/links'
import {
  BILLING_ACCOUNT_STATUS_MAP,
  BILLING_LOT_SOURCE_MAP,
  BILLING_LOT_STATUS_MAP,
  BILLING_RESERVATION_STATUS_MAP,
  BILLING_TX_TYPE_MAP,
  BILLING_WALLET_STATUS_MAP,
  statusLabel,
} from '../../utils/statusMaps'
import BillingAccountAdjustModal from './BillingAccountAdjustModal'

const ACCOUNT_LIST_SCOPE = 'billing-accounts'

const ACCOUNT_STATUS_COLOR: Record<string, string> = {
  active: 'green',
  frozen: 'orange',
  closed: 'default',
  disabled: 'default',
}

const TX_TYPE_COLOR: Record<string, string> = {
  GRANT: 'green',
  DEDUCT: 'red',
  RESERVE: 'blue',
  RELEASE: 'cyan',
  SETTLE: 'orange',
  REFUND_RECLAIM: 'purple',
}

type TabKey =
  | 'overview'
  | 'lots'
  | 'transactions'
  | 'reservations'
  | 'orders'
  | 'refunds'
  | 'adjustments'

const TAB_KEYS: TabKey[] = [
  'overview', 'lots', 'transactions', 'reservations', 'orders', 'refunds', 'adjustments',
]

const ADJUST_TYPE_LABEL: Record<string, string> = {
  grant: '后台发放（ADJUST_GRANT）',
  deduct: '后台扣除（DEDUCT）',
  compensate: '补偿发放（ADJUST_COMPENSATION）',
}

function SignedCreditTag({ micro }: { micro: number }) {
  if (!micro) return <Tag>0 积分</Tag>
  const positive = micro > 0
  return (
    <Tag color={positive ? 'green' : 'red'}>
      {positive ? '+' : '−'} {formatCredits(Math.abs(micro))} 积分
    </Tag>
  )
}

function AccountDetailPageInner({ accountId }: { accountId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canAdjust = hasPerm('billing.account.adjust')
  const canAudit = hasPerm('billing.audit.read')
  const url = useUrlQuery()

  const tabParam = url.get('tab', 'overview')
  const tab: TabKey = (TAB_KEYS as string[]).includes(tabParam) ? tabParam as TabKey : 'overview'
  const txType = url.get('tx_type', '')

  const [detail, setDetail] = useState<BillingAccountDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [adjustOpen, setAdjustOpen] = useState(false)
  const [feedback, setFeedback] = useState<{
    result: CreditAdjustResult
    type: string
    amountMicro: number
    validityDays: number
    reason: string
    at: string
  } | null>(null)

  const load = useCallback(async () => {
    if (!accountId) return
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.getAccount(accountId)
      setDetail(res)
    } catch (err) {
      setError(errorMessage(err, '账户详情加载失败'))
      setDetail(null)
    } finally {
      setLoading(false)
    }
  }, [accountId])

  useEffect(() => { void load() }, [load])

  const wallet = detail?.wallet ?? null
  const account = detail?.account
  const lots = detail?.lots ?? []
  const transactions = detail?.transactions ?? []
  const reservations = detail?.reservations ?? []

  const preauthOutstanding = useMemo(
    () => reservations.reduce((sum, item) => sum + Math.max(0, Number(item.outstanding_micro) || 0), 0),
    [reservations],
  )
  const adjustable = Boolean(canAdjust && account?.status === 'active' && wallet?.status === 'active')

  const txTypeOptions = useMemo(() => {
    const keys = new Set<string>(Object.keys(BILLING_TX_TYPE_MAP))
    for (const item of transactions) keys.add(item.type)
    return [...keys].map((key) => ({
      value: key,
      label: `${BILLING_TX_TYPE_MAP[key] ?? '未知类型'}（${key}）`,
    }))
  }, [transactions])

  const filteredTransactions = useMemo(() => {
    if (!txType) return transactions
    return transactions.filter((item) => item.type === txType)
  }, [transactions, txType])

  function setTab(next: TabKey) {
    url.setParams({ tab: next === 'overview' ? undefined : next })
  }

  if (error && !detail) {
    return (
      <div className="cq-ops-page">
        <PageHeader
          title="账户详情"
          actions={(
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate(listBackLink('/billing/accounts', ACCOUNT_LIST_SCOPE))}>
              返回列表
            </Button>
          )}
        />
        <Alert
          type="error"
          showIcon
          title="账户详情加载失败"
          description={(
            <div className="cq-ops-stack">
              <span>{error}</span>
              <div className="cq-ops-row">
                <Button icon={<ReloadOutlined />} onClick={() => void load()}>重试</Button>
                <Button onClick={() => navigate('/billing/accounts')}>返回账户列表</Button>
              </div>
            </div>
          )}
        />
      </div>
    )
  }

  const lotColumns: ColumnsType<BillingAccountDetail['lots'][number]> = [
    {
      title: '批次标识',
      key: 'lot_id',
      width: 230,
      render: (_, record) => <span className="cq-ops-code">{record.lot_id}</span>,
    },
    {
      title: '批次来源',
      key: 'source',
      width: 190,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{statusLabel(BILLING_LOT_SOURCE_MAP, record.source, record.source || '—')}</span>
          <span className="cq-ops-inline-muted cq-ops-code">{record.source || '—'}</span>
        </div>
      ),
    },
    {
      title: '初始积分',
      key: 'granted',
      width: 150,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <CreditsText micro={record.granted_micro} />
          <span className="cq-ops-inline-muted cq-ops-num">{formatNumber(record.granted_micro)} micro</span>
        </div>
      ),
    },
    {
      title: '剩余积分',
      key: 'remaining',
      width: 150,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <CreditsText micro={record.remaining_micro} />
          <span className="cq-ops-inline-muted cq-ops-num">{formatNumber(record.remaining_micro)} micro</span>
        </div>
      ),
    },
    {
      title: '冻结积分',
      key: 'frozen',
      width: 120,
      render: (_, record) => <CreditsText micro={record.frozen_micro} />,
    },
    {
      title: '已使用积分',
      key: 'consumed',
      width: 120,
      render: (_, record) => <CreditsText micro={record.consumed_micro} />,
    },
    {
      title: '已过期积分',
      key: 'expired',
      width: 120,
      render: (_, record) => <CreditsText micro={record.expired_micro} />,
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '过期时间',
      key: 'expires_at',
      width: 170,
      render: (_, record) => (record.expires_at ? formatDateTime(record.expires_at) : '长期有效'),
    },
    {
      title: '批次状态',
      key: 'status',
      width: 110,
      render: (_, record) => (
        <Tag color={record.status === 'active' ? 'green' : 'default'}>
          {statusLabel(BILLING_LOT_STATUS_MAP, record.status, record.status || '—')}
        </Tag>
      ),
    },
  ]

  const txColumns: ColumnsType<BillingAccountDetail['transactions'][number]> = [
    {
      title: '流水 ID',
      key: 'tx_id',
      width: 240,
      render: (_, record) => <span className="cq-ops-code">{record.tx_id}</span>,
    },
    {
      title: '发生时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '变动类型',
      key: 'type',
      width: 190,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Tag color={TX_TYPE_COLOR[record.type] ?? 'default'}>
            {statusLabel(BILLING_TX_TYPE_MAP, record.type, record.type)}
          </Tag>
          <span className="cq-ops-inline-muted cq-ops-code">{record.type}</span>
        </div>
      ),
    },
    {
      title: '积分变化',
      key: 'amount',
      width: 160,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <SignedCreditTag micro={record.amount_micro} />
          <span className="cq-ops-inline-muted cq-ops-num">{formatNumber(record.amount_micro)} micro</span>
        </div>
      ),
    },
    {
      title: '可用积分变动',
      key: 'available_delta',
      width: 150,
      render: (_, record) => <SignedCreditTag micro={record.available_delta_micro} />,
    },
    {
      title: '冻结积分变动',
      key: 'frozen_delta',
      width: 150,
      render: (_, record) => <SignedCreditTag micro={record.frozen_delta_micro} />,
    },
    {
      title: '变动后可用余额',
      key: 'balance_after',
      width: 170,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <CreditsText micro={record.balance_after_micro} />
          <span className="cq-ops-inline-muted cq-ops-num">{formatNumber(record.balance_after_micro)} micro</span>
        </div>
      ),
    },
    {
      title: '变动原因 / 操作人 / 关联单号',
      key: 'ref',
      width: 200,
      render: () => (
        <span className="cq-ops-muted">接口未返回（缺口）</span>
      ),
    },
  ]

  const reservationColumns: ColumnsType<BillingAccountDetail['reservations'][number]> = [
    {
      title: '预扣标识',
      key: 'reservation_id',
      width: 240,
      render: (_, record) => <span className="cq-ops-code">{record.reservation_id}</span>,
    },
    {
      title: '计费上下文 ID',
      key: 'context_id',
      width: 240,
      render: (_, record) => <span className="cq-ops-code">{record.context_id}</span>,
    },
    {
      title: '预扣积分',
      key: 'amount',
      width: 160,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <CreditsText micro={record.amount_micro} />
          <span className="cq-ops-inline-muted cq-ops-num">{formatNumber(record.amount_micro)} micro</span>
        </div>
      ),
    },
    {
      title: '剩余未结',
      key: 'outstanding',
      width: 160,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <CreditsText micro={record.outstanding_micro} />
          <span className="cq-ops-inline-muted cq-ops-num">{formatNumber(record.outstanding_micro)} micro</span>
        </div>
      ),
    },
    {
      title: '预扣状态',
      key: 'status',
      width: 130,
      render: (_, record) => (
        <Tag color={record.status === 'settled' ? 'default' : record.status === 'reserved' ? 'processing' : 'default'}>
          {statusLabel(BILLING_RESERVATION_STATUS_MAP, record.status, record.status)}
        </Tag>
      ),
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
  ]

  const overviewTab = account ? (
    <div className="cq-ops-stack">
      {canAdjust && !adjustable && (
        <Alert
          type="warning"
          showIcon
          title="当前账户/钱包非正常状态，不提供积分调整入口"
          description="冻结或关闭状态的账户/钱包禁止任何资金调整（后端强制），仅可只读查看余额、批次、流水与预扣；如需处理请先由后端核验账户状态。"
        />
      )}
      {!canAdjust && (
        <div className="cq-ops-inline-notice">
          当前账号缺少 <span className="cq-ops-code">billing.account.adjust</span> 权限，仅可只读查看；页面不展示积分调整入口。
        </div>
      )}
      <DetailPanel title="账户与钱包资产">
        <div className="cq-ops-stack">
          <Descriptions
            bordered
            size="small"
            column={2}
            items={[
              { key: 'account_id', label: '账户 ID', children: <span className="cq-ops-code">{account.account_id}</span> },
              { key: 'user', label: '用户（脱敏）', children: account.masked_user_id || '—' },
              {
                key: 'account_status',
                label: '账户状态',
                children: (
                  <Tag color={ACCOUNT_STATUS_COLOR[account.status] ?? 'default'}>
                    {statusLabel(BILLING_ACCOUNT_STATUS_MAP, account.status)}
                  </Tag>
                ),
              },
              {
                key: 'wallet_status',
                label: '钱包状态',
                children: wallet ? (
                  <Tag color={wallet.status === 'active' ? 'green' : 'orange'}>
                    {statusLabel(BILLING_WALLET_STATUS_MAP, wallet.status)}
                  </Tag>
                ) : '无钱包',
              },
              { key: 'wallet_id', label: '钱包 ID', children: wallet ? <span className="cq-ops-code">{wallet.wallet_id}</span> : '—' },
              { key: 'created', label: '账户创建时间', children: formatDateTime(account.created_at) },
              {
                key: 'available',
                label: '可用积分',
                children: wallet ? (
                  <span>
                    {formatCreditsUnit(wallet.available_micro)}
                    <span className="cq-ops-unit-hint">（{formatNumber(wallet.available_micro)} micro）</span>
                  </span>
                ) : '—',
              },
              {
                key: 'frozen',
                label: '冻结积分',
                children: wallet ? (
                  <span>
                    {formatCreditsUnit(wallet.frozen_micro)}
                    <span className="cq-ops-unit-hint">（{formatNumber(wallet.frozen_micro)} micro）</span>
                  </span>
                ) : '—',
              },
              {
                key: 'preauth',
                label: '预扣未结（预扣记录汇总）',
                children: (
                  <span>
                    {formatCreditsUnit(preauthOutstanding)}
                    <span className="cq-ops-unit-hint">
                      （{formatNumber(preauthOutstanding)} micro · 基于已返回 {reservations.length} 条预扣记录汇总）
                    </span>
                  </span>
                ),
              },
              {
                key: 'lifetime_topup',
                label: '累计入账（lifetime_topup_micro）',
                children: wallet ? (
                  <span>
                    {formatCreditsUnit(wallet.lifetime_topup_micro)}
                    <span className="cq-ops-unit-hint">（{formatNumber(wallet.lifetime_topup_micro)} micro）</span>
                  </span>
                ) : '—',
              },
              {
                key: 'lifetime_consumed',
                label: '累计消费（lifetime_consumed_micro）',
                children: wallet ? (
                  <span>
                    {formatCreditsUnit(wallet.lifetime_consumed_micro)}
                    <span className="cq-ops-unit-hint">（{formatNumber(wallet.lifetime_consumed_micro)} micro）</span>
                  </span>
                ) : '—',
              },
            ]}
          />
          <div className="cq-ops-form-hint">
            字段口径说明：累计入账为后端 lifetime_topup_micro（不含补偿类发放入账）；累计消费为 lifetime_consumed_micro（含后台扣除与任务结算消费，具体以流水为准）。
            账户详情接口未返回：最近变动时间、用户详细资料（昵称/手机号）、钱包级预扣金额字段，本页不推测或从其他页面拼凑（接口缺口）。
          </div>
        </div>
      </DetailPanel>

      <DetailPanel title="关联业务与资产视图入口">
        <RelatedLinks
          items={[
            {
              key: 'lots',
              title: '积分批次',
              description: '查看批次来源、初始/剩余/冻结/已使用/已过期积分与有效期',
              meta: `${lots.length} 条（接口最多返回最近 100 条）`,
              onClick: () => setTab('lots'),
            },
            {
              key: 'transactions',
              title: '账户流水',
              description: '查看 append-only 积分流水与正负方向变动',
              meta: `${transactions.length} 条（接口最多返回最近 100 条）`,
              onClick: () => setTab('transactions'),
            },
            {
              key: 'reservations',
              title: '预扣记录',
              description: '查看预扣冻结、剩余未结与状态',
              meta: `${reservations.length} 条（接口最多返回最近 100 条）`,
              onClick: () => setTab('reservations'),
            },
            {
              key: 'orders',
              title: '关联订单',
              description: '当前接口不支持按账户查询订单，且账户仅返回脱敏 user_id、订单未返回 account_id（接口缺口）',
              disabled: true,
              disabledReason: '缺少 user_id / account_id 关联字段与按账户查询接口',
            },
            {
              key: 'refunds',
              title: '关联退款',
              description: '退款列表不支持按账户查询，退款详情未返回 user_id / account_id（接口缺口）',
              disabled: true,
              disabledReason: '缺少 account_id 关联字段与按账户查询接口',
            },
            {
              key: 'recon',
              title: '对账处置记录',
              description: '流水与差异处置结果未返回账户 ID / 流水号，无法按账户定位对账处置（接口缺口）',
              disabled: true,
              disabledReason: '缺少账户/流水关联标识',
            },
            {
              key: 'audit',
              title: '计费审计',
              description: canAudit
                ? '进入计费审计查看账户调整等审计记录（审计接口不支持按目标账户 ID 筛选，需按动作筛选后人工核对）'
                : '需 billing.audit.read 权限',
              disabled: !canAudit,
              disabledReason: '缺少 billing.audit.read 权限',
              onClick: canAudit ? () => navigate('/billing/audit') : undefined,
            },
          ]}
        />
      </DetailPanel>
    </div>
  ) : null

  const tabsItems = detail ? [
    { key: 'overview', label: '账户概览', children: overviewTab },
    {
      key: 'lots',
      label: `积分批次（${lots.length}）`,
      children: (
        <div className="cq-ops-stack">
          <div className="cq-ops-inline-notice">
            批次数据来自账户详情接口（<span className="cq-ops-code">lots</span>），最多返回最近 100 条；批次积分 = 初始 = 已使用 + 剩余 + 冻结 + 已过期（以后端字段为准，本页不通过流水反推批次余额）。
          </div>
          <Table
            rowKey="lot_id"
            size="small"
            columns={lotColumns}
            dataSource={lots}
            pagination={lots.length > 10 ? { pageSize: 10, showTotal: (count) => `共 ${count} 个批次` } : false}
            scroll={{ x: 1420 }}
            locale={{
              emptyText: (
                <div className="cq-ops-state-block">
                  <strong>暂无积分批次</strong>
                  <span>账户尚未通过注册赠送、签到、套餐或后台发放入账。</span>
                </div>
              ),
            }}
          />
        </div>
      ),
    },
    {
      key: 'transactions',
      label: `账户流水（${transactions.length}）`,
      children: (
        <div className="cq-ops-stack">
          <div className="cq-ops-inline-notice">
            <div>
              <strong>字段能力说明：</strong>流水接口未返回变动原因（reason）、操作人、关联业务单号（ref_type/ref_id）、批次号/lot_id、变动前余额字段；
              本页不猜测原因、不将流水类型映射为具体业务原因（接口缺口）。
            </div>
            <div>
              当前返回字段：<span className="cq-ops-code">tx_id / type / amount_micro / available_delta_micro / frozen_delta_micro / balance_after_micro / created_at</span>；
              流水 append-only 只读，接口最多返回最近 100 条且无分页参数。
            </div>
          </div>
          <FilterBar
            actions={(
              <Button
                onClick={() => url.setParams({ tx_type: undefined })}
                disabled={!txType}
              >
                重置筛选
              </Button>
            )}
          >
            <FilterField label="变动类型（当前已返回流水范围内筛选）">
              <Select
                allowClear
                style={{ width: 240 }}
                placeholder="全部类型"
                value={txType || undefined}
                options={txTypeOptions}
                onChange={(value) => url.setParams({ tx_type: value })}
              />
            </FilterField>
          </FilterBar>
          <Table
            rowKey="tx_id"
            size="small"
            columns={txColumns}
            dataSource={filteredTransactions}
            pagination={filteredTransactions.length > 10 ? { pageSize: 10, showTotal: (count) => `共 ${count} 条流水` } : false}
            scroll={{ x: 1720 }}
            locale={{
              emptyText: (
                <div className="cq-ops-state-block">
                  <strong>{transactions.length === 0 ? '暂无账户流水' : '当前类型筛选下无流水'}</strong>
                  <span>
                    {transactions.length === 0
                      ? '账户尚未发生积分发放、扣除、预扣或结算。'
                      : '调整变动类型筛选或重置筛选后重试。'}
                  </span>
                </div>
              ),
            }}
          />
        </div>
      ),
    },
    {
      key: 'reservations',
      label: `预扣记录（${reservations.length}）`,
      children: (
        <div className="cq-ops-stack">
          <div className="cq-ops-inline-notice">
            预扣记录来自账户详情接口（<span className="cq-ops-code">reservations</span>），最多返回最近 100 条。
            接口未返回确认/释放时间、关联订单或任务 ID（仅返回 <span className="cq-ops-code">context_id</span> 计费上下文标识，不提供任务/订单跳转）；如需定位对应消费请以后续后端补充字段为准（接口缺口）。
          </div>
          <Table
            rowKey="reservation_id"
            size="small"
            columns={reservationColumns}
            dataSource={reservations}
            pagination={reservations.length > 10 ? { pageSize: 10, showTotal: (count) => `共 ${count} 条预扣记录` } : false}
            scroll={{ x: 1100 }}
            locale={{
              emptyText: (
                <div className="cq-ops-state-block">
                  <strong>暂无预扣记录</strong>
                  <span>账户尚未产生任务级积分预扣冻结。</span>
                </div>
              ),
            }}
          />
        </div>
      ),
    },
    {
      key: 'orders',
      label: '关联订单',
      children: (
        <DetailPanel title="关联订单（接口能力限制）">
          <div className="cq-ops-stack">
            <Alert
              type="warning"
              showIcon
              title="当前无法提供真实关联订单"
              description="账户详情仅返回脱敏用户标识（masked_user_id），未返回 user_id / account_id；订单列表与详情接口不接受 account_id 查询，也未返回 account_id。不能通过前端遍历全量订单冒充账户关联查询。"
            />
            <div className="cq-ops-inline-notice">
              <strong>所需后端能力：</strong>订单列表/详情返回 buyer_user_id / account_id，或新增按 account_id 查询订单的接口。
              <div className="cq-ops-form-hint">关联跳转必须基于真实标识；本页不提供带假筛选效果的跳转。</div>
            </div>
            <div className="cq-ops-row">
              <Button onClick={() => navigate('/billing/orders')}>前往订单管理（手动按订单号 / 用户 ID 查询）</Button>
            </div>
          </div>
        </DetailPanel>
      ),
    },
    {
      key: 'refunds',
      label: '关联退款',
      children: (
        <DetailPanel title="关联退款（接口能力限制）">
          <div className="cq-ops-stack">
            <Alert
              type="warning"
              showIcon
              title="当前无法提供真实关联退款"
              description="账户详情未返回 user_id / account_id；退款列表接口仅支持 status / order_id / user_id(精确) / 分页，不允许按 account_id 查询，退款详情也未返回 user_id / account_id。不能遍历全量退款冒充账户关联。"
            />
            <div className="cq-ops-inline-notice">
              <strong>所需后端能力：</strong>退款列表/详情返回 account_id 或提供按 account_id 查询退款接口；同时补充 refund 详情中的 credit_reclaim_tx_id 以便关联回收流水。
            </div>
            <div className="cq-ops-row">
              <Button onClick={() => navigate('/billing/refunds')}>前往退款管理（手动按订单 ID / 用户 ID 查询）</Button>
            </div>
          </div>
        </DetailPanel>
      ),
    },
    {
      key: 'adjustments',
      label: '调整记录',
      children: (
        <DetailPanel title="调整记录（接口能力限制）">
          <div className="cq-ops-stack">
            <Alert
              type="warning"
              showIcon
              title="后端无独立调整记录查询接口，且流水字段不足以可靠区分后台调整"
              description="账户流水接口未返回 reason / 操作人 / ref_type / ref_id / lot_id / source；流水类型 GRANT 同时用于套餐、签到、注册赠送与后台发放/补偿，DEDUCT 仅表示扣减类型而非来源。本页不根据流水类型虚构调整原因或记录。"
            />
            <div className="cq-ops-inline-notice">
              <strong>当前可核对的真实入口：</strong>计费审计记录（动作 <span className="cq-ops-code">billing.account.grant</span> /{' '}
              <span className="cq-ops-code">billing.account.deduct</span> /{' '}
              <span className="cq-ops-code">billing.account.compensate</span> 等，包含操作人、操作原因与操作后结果数据）；
              但审计接口仅支持按动作精确筛选与分页，不支持按目标账户 ID 筛选，进入审计页后需按动作筛选手工核对。
              <div className="cq-ops-form-hint">
                调整接口返回结果仅包含 status / lot_id（仅发放）/ amount_micro / available_micro / frozen_micro，未返回流水 ID（接口缺口）。
              </div>
            </div>
            <div className="cq-ops-row">
              {canAudit ? (
                <Button
                  icon={<AuditOutlined />}
                  onClick={() => navigate('/billing/audit')}
                >
                  前往计费审计（需按动作筛选，不支持按账户筛选）
                </Button>
              ) : (
                <span className="cq-ops-inline-muted">
                  当前账号缺少 billing.audit.read 权限，无法查看计费审计记录。
                </span>
              )}
            </div>
          </div>
        </DetailPanel>
      ),
    },
  ] : []

  const feedbackType = feedback
    ? (feedback.result.status === 'created' ? 'success' : feedback.result.status === 'duplicate' ? 'info' : 'warning')
    : 'info'

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="账户详情"
        description={account ? (
          <>
            账户 <span className="cq-ops-code">{account.account_id}</span>
            {' '}· 用户 {account.masked_user_id || '—'}
            {' '}· 账户状态 {statusLabel(BILLING_ACCOUNT_STATUS_MAP, account.status)}
          </>
        ) : '正在加载账户信息…'}
        actions={(
          <>
            <Button
              icon={<ArrowLeftOutlined />}
              onClick={() => navigate(listBackLink('/billing/accounts', ACCOUNT_LIST_SCOPE))}
            >
              返回列表
            </Button>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
            {detail && canAdjust && (
              adjustable ? (
                <Button type="primary" onClick={() => setAdjustOpen(true)}>
                  调整积分（发放 / 扣除 / 补偿）
                </Button>
              ) : (
                <Tooltip title="账户或钱包非正常状态（后端禁止资金调整）">
                  <span>
                    <Button type="primary" disabled>调整积分</Button>
                  </span>
                </Tooltip>
              )
            )}
          </>
        )}
      />

      {error && <Alert type="error" showIcon title={error} />}
      {loading && !detail && <Alert type="info" showIcon title="正在加载账户详情…" />}

      {detail && account && (
        <>
          <SummaryStrip
            loading={loading && !detail}
            items={[
              {
                key: 'available',
                label: '可用积分',
                value: wallet ? formatCreditsUnit(wallet.available_micro) : undefined,
                hint: wallet ? `${formatNumber(wallet.available_micro)} micro` : '无钱包',
                tone: 'primary',
                definition: '来自钱包 available_micro，展示单位为积分（1 积分 = 1,000,000 micro）',
              },
              {
                key: 'frozen',
                label: '冻结积分',
                value: wallet ? formatCreditsUnit(wallet.frozen_micro) : undefined,
                hint: wallet ? `${formatNumber(wallet.frozen_micro)} micro` : '无钱包',
                tone: wallet && wallet.frozen_micro > 0 ? 'warning' : 'default',
                definition: '来自钱包 frozen_micro（任务预扣占用，非实际消费）',
              },
              {
                key: 'preauth',
                label: '预扣未结',
                value: formatCreditsUnit(preauthOutstanding),
                hint: `预扣记录汇总（${reservations.length} 条，接口最多返回最近 100 条）`,
                definition: '对账户详情返回的预扣记录 outstanding_micro 求和；后端未提供钱包级预扣字段',
              },
              {
                key: 'topup',
                label: '累计入账',
                value: wallet ? formatCreditsUnit(wallet.lifetime_topup_micro) : undefined,
                hint: wallet ? `${formatNumber(wallet.lifetime_topup_micro)} micro · lifetime_topup_micro` : '—',
                definition: '后端 lifetime_topup_micro 字段（不含补偿类发放入账，具体以流水为准）',
              },
              {
                key: 'consumed',
                label: '累计消费',
                value: wallet ? formatCreditsUnit(wallet.lifetime_consumed_micro) : undefined,
                hint: wallet ? `${formatNumber(wallet.lifetime_consumed_micro)} micro · lifetime_consumed_micro` : '—',
                definition: '后端 lifetime_consumed_micro 字段（含后台扣除与任务结算消费，具体以流水为准）',
              },
            ]}
          />

          {feedback && (
            <Alert
              type={feedbackType}
              showIcon
              closable
              onClose={() => setFeedback(null)}
              title={`本次调整结果：${feedback.result.status}`}
              description={(
                <div className="cq-ops-stack-tight">
                  <span>
                    {ADJUST_TYPE_LABEL[feedback.type] ?? feedback.type} · {formatCreditsUnit(feedback.amountMicro)}
                    {feedback.validityDays > 0 ? ` · 有效期 ${feedback.validityDays} 天` : ''}
                    {feedback.reason ? ` · 原因：${feedback.reason}` : ''}
                  </span>
                  <span>
                    {feedback.result.status === 'created'
                      ? '已生成积分批次与 append-only 流水，未直接改写历史记录。'
                      : feedback.result.status === 'duplicate'
                        ? '幂等重复：后端未重复记账。'
                        : feedback.result.detail || `操作返回：${feedback.result.status}`}
                  </span>
                  {feedback.result.available_micro !== undefined && (
                    <span>
                      后端返回当前可用：{formatCreditsUnit(feedback.result.available_micro)}
                      {feedback.result.frozen_micro !== undefined
                        ? `；冻结：${formatCreditsUnit(feedback.result.frozen_micro)}`
                        : ''}
                    </span>
                  )}
                  {feedback.result.lot_id && (
                    <span>
                      新增积分批次 <span className="cq-ops-code">{feedback.result.lot_id}</span>
                      {' '}
                      <Button size="small" type="link" style={{ paddingInline: 4 }} onClick={() => setTab('lots')}>
                        查看积分批次
                      </Button>
                    </span>
                  )}
                  <span className="cq-ops-inline-muted">
                    时间：{formatDateTime(feedback.at)} · 后端未返回流水 ID，无法直接定位单条流水（接口缺口）；页面已重新加载账户真实数据。
                  </span>
                </div>
              )}
            />
          )}

          <Tabs
            activeKey={tab}
            onChange={(key) => setTab(key as TabKey)}
            items={tabsItems}
            destroyOnHidden
          />

          <BillingAccountAdjustModal
            open={adjustOpen}
            detail={detail}
            preauthOutstanding={preauthOutstanding}
            onClose={() => setAdjustOpen(false)}
            onSuccess={(result, meta) => {
              setFeedback({ result, ...meta, at: new Date().toISOString() })
              setAdjustOpen(false)
              if (result.status === 'created') {
                const text = meta.type === 'deduct'
                  ? `已扣除 ${formatCreditsUnit(meta.amountMicro)}`
                  : `已发放 ${formatCreditsUnit(meta.amountMicro)}`
                message.success(text)
              } else if (result.status === 'duplicate') {
                message.info('该请求已处理（幂等重复，不重复记账）')
              } else {
                message.warning(result.detail || `操作返回：${result.status}`)
              }
              void load()
            }}
          />
        </>
      )}
    </div>
  )
}

export default function BillingAccountDetailPage({ accountId }: { accountId: string }) {
  return <AccountDetailPageInner accountId={accountId} />
}
