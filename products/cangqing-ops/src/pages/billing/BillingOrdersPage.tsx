import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App, Button, Descriptions, Drawer, Input, Select, Space, Table, Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, ReloadOutlined } from '@ant-design/icons'
import {
  billingOpsApi,
  type Order,
  type OrderDetail,
  type PaymentDetailResponse,
  type QueryChannelResult,
} from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import DetailPanel from '../../components/common/DetailPanel'
import FilterBar, { FilterField } from '../../components/common/FilterBar'
import OperationHistory, { type OperationHistoryItem } from '../../components/common/OperationHistory'
import PageHeader from '../../components/common/PageHeader'
import RelatedLinks from '../../components/common/RelatedLinks'
import SummaryStrip from '../../components/common/SummaryStrip'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useUrlQuery } from '../../hooks/useUrlQuery'
import { navigate } from '../../router/hash'
import { formatCentsToYuan, formatCreditsUnit, formatDateTime } from '../../utils/format'
import { opsLink, rememberListQuery, recallListQuery } from '../../utils/links'
import {
  BILLING_FULFILLMENT_STATUS_MAP,
  BILLING_ORDER_STATUS_MAP,
  BILLING_PAYMENT_STATUS_MAP,
  BILLING_REFUND_STATUS_MAP,
  BILLING_AXIS_STATUS_MAP,
  statusLabel,
} from '../../utils/statusMaps'
import { CHANNEL_LABEL, CHANNEL_OPTIONS, channelLabel, clientLabel } from './billingMeta'

const ORDER_STATUS_COLOR: Record<string, string> = {
  created: 'default',
  pending_payment: 'processing',
  paid: 'gold',
  fulfilled: 'success',
  closed: 'default',
  partially_refunded: 'orange',
  refunded: 'red',
}

const ORDER_STATUS_OPTIONS = Object.entries(BILLING_ORDER_STATUS_MAP).map(([value, label]) => ({
  value, label,
}))

const PAYMENT_STATUS_COLOR: Record<string, string> = {
  created: 'default',
  pending: 'processing',
  success: 'success',
  failed: 'error',
  closed: 'default',
}

const ORDER_LIST_SCOPE = 'billing-orders'

// ------------------------------------------------------------------ 列表
export default function BillingOrdersPage() {
  const url = useUrlQuery()
  const status = url.get('status', '')
  const channel = url.get('channel', '')
  const orderIdParam = url.get('order_id', '')
  const userIdParam = url.get('user_id', '')
  const page = Math.max(1, url.getNumber('page', 1))

  const [orderIdInput, setOrderIdInput] = useState(orderIdParam)
  const [userIdInput, setUserIdInput] = useState(userIdParam)

  const [items, setItems] = useState<Order[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [summary, setSummary] = useState<{
    total: number
    pending: number
    paid: number
    fulfilled: number
    refunded: number
  } | null>(null)
  const [summaryLoading, setSummaryLoading] = useState(false)
  const pageSize = 20

  useEffect(() => {
    setOrderIdInput(orderIdParam)
  }, [orderIdParam])
  useEffect(() => {
    setUserIdInput(userIdParam)
  }, [userIdParam])

  // 列表当前筛选写入 session，详情返回时恢复。
  useEffect(() => {
    rememberListQuery(ORDER_LIST_SCOPE, url.query)
  }, [url.query])

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listOrders({
        order_id: orderIdParam || undefined,
        user_id: userIdParam || undefined,
        status: status || undefined,
        channel: channel || undefined,
        page,
        page_size: pageSize,
      })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setError(errorMessage(err, '订单列表加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [orderIdParam, userIdParam, status, channel, page])

  useEffect(() => { void load() }, [load])

  const loadSummary = useCallback(async () => {
    setSummaryLoading(true)
    try {
      const statuses = Object.keys(BILLING_ORDER_STATUS_MAP)
      const results = await Promise.all(
        statuses.map(async (key) => {
          const res = await billingOpsApi.listOrders({ status: key, page: 1, page_size: 1 })
          return [key, res.total ?? 0] as const
        }),
      )
      const counts: Record<string, number> = Object.fromEntries(results)
      const totalAll = statuses.reduce((sum, key) => sum + (counts[key] ?? 0), 0)
      setSummary({
        total: totalAll,
        pending: (counts.created ?? 0) + (counts.pending_payment ?? 0),
        paid: counts.paid ?? 0,
        fulfilled: counts.fulfilled ?? 0,
        refunded: (counts.partially_refunded ?? 0) + (counts.refunded ?? 0),
      })
    } catch {
      setSummary(null)
    } finally {
      setSummaryLoading(false)
    }
  }, [])

  useEffect(() => { void loadSummary() }, [loadSummary])

  function resetFilters() {
    url.setParams({
      status: undefined, channel: undefined, order_id: undefined, user_id: undefined, page: undefined,
    })
  }

  const columns: ColumnsType<Order> = [
    {
      title: '订单',
      key: 'order',
      width: 280,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-code">{record.out_trade_no}</span>
          <span className="cq-ops-inline-muted">
            <span className="cq-ops-code">{record.order_id}</span>
          </span>
        </div>
      ),
    },
    {
      title: '用户（脱敏）',
      dataIndex: 'masked_user_id',
      key: 'user',
      width: 140,
      render: (value: string) => value || '—',
    },
    {
      title: '套餐 / 商品（下单快照）',
      key: 'package',
      width: 230,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{record.package_snapshot?.name || record.package_id || '—'}</span>
          <span className="cq-ops-inline-muted">
            {record.package_snapshot?.code
              ? `${record.package_snapshot.code} · v${record.package_snapshot.version ?? '—'}`
              : '无套餐快照'}
          </span>
        </div>
      ),
    },
    {
      title: '金额',
      key: 'amount',
      width: 110,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-num">{formatCentsToYuan(record.amount_cents)}</span>
          <span className="cq-ops-inline-muted">{record.currency || 'CNY'}</span>
        </div>
      ),
    },
    {
      title: '订单状态',
      key: 'status',
      width: 170,
      render: (_, record) => (
        <Tag color={ORDER_STATUS_COLOR[record.status] ?? 'default'}>
          {statusLabel(BILLING_ORDER_STATUS_MAP, record.status)}
        </Tag>
      ),
    },
    {
      title: '支付 / 履约（真实时间字段）',
      key: 'axes',
      width: 200,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>
            {record.paid_at
              ? <Tag color="gold">已支付 · {formatDateTime(record.paid_at)}</Tag>
              : <Tag>未记录支付时间</Tag>}
          </span>
          <span>
            {record.fulfilled_at
              ? <Tag color="green">已到账 · {formatDateTime(record.fulfilled_at)}</Tag>
              : <Tag>未记录到账时间</Tag>}
          </span>
        </div>
      ),
    },
    {
      title: '客户端 / 渠道',
      key: 'channel',
      width: 180,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{clientLabel(record.client_type)}</span>
          <span className="cq-ops-inline-muted">{channelLabel(record.channel)}</span>
        </div>
      ),
    },
    {
      title: '创建时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 110,
      fixed: 'right',
      render: (_, record) => (
        <Button
          size="small"
          onClick={() => navigate(`/billing/orders/${encodeURIComponent(record.order_id)}`)}
        >
          查看详情
        </Button>
      ),
    },
  ]

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="订单与支付"
        description="订单查询、支付异常排查、查单、幂等重放履约与关闭未支付订单；支付成功（paid）与积分到账（fulfilled）分开展示。列表仅支持后端真实筛选条件，其他筛选暂以接口缺口说明。"
        actions={(
          <>
            <Button
              icon={<ReloadOutlined />}
              loading={loading || summaryLoading}
              onClick={() => { void load(); void loadSummary() }}
            >
              刷新
            </Button>
          </>
        )}
      />

      <SummaryStrip
        loading={summaryLoading && !summary}
        items={[
          {
            key: 'total',
            label: '订单总数',
            value: summary ? summary.total : undefined,
            hint: '各订单状态真实计数之和',
            tone: 'primary',
            definition: '无全局统计接口；按后端订单状态枚举逐状态请求 list total 后求和，统计时点为本次刷新',
          },
          {
            key: 'pending',
            label: '待支付',
            value: summary ? summary.pending : undefined,
            hint: 'created + pending_payment',
            tone: summary && summary.pending > 0 ? 'warning' : 'default',
            definition: 'status 为 created 与 pending_payment 的订单真实计数之和',
          },
          {
            key: 'paid',
            label: '已支付待履约',
            value: summary ? summary.paid : undefined,
            hint: 'status = paid（支付成功 ≠ 到账）',
            tone: summary && summary.paid > 0 ? 'warning' : 'default',
            active: status === 'paid',
            definition: 'status 为 paid 的订单数（已支付但未完成履约到账），点击按该状态筛选',
            onClick: () => url.setParams({ status: status === 'paid' ? undefined : 'paid', page: undefined }),
          },
          {
            key: 'fulfilled',
            label: '已履约到账',
            value: summary ? summary.fulfilled : undefined,
            hint: 'status = fulfilled',
            tone: 'success',
            active: status === 'fulfilled',
            definition: 'status 为 fulfilled 的订单数，点击按该状态筛选',
            onClick: () => url.setParams({ status: status === 'fulfilled' ? undefined : 'fulfilled', page: undefined }),
          },
          {
            key: 'refunded',
            label: '退款相关订单',
            value: summary ? summary.refunded : undefined,
            hint: 'partially_refunded + refunded',
            tone: summary && summary.refunded > 0 ? 'danger' : 'default',
            definition: 'status 为 partially_refunded 与 refunded 的订单真实计数之和',
          },
        ]}
      />

      <FilterBar actions={<Button onClick={resetFilters}>重置筛选</Button>}>
        <FilterField label="订单状态">
          <Select
            allowClear
            style={{ width: 190 }}
            placeholder="全部状态"
            value={status || undefined}
            options={ORDER_STATUS_OPTIONS}
            onChange={(value) => url.setParams({ status: value, page: undefined })}
          />
        </FilterField>
        <FilterField label="支付渠道">
          <Select
            allowClear
            style={{ width: 170 }}
            placeholder="全部渠道"
            value={channel || undefined}
            options={CHANNEL_OPTIONS}
            onChange={(value) => url.setParams({ channel: value, page: undefined })}
          />
        </FilterField>
        <FilterField label="订单号 / 商户单号（精确）" grow>
          <Input.Search
            allowClear
            enterButton="查询"
            placeholder="输入订单 ID 或商户单号"
            value={orderIdInput}
            onChange={(event) => setOrderIdInput(event.target.value)}
            onSearch={(value) => url.setParams({ order_id: value.trim() || undefined, page: undefined })}
          />
        </FilterField>
        <FilterField label="用户 user_id（精确）">
          <Input.Search
            allowClear
            enterButton="查询"
            placeholder="完整 user_id"
            style={{ width: 220 }}
            value={userIdInput}
            onChange={(event) => setUserIdInput(event.target.value)}
            onSearch={(value) => url.setParams({ user_id: value.trim() || undefined, page: undefined })}
          />
        </FilterField>
      </FilterBar>

      <div className="cq-ops-inline-notice">
        当前订单列表接口仅支持：订单号/商户单号、user_id、订单状态、支付渠道、分页（均已同步到 URL）。
        暂不支持：时间范围、套餐/商品、支付状态、履约状态、退款状态、异常交易筛选（接口缺口）；<strong>列表接口不返回支付交易/履约/退款字段</strong>，
        相关状态轴需进入订单详情查看，本页不通过订单状态推断支付或履约结果。
      </div>

      {error && (
        <Alert
          type="error"
          showIcon
          title={error}
          action={<Button size="small" onClick={() => void load()}>重试</Button>}
        />
      )}

      <Table<Order>
        rowKey="order_id"
        loading={loading}
        columns={columns}
        dataSource={items}
        scroll={{ x: 1640 }}
        locale={{
          emptyText: (
            <div className="cq-ops-state-block">
              <strong>没有符合条件的订单</strong>
              <span>调整筛选条件或重置筛选后重试；若无任何订单，请确认用户端已下单或测试数据已创建。</span>
            </div>
          ),
        }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: false,
          showTotal: (count) => `共 ${count} 笔订单`,
          onChange: (next) => url.setParams({ page: next > 1 ? next : undefined }),
        }}
      />
    </div>
  )
}

// ------------------------------------------------------------------ 详情
export function BillingOrderDetailPage({ orderId }: { orderId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.payment.manage')

  const [detail, setDetail] = useState<OrderDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [paymentDrawer, setPaymentDrawer] = useState<PaymentDetailResponse | null>(null)
  const [paymentLoading, setPaymentLoading] = useState(false)
  const [paymentError, setPaymentError] = useState<string | null>(null)

  const [queryState, setQueryState] = useState<{
    loading: boolean
    result: QueryChannelResult | null
    error: string | null
    at: string | null
  }>({ loading: false, result: null, error: null, at: null })

  const load = useCallback(async () => {
    if (!orderId) return
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.getOrder(orderId)
      setDetail(res)
    } catch (err) {
      setError(errorMessage(err, '订单详情加载失败'))
      setDetail(null)
    } finally {
      setLoading(false)
    }
  }, [orderId])

  useEffect(() => { void load() }, [load])

  async function openPayment(transactionId: string) {
    setPaymentDrawer(null)
    setPaymentError(null)
    setPaymentLoading(true)
    try {
      const res = await billingOpsApi.getPayment(transactionId)
      setPaymentDrawer(res)
    } catch (err) {
      setPaymentError(errorMessage(err, '支付详情加载失败'))
    } finally {
      setPaymentLoading(false)
    }
  }

  async function handleQueryChannel() {
    setQueryState((prev) => ({ ...prev, loading: true, error: null }))
    try {
      const res = await billingOpsApi.queryChannel(orderId)
      setQueryState({ loading: false, result: res, error: null, at: new Date().toISOString() })
      message.success('查单请求已返回')
      await load()
    } catch (err) {
      const detailText = errorMessage(err, '查单失败')
      setQueryState({ loading: false, result: null, error: detailText, at: new Date().toISOString() })
      message.error(detailText)
    }
  }

  async function handleReplay(reason: string) {
    try {
      const res = await billingOpsApi.replayFulfillment(orderId, reason)
      if (res.status === 'fulfilled' || res.status === 'already_fulfilled') {
        message.success(
          res.status === 'already_fulfilled'
            ? '订单已履约（幂等重放未重复发放）'
            : `重放成功：积分 ${formatCreditsUnit(res.credits_micro ?? 0)}，会员 ${res.member_days ?? 0} 天`,
        )
      } else {
        message.warning(`未执行履约：${res.status}`)
      }
      await load()
    } catch (err) {
      message.error(errorMessage(err, '重放履约失败'))
      throw err
    }
  }

  async function handleClose(reason: string) {
    try {
      await billingOpsApi.closeOrder(orderId, reason)
      message.success('订单已关闭')
      await load()
    } catch (err) {
      message.error(errorMessage(err, '关闭订单失败'))
      throw err
    }
  }

  const order = detail?.order
  const canClose = Boolean(order && ['created', 'pending_payment'].includes(order.status))
  const canReplay = Boolean(order && order.status === 'paid')

  const timelineItems: OperationHistoryItem[] = useMemo(() => {
    if (!detail || !order) return []
    const raw: Array<{ time: string; title: string; description?: string; tone?: OperationHistoryItem['tone'] }> = []
    if (order.created_at) raw.push({ time: order.created_at, title: '创建订单', description: `商户单号 ${order.out_trade_no}` })
    if (order.paid_at) raw.push({ time: order.paid_at, title: '支付成功（paid_at）', description: '支付成功不代表积分已到账' })
    if (order.fulfilled_at) raw.push({ time: order.fulfilled_at, title: '履约到账（fulfilled_at）', tone: 'success' })
    if (order.closed_at) raw.push({ time: order.closed_at, title: '订单关闭（closed_at）', tone: 'warning' })
    for (const refund of detail.refunds) {
      if (refund.created_at) raw.push({ time: refund.created_at, title: `退款申请 ${refund.refund_no}`, description: `金额 ${formatCentsToYuan(refund.amount_cents)}` })
      if (refund.reviewed_at) raw.push({ time: refund.reviewed_at, title: `退款审核 ${refund.refund_no}`, description: `审核人 ${refund.reviewed_by || '—'}` })
      if (refund.completed_at) raw.push({ time: refund.completed_at, title: `退款完成 ${refund.refund_no}`, description: '支付退款轴与积分回收轴均完成' })
    }
    for (const payment of detail.payments) {
      if (payment.created_at) raw.push({ time: payment.created_at, title: `支付交易创建 ${payment.transaction_id}`, description: `渠道 ${channelLabel(payment.channel)} · 状态 ${statusLabel(BILLING_PAYMENT_STATUS_MAP, payment.status)}` })
    }
    return raw
      .sort((a, b) => String(b.time).localeCompare(String(a.time)))
      .map((item, index) => ({
        key: `${item.title}-${index}`,
        time: item.time,
        title: item.title,
        description: item.description,
        tone: item.tone,
      }))
  }, [detail, order])

  if (error && !detail) {
    return (
      <div className="cq-ops-page">
        <PageHeader
          title="订单详情"
          actions={(
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate(opsLink('/billing/orders') + (recallListQuery(ORDER_LIST_SCOPE) ? `?${recallListQuery(ORDER_LIST_SCOPE)}` : ''))}>
              返回列表
            </Button>
          )}
        />
        <Alert
          type="error"
          showIcon
          title="订单详情加载失败"
          description={(
            <div className="cq-ops-stack">
              <span>{error}</span>
              <div className="cq-ops-row">
                <Button icon={<ReloadOutlined />} onClick={() => void load()}>重试</Button>
                <Button onClick={() => navigate('/billing/orders')}>返回订单列表</Button>
              </div>
            </div>
          )}
        />
      </div>
    )
  }

  const storedListQuery = recallListQuery(ORDER_LIST_SCOPE)
  const backLink = opsLink('/billing/orders') + (storedListQuery ? `?${storedListQuery}` : '')
  const latestPayment = detail?.payments?.[0] ?? null
  const paymentAxisLabel = detail?.payments?.length
    ? (latestPayment ? statusLabel(BILLING_PAYMENT_STATUS_MAP, latestPayment.status) : '—')
    : '暂无支付交易'
  const fulfillmentStatus = detail?.fulfillment?.status ?? ''
  const fulfillmentLabel = fulfillmentStatus
    ? statusLabel(BILLING_FULFILLMENT_STATUS_MAP, fulfillmentStatus, fulfillmentStatus)
    : '尚未生成 Outbox 事件'
  const channelKeyValid = Boolean(order?.channel && Object.prototype.hasOwnProperty.call(CHANNEL_LABEL, order.channel))

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="订单详情"
        description={order ? (
          <>
            商户单号 <span className="cq-ops-code">{order.out_trade_no}</span>
            {' '}· 用户 {order.masked_user_id || '—'}
            {' '}· 金额 {formatCentsToYuan(order.amount_cents)}
          </>
        ) : '正在加载订单信息…'}
        actions={(
          <>
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate(backLink)}>返回列表</Button>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
            {order && canManage && (
              <Button loading={queryState.loading} onClick={() => void handleQueryChannel()}>查询渠道</Button>
            )}
            {order && canManage && (
              <SensitiveAction
                buttonText="重放履约"
                type="primary"
                title="幂等重放履约（补齐积分到账）"
                description="仅对已支付（paid）订单生效；履约幂等，积分与会员只会发放一次，不重复记账。"
                disabled={!canReplay}
                confirmText="确认重放"
                onConfirm={handleReplay}
              />
            )}
            {order && canManage && (
              <SensitiveAction
                buttonText="关闭订单"
                danger
                title="关闭未支付订单"
                description="仅未支付订单（created / pending_payment）可关闭；关闭后不可再支付，支付交易标记为已关闭。"
                disabled={!canClose}
                confirmText="确认关闭"
                onConfirm={handleClose}
              />
            )}
          </>
        )}
      />

      {error && <Alert type="error" showIcon title={error} />}

      {loading && !detail && <Alert type="info" showIcon title="正在加载订单详情…" />}

      {detail && order && (
        <>
          {order.status === 'paid' && (
            <Alert
              type="warning"
              showIcon
              title="订单已支付但尚未完成履约到账"
              description="支付成功不等于积分到账。请查看履约 Outbox 状态；必要时使用「重放履约」（幂等，不会重复发放积分）。"
            />
          )}
          {(order.status === 'partially_refunded' || order.status === 'refunded') && (
            <Alert
              type="info"
              showIcon
              title={order.status === 'refunded' ? '订单已全额退款' : '订单已部分退款'}
              description="退款为独立关联业务；退款双轴状态见下方退款记录，不覆盖订单生命周期状态。"
            />
          )}
          {detail.fulfillment && detail.fulfillment.status === 'failed' && (
            <Alert
              type="error"
              showIcon
              title="履约 Outbox 执行失败"
              description={`最近错误：${detail.fulfillment.last_error || '—'}；尝试次数 ${detail.fulfillment.attempts}`}
            />
          )}

          <div className="cq-ops-axis-grid">
            <DetailPanel title="订单生命周期">
              <div className="cq-ops-stack">
                <Space size={8} wrap>
                  <Tag color={ORDER_STATUS_COLOR[order.status] ?? 'default'}>
                    {statusLabel(BILLING_ORDER_STATUS_MAP, order.status)}
                  </Tag>
                  <span className="cq-ops-muted">订单状态 status</span>
                </Space>
                <div className="cq-ops-key-value">
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">创建时间</span>
                    <span className="cq-ops-key-value-value">{formatDateTime(order.created_at)}</span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">关闭时间</span>
                    <span className="cq-ops-key-value-value">{order.closed_at ? formatDateTime(order.closed_at) : '—'}</span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">更新时间</span>
                    <span className="cq-ops-key-value-value">{formatDateTime(order.updated_at)}</span>
                  </div>
                </div>
              </div>
            </DetailPanel>

            <DetailPanel title="支付生命周期">
              <div className="cq-ops-stack">
                <Space size={8} wrap>
                  {latestPayment ? (
                    <Tag color={PAYMENT_STATUS_COLOR[latestPayment.status] ?? 'default'}>
                      {paymentAxisLabel}
                    </Tag>
                  ) : <Tag>{paymentAxisLabel}</Tag>}
                  <span className="cq-ops-muted">来自支付交易记录</span>
                </Space>
                <div className="cq-ops-key-value">
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">支付交易数</span>
                    <span className="cq-ops-key-value-value">{detail.payments.length} 笔</span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">支付渠道</span>
                    <span className="cq-ops-key-value-value">{channelLabel(order.channel)}</span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">支付时间（paid_at）</span>
                    <span className="cq-ops-key-value-value">{order.paid_at ? formatDateTime(order.paid_at) : '—'}</span>
                  </div>
                </div>
              </div>
            </DetailPanel>

            <DetailPanel title="履约生命周期">
              <div className="cq-ops-stack">
                <Space size={8} wrap>
                  <Tag color={order.fulfilled_at ? 'success' : 'default'}>
                    {order.fulfilled_at ? '已到账（fulfilled_at）' : '未记录到账时间'}
                  </Tag>
                  <span className="cq-ops-muted">履约 Outbox：{fulfillmentLabel}</span>
                </Space>
                <div className="cq-ops-key-value">
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">履约到账时间</span>
                    <span className="cq-ops-key-value-value">{order.fulfilled_at ? formatDateTime(order.fulfilled_at) : '—'}</span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">Outbox 状态</span>
                    <span className="cq-ops-key-value-value">{fulfillmentLabel}</span>
                  </div>
                  <div className="cq-ops-key-value-item">
                    <span className="cq-ops-key-value-label">尝试次数</span>
                    <span className="cq-ops-key-value-value">
                      {detail.fulfillment ? String(detail.fulfillment.attempts) : '—'}
                    </span>
                  </div>
                </div>
              </div>
            </DetailPanel>
          </div>

          <DetailPanel title="订单基本信息">
            <Descriptions
              bordered
              size="small"
              column={2}
              items={[
                { key: 'order_id', label: '订单 ID', children: <span className="cq-ops-code">{order.order_id}</span> },
                { key: 'out_trade_no', label: '商户单号', children: <span className="cq-ops-code">{order.out_trade_no}</span> },
                { key: 'user', label: '用户（脱敏）', children: order.masked_user_id || '—' },
                {
                  key: 'package',
                  label: '套餐 / 商品（下单快照）',
                  children: order.package_snapshot?.name
                    ? `${order.package_snapshot.name}（${order.package_snapshot.code ?? ''} v${order.package_snapshot.version ?? '—'}）`
                    : order.package_id || '—',
                },
                {
                  key: 'terms',
                  label: '快照条款',
                  children: order.package_snapshot ? (
                    `积分 ${formatCreditsUnit(order.package_snapshot.credits_micro ?? 0)} · 会员 ${order.package_snapshot.member_days ?? 0} 天 · 积分有效期 ${order.package_snapshot.validity_days ?? 0} 天`
                  ) : '—',
                },
                { key: 'amount', label: '金额', children: `${formatCentsToYuan(order.amount_cents)}（${order.amount_cents} 分 · ${order.currency || 'CNY'}）` },
                { key: 'client', label: '订单来源（客户端）', children: clientLabel(order.client_type) },
                { key: 'channel', label: '支付渠道', children: channelLabel(order.channel) },
                { key: 'merchant_scope', label: '商户范围', children: order.merchant_scope || '—' },
                { key: 'status', label: '订单生命周期状态', children: statusLabel(BILLING_ORDER_STATUS_MAP, order.status) },
                { key: 'created_at', label: '创建时间', children: formatDateTime(order.created_at) },
                { key: 'updated_at', label: '更新时间', children: formatDateTime(order.updated_at) },
                { key: 'paid_at', label: '支付时间', children: order.paid_at ? formatDateTime(order.paid_at) : '—' },
                { key: 'fulfilled_at', label: '履约到账时间', children: order.fulfilled_at ? formatDateTime(order.fulfilled_at) : '—' },
              ]}
            />
          </DetailPanel>

          <DetailPanel
            title={`支付信息（支付交易 ${detail.payments.length} 笔）`}
            description="支付交易状态为独立支付生命周期；支付成功 ≠ 积分到账。"
            flush
          >
            {detail.payments.length === 0 ? (
              <div className="cq-ops-state-block">
                <strong>暂无支付交易记录</strong>
                <span>订单可能尚未支付或支付回调尚未创建交易记录。</span>
              </div>
            ) : (
              <Table
                rowKey="transaction_id"
                size="small"
                pagination={false}
                dataSource={detail.payments}
                scroll={{ x: 980 }}
                columns={[
                  {
                    title: '交易 ID',
                    key: 'transaction_id',
                    width: 220,
                    render: (_: unknown, record: OrderDetail['payments'][number]) => (
                      <span className="cq-ops-code">{record.transaction_id}</span>
                    ),
                  },
                  {
                    title: '渠道 / 渠道交易号',
                    key: 'channel',
                    width: 220,
                    render: (_: unknown, record: OrderDetail['payments'][number]) => (
                      <div className="cq-ops-stack-tight">
                        <span>{channelLabel(record.channel)}</span>
                        <span className="cq-ops-inline-muted">{record.channel_trade_no || '—'}</span>
                      </div>
                    ),
                  },
                  {
                    title: '金额',
                    key: 'amount',
                    width: 110,
                    render: (_: unknown, record: OrderDetail['payments'][number]) => formatCentsToYuan(record.amount_cents),
                  },
                  {
                    title: '支付状态',
                    key: 'status',
                    width: 120,
                    render: (_: unknown, record: OrderDetail['payments'][number]) => (
                      <Tag color={PAYMENT_STATUS_COLOR[record.status] ?? 'default'}>
                        {statusLabel(BILLING_PAYMENT_STATUS_MAP, record.status)}
                      </Tag>
                    ),
                  },
                  {
                    title: '创建 / 更新',
                    key: 'time',
                    width: 190,
                    render: (_: unknown, record: OrderDetail['payments'][number]) => (
                      <div className="cq-ops-stack-tight">
                        <span>{formatDateTime(record.created_at)}</span>
                        <span className="cq-ops-inline-muted">{formatDateTime(record.updated_at)}</span>
                      </div>
                    ),
                  },
                  {
                    title: '操作',
                    key: 'actions',
                    width: 110,
                    render: (_: unknown, record: OrderDetail['payments'][number]) => (
                      <Button size="small" onClick={() => void openPayment(record.transaction_id)}>
                        回调详情
                      </Button>
                    ),
                  },
                ]}
              />
            )}
          </DetailPanel>

          <DetailPanel
            title="渠道查单结果"
            description="查单只读取并返回真实结果，不代表本地记录已被修改；操作后会重新加载订单详情。"
          >
            {queryState.loading ? (
              <div className="cq-ops-muted">正在查询渠道…</div>
            ) : queryState.error ? (
              <Alert
                type="error"
                showIcon
                title="查单失败"
                description={(
                  <div className="cq-ops-stack-tight">
                    <span>{queryState.error}</span>
                    {queryState.at && <span className="cq-ops-inline-muted">时间：{formatDateTime(queryState.at)}</span>}
                  </div>
                )}
              />
            ) : queryState.result ? (
              <div className="cq-ops-stack">
                <Alert
                  type={queryState.result.channel_query_supported ? 'info' : 'warning'}
                  showIcon
                  title={queryState.result.channel_query_supported ? '查单请求已返回' : '当前渠道未开通查单能力（结果为本地记录状态）'}
                  description={queryState.result.detail || '—'}
                />
                <Descriptions
                  bordered
                  size="small"
                  column={2}
                  items={[
                    { key: 'order_status', label: '返回订单状态', children: statusLabel(BILLING_ORDER_STATUS_MAP, queryState.result.order_status) },
                    { key: 'channel', label: '渠道', children: channelLabel(queryState.result.channel) },
                    {
                      key: 'supported',
                      label: '渠道查单能力',
                      children: queryState.result.channel_query_supported ? '支持' : '不支持',
                    },
                    {
                      key: 'tx',
                      label: '本地支付交易',
                      children: queryState.result.transaction
                        ? `${queryState.result.transaction.transaction_id}（${statusLabel(BILLING_PAYMENT_STATUS_MAP, queryState.result.transaction.status)}）`
                        : '无',
                    },
                    {
                      key: 'at',
                      label: '查询时间',
                      children: queryState.at ? formatDateTime(queryState.at) : '—',
                    },
                    { key: 'dialog', label: '返回说明', children: queryState.result.detail || '—' },
                  ]}
                />
                <div className="cq-ops-form-hint">已根据本次操作重新加载订单详情（页面数据以接口返回为准）。</div>
              </div>
            ) : (
              <div className="cq-ops-state-block">
                <strong>尚未执行查单</strong>
                <span>{canManage ? '点击右上角「查询渠道」查看后端真实返回结果；不会在失败时显示成功。' : '当前账号缺少 billing.payment.manage 权限，不可执行查单。'}</span>
              </div>
            )}
          </DetailPanel>

          <DetailPanel
            title={`履约信息（Outbox）`}
            description="履约结果来自订单 fulfilled_at 与 billing_outbox 记录；后端未返回积分发放明细批次（接口缺口）。"
          >
            {detail.fulfillment ? (
              <Descriptions
                bordered
                size="small"
                column={2}
                items={[
                  {
                    key: 'status',
                    label: 'Outbox 事件状态',
                    children: (
                      <Tag color={detail.fulfillment.status === 'succeeded' ? 'success' : detail.fulfillment.status === 'failed' ? 'error' : 'processing'}>
                        {statusLabel(BILLING_FULFILLMENT_STATUS_MAP, detail.fulfillment.status, detail.fulfillment.status)}
                      </Tag>
                    ),
                  },
                  { key: 'attempts', label: '尝试次数', children: String(detail.fulfillment.attempts) },
                  {
                    key: 'fulfilled_at',
                    label: '履约到账时间（订单）',
                    children: order.fulfilled_at ? formatDateTime(order.fulfilled_at) : '—',
                  },
                  { key: 'last_error', label: '最近错误', children: detail.fulfillment.last_error || '—' },
                  { key: 'updated_at', label: 'Outbox 更新时间', children: formatDateTime(detail.fulfillment.updated_at) },
                  {
                    key: 'note',
                    label: '说明',
                    children: 'Outbox 成功仅表示履约事件处理成功；积分批次明细请到账户流水核对（需账户标识，当前订单接口未返回）。',
                  },
                ]}
              />
            ) : (
              <div className="cq-ops-state-block">
                <strong>尚未生成履约 Outbox 事件</strong>
                <span>订单未支付或支付回调尚未处理时不会生成履约事件。当前订单状态：{statusLabel(BILLING_ORDER_STATUS_MAP, order.status)}。</span>
              </div>
            )}
          </DetailPanel>

          <DetailPanel
            title={`退款信息（${detail.refunds.length} 笔）`}
            description="退款为独立关联业务，不覆盖订单生命周期状态；支付退款轴与积分回收轴分开展示。"
            extra={(
              <Button
                size="small"
                onClick={() => navigate(opsLink('/billing/refunds', { order_id: order.order_id }))}
              >
                按本订单查看退款列表
              </Button>
            )}
            flush
          >
            {detail.refunds.length === 0 ? (
              <div className="cq-ops-state-block">
                <strong>该订单暂无退款记录</strong>
                <span>用户发起退款申请后会在此展示退款单与双轴状态。</span>
              </div>
            ) : (
              <Table
                rowKey="refund_id"
                size="small"
                pagination={false}
                dataSource={detail.refunds}
                scroll={{ x: 1080 }}
                columns={[
                  {
                    title: '退款单号',
                    key: 'refund_no',
                    width: 210,
                    render: (_: unknown, record: OrderDetail['refunds'][number]) => (
                      <span className="cq-ops-code">{record.refund_no}</span>
                    ),
                  },
                  {
                    title: '退款金额',
                    key: 'amount',
                    width: 110,
                    render: (_: unknown, record: OrderDetail['refunds'][number]) => formatCentsToYuan(record.amount_cents),
                  },
                  {
                    title: '申请状态',
                    key: 'status',
                    width: 110,
                    render: (_: unknown, record: OrderDetail['refunds'][number]) => (
                      statusLabel(BILLING_REFUND_STATUS_MAP, record.status)
                    ),
                  },
                  {
                    title: '支付退款轴',
                    key: 'payment_axis',
                    width: 140,
                    render: (_: unknown, record: OrderDetail['refunds'][number]) => (
                      <Tag>{statusLabel(BILLING_AXIS_STATUS_MAP, record.payment_refund_status)}</Tag>
                    ),
                  },
                  {
                    title: '积分回收轴',
                    key: 'credit_axis',
                    width: 140,
                    render: (_: unknown, record: OrderDetail['refunds'][number]) => (
                      <Tag>{statusLabel(BILLING_AXIS_STATUS_MAP, record.credit_reclaim_status)}</Tag>
                    ),
                  },
                  {
                    title: '申请时间 / 完成时间',
                    key: 'time',
                    width: 190,
                    render: (_: unknown, record: OrderDetail['refunds'][number]) => (
                      <div className="cq-ops-stack-tight">
                        <span>{formatDateTime(record.created_at)}</span>
                        <span className="cq-ops-inline-muted">
                          {record.completed_at ? formatDateTime(record.completed_at) : '未完成'}
                        </span>
                      </div>
                    ),
                  },
                  {
                    title: '操作',
                    key: 'actions',
                    width: 120,
                    render: (_: unknown, record: OrderDetail['refunds'][number]) => (
                      <Button
                        size="small"
                        onClick={() => navigate(`/billing/refunds/${encodeURIComponent(record.refund_id)}`)}
                      >
                        退款详情
                      </Button>
                    ),
                  },
                ]}
              />
            )}
          </DetailPanel>

          <div className="cq-ops-split">
            <DetailPanel
              title="操作与时间线"
              description="由订单/支付/退款真实时间字段整理，非独立订单事件日志（接口缺口）。"
            >
              <OperationHistory items={timelineItems} emptyText="暂无可展示的时间线记录" />
            </DetailPanel>

            <DetailPanel title="关联业务">
              <RelatedLinks
                items={[
                  {
                    key: 'refunds',
                    title: '退款管理（按本订单）',
                    description: '退款列表接口支持 order_id 精确筛选',
                    meta: order.order_id,
                    onClick: () => navigate(opsLink('/billing/refunds', { order_id: order.order_id })),
                  },
                  {
                    key: 'channel',
                    title: '支付渠道',
                    description: channelKeyValid
                      ? '查看当前支付渠道配置与状态（渠道页按 channel 参数选中）'
                      : '当前订单渠道标识未匹配已知渠道配置',
                    meta: channelLabel(order.channel),
                    disabled: !channelKeyValid,
                    disabledReason: '渠道标识未匹配已知渠道配置',
                    onClick: channelKeyValid
                      ? () => navigate(opsLink('/billing/payment-channels', { channel: order.channel }))
                      : undefined,
                  },
                  {
                    key: 'account',
                    title: '查看用户账户 / 账户流水',
                    description: '订单接口仅返回脱敏用户标识，未返回 user_id / account_id，暂无法定位账户（接口缺口）',
                    disabled: true,
                    disabledReason: '缺少 user_id / account_id 关联字段',
                  },
                  {
                    key: 'pricing',
                    title: '套餐管理',
                    description: order.package_snapshot?.code
                      ? `查看套餐编码 ${order.package_snapshot.code} 的当前版本与历史`
                      : '订单无套餐编码快照',
                    meta: order.package_snapshot?.code || '—',
                    disabled: !order.package_snapshot?.code,
                    disabledReason: '订单未保存套餐编码快照',
                    onClick: order.package_snapshot?.code
                      ? () => navigate(opsLink('/billing/packages', { q: order.package_snapshot?.code }))
                      : undefined,
                  },
                ]}
              />
            </DetailPanel>
          </div>
        </>
      )}

      <Drawer
        open={paymentLoading || Boolean(paymentDrawer) || Boolean(paymentError)}
        title="支付交易与回调摘要"
        width={560}
        onClose={() => { setPaymentDrawer(null); setPaymentError(null); setPaymentLoading(false) }}
        destroyOnHidden
      >
        {paymentError && <Alert type="error" showIcon title={paymentError} />}
        {paymentLoading && <div className="cq-ops-muted">正在加载支付详情…</div>}
        {paymentDrawer && (
          <div className="cq-ops-stack">
            <Descriptions
              bordered
              size="small"
              column={1}
              items={[
                {
                  key: 'tx',
                  label: '交易 ID',
                  children: <span className="cq-ops-code">{paymentDrawer.transaction.transaction_id}</span>,
                },
                {
                  key: 'order',
                  label: '订单',
                  children: `${paymentDrawer.transaction.order_out_trade_no} · ${formatCentsToYuan(paymentDrawer.transaction.order_amount_cents)}`,
                },
                {
                  key: 'channel',
                  label: '渠道 / 渠道交易号',
                  children: `${channelLabel(paymentDrawer.transaction.channel)} · ${paymentDrawer.transaction.channel_trade_no || '—'}`,
                },
                {
                  key: 'amount',
                  label: '交易金额',
                  children: formatCentsToYuan(paymentDrawer.transaction.amount_cents),
                },
                {
                  key: 'status',
                  label: '交易状态',
                  children: (
                    <Tag color={PAYMENT_STATUS_COLOR[paymentDrawer.transaction.status] ?? 'default'}>
                      {statusLabel(BILLING_PAYMENT_STATUS_MAP, paymentDrawer.transaction.status)}
                    </Tag>
                  ),
                },
                {
                  key: 'order_status',
                  label: '订单状态',
                  children: statusLabel(BILLING_ORDER_STATUS_MAP, paymentDrawer.transaction.order_status),
                },
                {
                  key: 'times',
                  label: '创建 / 更新',
                  children: `${formatDateTime(paymentDrawer.transaction.created_at)} / ${formatDateTime(paymentDrawer.transaction.updated_at)}`,
                },
              ]}
            />
            <div className="cq-ops-section-title">回调日志（append-only）</div>
            <div className="cq-ops-form-hint">
              当前支付详情接口仅返回回调时间、验签结果、是否已处理；回调报文摘要与失败原因请以后端日志为准（接口缺口）。
            </div>
            {paymentDrawer.callbacks.length === 0 ? (
              <div className="cq-ops-muted">暂无回调记录。</div>
            ) : (
              <Table
                rowKey="callback_id"
                size="small"
                pagination={false}
                dataSource={paymentDrawer.callbacks}
                columns={[
                  {
                    title: '时间',
                    key: 'created_at',
                    width: 170,
                    render: (_: unknown, record: PaymentDetailResponse['callbacks'][number]) => formatDateTime(record.created_at),
                  },
                  {
                    title: '验签结果',
                    dataIndex: 'verify_result',
                    key: 'verify_result',
                    width: 150,
                  },
                  {
                    title: '已处理',
                    key: 'processed',
                    width: 80,
                    render: (_: unknown, record: PaymentDetailResponse['callbacks'][number]) => (
                      record.processed ? <Tag color="green">是</Tag> : <Tag>否</Tag>
                    ),
                  },
                ]}
              />
            )}
          </div>
        )}
      </Drawer>
    </div>
  )
}
