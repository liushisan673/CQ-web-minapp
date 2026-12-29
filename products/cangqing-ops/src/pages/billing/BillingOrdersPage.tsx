import { useCallback, useEffect, useState } from 'react'
import {
  Alert, App, Button, Descriptions, Drawer, Input, Select, Space, Steps, Table, Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, ReloadOutlined } from '@ant-design/icons'
import {
  billingOpsApi,
  type Order,
  type OrderDetail,
  type PaymentDetailResponse,
} from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { navigate } from '../../router/hash'
import { formatCentsToYuan, formatCredits, formatDateTime } from '../../utils/format'
import {
  BILLING_ORDER_STATUS_MAP,
  BILLING_PAYMENT_STATUS_MAP,
  BILLING_REFUND_STATUS_MAP,
  statusLabel,
} from '../../utils/statusMaps'

const ORDER_STATUS_COLOR: Record<string, string> = {
  created: 'default',
  pending_payment: 'processing',
  paid: 'gold',
  fulfilled: 'success',
  closed: 'default',
  partially_refunded: 'orange',
  refunded: 'red',
}

const CHANNEL_OPTIONS = [
  { value: 'wechat_web', label: '微信支付（Web）' },
  { value: 'alipay_web', label: '支付宝（Web）' },
  { value: 'wechat_miniapp', label: '微信支付（小程序）' },
  { value: 'mock', label: '测试替身（非生产）' },
]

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

// ------------------------------------------------------------------ 列表
export default function BillingOrdersPage() {
  const [items, setItems] = useState<Order[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [orderIdFilter, setOrderIdFilter] = useState('')
  const [userIdFilter, setUserIdFilter] = useState('')
  const [status, setStatus] = useState<string | undefined>()
  const [channel, setChannel] = useState<string | undefined>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listOrders({
        order_id: orderIdFilter.trim() || undefined,
        user_id: userIdFilter.trim() || undefined,
        status, channel, page, page_size: pageSize,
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
  }, [orderIdFilter, userIdFilter, status, channel, page, pageSize])

  useEffect(() => { void load() }, [load])

  const columns: ColumnsType<Order> = [
    {
      title: '订单',
      key: 'order',
      width: 300,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-code">{record.out_trade_no}</span>
          <span className="cq-ops-inline-muted">
            {record.package_snapshot?.name || record.package_id || '—'}
            {record.package_snapshot?.version ? ` · v${record.package_snapshot.version}` : ''}
          </span>
        </div>
      ),
    },
    {
      title: '用户（脱敏）',
      dataIndex: 'masked_user_id',
      key: 'user',
      width: 150,
      render: (value: string) => value || '—',
    },
    {
      title: '金额',
      key: 'amount',
      width: 110,
      render: (_, record) => formatCentsToYuan(record.amount_cents),
    },
    {
      title: '客户端 / 渠道',
      key: 'channel',
      width: 170,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{record.client_type === 'miniapp' ? '小程序' : 'Web'}</span>
          <span className="cq-ops-inline-muted">{record.channel || '—'}</span>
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
      title: '创建时间',
      dataIndex: 'created_at',
      key: 'created_at',
      width: 170,
      render: (value: string) => formatDateTime(value),
    },
    {
      title: '操作',
      key: 'actions',
      width: 100,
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
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>订单与支付</h2>
          <p className="cq-ops-page-desc">
            订单与支付异常排查、查单、幂等重放履约与关闭未支付订单；
            <strong>支付成功（paid）≠ 积分到账（fulfilled）</strong>，两者分开展示，不把已支付显示为已到账。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
        </div>
      </div>

      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <Select
            allowClear
            placeholder="订单状态"
            value={status}
            style={{ width: 190 }}
            options={ORDER_STATUS_OPTIONS}
            onChange={(value) => { setStatus(value); setPage(1) }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <Select
            allowClear
            placeholder="支付渠道"
            value={channel}
            style={{ width: 170 }}
            options={CHANNEL_OPTIONS}
            onChange={(value) => { setChannel(value); setPage(1) }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <Input
            allowClear
            placeholder="订单号 / 商户单号"
            value={orderIdFilter}
            onChange={(event) => { setOrderIdFilter(event.target.value); setPage(1) }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <Input
            allowClear
            placeholder="用户 user_id（精确）"
            value={userIdFilter}
            onChange={(event) => { setUserIdFilter(event.target.value); setPage(1) }}
          />
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}

      <Table<Order>
        rowKey="order_id"
        loading={loading}
        columns={columns}
        dataSource={items}
        scroll={{ x: 1180 }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          showTotal: (count) => `共 ${count} 笔订单`,
          onChange: (nextPage, nextSize) => {
            setPage(nextPage)
            if (nextSize !== pageSize) {
              setPageSize(nextSize)
              setPage(1)
            }
          },
        }}
      />
    </div>
  )
}

// ------------------------------------------------------------------ 详情
function orderStepItems(detail: OrderDetail) {
  const { order } = detail
  const paidDone = Boolean(order.paid_at) || ['paid', 'fulfilled', 'partially_refunded', 'refunded'].includes(order.status)
  const fulfilledDone = order.status === 'fulfilled' || Boolean(order.fulfilled_at)
  const closed = order.status === 'closed'
  return [
    { title: '创建订单', description: formatDateTime(order.created_at), status: 'finish' as const },
    {
      title: '支付',
      description: paidDone ? formatDateTime(order.paid_at) : closed ? '订单已关闭' : '等待支付',
      status: paidDone ? ('finish' as const) : closed ? ('error' as const) : ('process' as const),
    },
    {
      title: '支付成功',
      description: paidDone ? formatDateTime(order.paid_at) : '未支付',
      status: paidDone ? ('finish' as const) : ('wait' as const),
    },
    {
      title: '积分到账（履约）',
      description: fulfilledDone ? formatDateTime(order.fulfilled_at) : paidDone ? '已支付待履约，尚未到账' : '待支付后履约',
      status: fulfilledDone ? ('finish' as const) : paidDone ? ('process' as const) : ('wait' as const),
    },
  ]
}

export function BillingOrderDetailPage({ orderId }: { orderId: string }) {
  const { message, modal } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.payment.manage')

  const [detail, setDetail] = useState<OrderDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [paymentDrawer, setPaymentDrawer] = useState<PaymentDetailResponse | null>(null)
  const [paymentLoading, setPaymentLoading] = useState(false)
  const [paymentError, setPaymentError] = useState<string | null>(null)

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
    try {
      const res = await billingOpsApi.queryChannel(orderId)
      modal.info({
        title: '查单结果（本地记录）',
        width: 560,
        content: (
          <div className="cq-ops-stack">
            <div>订单状态：{statusLabel(BILLING_ORDER_STATUS_MAP, res.order_status)}</div>
            <div>渠道：{res.channel || '—'}</div>
            <div>渠道查单能力：{res.channel_query_supported ? '支持' : '不支持（以上为本地记录状态）'}</div>
            <div>
              本地支付交易：
              {res.transaction
                ? `${res.transaction.transaction_id}（${statusLabel(BILLING_PAYMENT_STATUS_MAP, res.transaction.status)}）`
                : '无'}
            </div>
            <div className="cq-ops-muted">{res.detail}</div>
          </div>
        ),
      })
      await load()
    } catch (err) {
      message.error(errorMessage(err, '查单失败'))
    }
  }

  async function handleReplay(reason: string) {
    try {
      const res = await billingOpsApi.replayFulfillment(orderId, reason)
      if (res.status === 'fulfilled' || res.status === 'already_fulfilled') {
        message.success(
          res.status === 'already_fulfilled'
            ? '订单已履约（幂等重放未重复发放）'
            : `重放成功：积分 ${formatCredits(res.credits_micro ?? 0)}，会员 ${res.member_days ?? 0} 天`,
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

  if (error && !detail) {
    return (
      <div className="cq-ops-page">
        <div className="cq-ops-page-header">
          <div className="cq-ops-page-header-left">
            <h2>订单详情</h2>
          </div>
          <div className="cq-ops-page-actions">
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/billing/orders')}>返回列表</Button>
          </div>
        </div>
        <Alert type="error" showIcon title={error} />
      </div>
    )
  }

  const order = detail?.order
  const canClose = order && ['created', 'pending_payment'].includes(order.status)
  const canReplay = order && order.status === 'paid'

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>订单详情</h2>
          <p className="cq-ops-page-desc">
            {order ? (
              <>
                商户单号 <span className="cq-ops-code">{order.out_trade_no}</span>
                {' '}· 用户 {order.masked_user_id || '—'}
              </>
            ) : '正在加载订单信息…'}
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ArrowLeftOutlined />} onClick={() => navigate('/billing/orders')}>返回列表</Button>
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}

      {detail && order && (
        <>
          <div className="cq-ops-provider-card">
            <div className="cq-ops-provider-card-body">
              <div className="cq-ops-section-title">状态机（支付成功与积分到账分开展示）</div>
              <Steps size="small" items={orderStepItems(detail)} />
              {order.status === 'paid' && (
                <Alert
                  type="warning"
                  showIcon
                  style={{ marginTop: 12 }}
                  title="订单已支付但尚未完成履约到账"
                  description="支付成功不等于积分到账。可查看履约 Outbox 状态，必要时使用「重放履约」（幂等，不会重复发放积分）。"
                />
              )}
              {order.status === 'partially_refunded' || order.status === 'refunded' ? (
                <Alert
                  type="info"
                  showIcon
                  style={{ marginTop: 12 }}
                  title={order.status === 'refunded' ? '订单已全额退款' : '订单已部分退款'}
                  description="退款双轴状态见下方退款记录；人民币退款与积分回收分别跟踪。"
                />
              ) : null}
            </div>
          </div>

          <div className="cq-ops-provider-card">
            <div className="cq-ops-provider-card-body">
              <div className="cq-ops-section-title">
                订单信息 / 套餐条款快照
                <Space style={{ marginInlineStart: 8 }}>
                  <Button size="small" loading={loading} onClick={() => void load()}>刷新订单</Button>
                  {canManage && (
                    <Button size="small" onClick={() => void handleQueryChannel()}>查询渠道</Button>
                  )}
                  {canManage && (
                    <SensitiveAction
                      buttonText="重放履约"
                      size="small"
                      title="幂等重放履约（补齐积分到账）"
                      description="仅对已支付订单生效；履约幂等，积分与会员只会发放一次，不重复记账。"
                      disabled={!canReplay}
                      confirmText="确认重放"
                      onConfirm={handleReplay}
                    />
                  )}
                  {canManage && (
                    <SensitiveAction
                      buttonText="关闭订单"
                      size="small"
                      danger
                      title="关闭未支付订单"
                      description="仅未支付订单可关闭；关闭后不可再支付，支付交易标记为已关闭。"
                      disabled={!canClose}
                      confirmText="确认关闭"
                      onConfirm={handleClose}
                    />
                  )}
                </Space>
              </div>
              <Descriptions
                bordered
                size="small"
                column={2}
                items={[
                  {
                    key: 'order_id',
                    label: '订单 ID',
                    children: <span className="cq-ops-code">{order.order_id}</span>,
                  },
                  {
                    key: 'out_trade_no',
                    label: '商户单号',
                    children: <span className="cq-ops-code">{order.out_trade_no}</span>,
                  },
                  {
                    key: 'user',
                    label: '用户（脱敏）',
                    children: order.masked_user_id || '—',
                  },
                  {
                    key: 'status',
                    label: '订单状态',
                    children: (
                      <Tag color={ORDER_STATUS_COLOR[order.status] ?? 'default'}>
                        {statusLabel(BILLING_ORDER_STATUS_MAP, order.status)}
                      </Tag>
                    ),
                  },
                  {
                    key: 'package',
                    label: '套餐快照',
                    children: order.package_snapshot?.name
                      ? `${order.package_snapshot.name}（${order.package_snapshot.code ?? ''} v${order.package_snapshot.version ?? '—'}）`
                      : order.package_id || '—',
                  },
                  {
                    key: 'snapshot_terms',
                    label: '快照条款',
                    children: order.package_snapshot
                      ? `积分 ${formatCredits(order.package_snapshot.credits_micro ?? 0)} · 会员 ${order.package_snapshot.member_days ?? 0} 天 · 积分有效期 ${order.package_snapshot.validity_days ?? 0} 天`
                      : '—',
                  },
                  {
                    key: 'amount',
                    label: '金额',
                    children: `${formatCentsToYuan(order.amount_cents)}（${order.amount_cents} 分）`,
                  },
                  {
                    key: 'channel',
                    label: '客户端 / 渠道',
                    children: `${order.client_type === 'miniapp' ? '小程序' : 'Web'} · ${order.channel || '—'}`,
                  },
                  {
                    key: 'merchant_scope',
                    label: '商户范围',
                    children: order.merchant_scope || '—',
                  },
                  {
                    key: 'created_at',
                    label: '创建时间',
                    children: formatDateTime(order.created_at),
                  },
                  {
                    key: 'paid_at',
                    label: '支付时间',
                    children: order.paid_at ? formatDateTime(order.paid_at) : '—',
                  },
                  {
                    key: 'fulfilled_at',
                    label: '履约到账时间',
                    children: order.fulfilled_at ? formatDateTime(order.fulfilled_at) : '—',
                  },
                  {
                    key: 'closed_at',
                    label: '关闭时间',
                    children: order.closed_at ? formatDateTime(order.closed_at) : '—',
                  },
                  {
                    key: 'updated_at',
                    label: '更新时间',
                    children: formatDateTime(order.updated_at),
                  },
                ]}
              />
            </div>
          </div>

          <div className="cq-ops-provider-card">
            <div className="cq-ops-provider-card-body">
              <div className="cq-ops-section-title">支付交易</div>
              <Table
                rowKey="transaction_id"
                size="small"
                pagination={false}
                dataSource={detail.payments}
                columns={[
                  {
                    title: '交易 ID',
                    key: 'transaction_id',
                    width: 240,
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
                        <span>{record.channel}</span>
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
                    width: 180,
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
            </div>
          </div>

          <div className="cq-ops-provider-card">
            <div className="cq-ops-provider-card-body">
              <div className="cq-ops-section-title">履约 Outbox</div>
              {detail.fulfillment ? (
                <Descriptions
                  bordered
                  size="small"
                  column={2}
                  items={[
                    {
                      key: 'fulfillment_status',
                      label: '履约事件状态',
                      children: (
                        <Tag color={detail.fulfillment.status === 'succeeded' ? 'success' : 'processing'}>
                          {detail.fulfillment.status}
                        </Tag>
                      ),
                    },
                    { key: 'attempts', label: '尝试次数', children: String(detail.fulfillment.attempts) },
                    {
                      key: 'last_error',
                      label: '最近错误',
                      children: detail.fulfillment.last_error || '—',
                    },
                    {
                      key: 'updated_at',
                      label: '更新时间',
                      children: formatDateTime(detail.fulfillment.updated_at),
                    },
                  ]}
                />
              ) : (
                <div className="cq-ops-muted">尚未生成履约 Outbox 事件（订单未支付或支付回调未处理）。</div>
              )}
            </div>
          </div>

          <div className="cq-ops-provider-card">
            <div className="cq-ops-provider-card-body">
              <div className="cq-ops-section-title">
                退款记录
                <Space style={{ marginInlineStart: 8 }}>
                  <Button size="small" onClick={() => navigate('/billing/refunds')}>前往退款管理</Button>
                </Space>
              </div>
              {detail.refunds.length === 0 ? (
                <div className="cq-ops-muted">该订单暂无退款记录。</div>
              ) : (
                <Table
                  rowKey="refund_id"
                  size="small"
                  pagination={false}
                  dataSource={detail.refunds}
                  columns={[
                    {
                      title: '退款单号',
                      key: 'refund_no',
                      width: 220,
                      render: (_: unknown, record: OrderDetail['refunds'][number]) => (
                        <span className="cq-ops-code">{record.refund_no}</span>
                      ),
                    },
                    {
                      title: '金额',
                      key: 'amount',
                      width: 110,
                      render: (_: unknown, record: OrderDetail['refunds'][number]) => formatCentsToYuan(record.amount_cents),
                    },
                    {
                      title: '退款状态',
                      key: 'status',
                      width: 110,
                      render: (_: unknown, record: OrderDetail['refunds'][number]) => (
                        statusLabel(BILLING_REFUND_STATUS_MAP, record.status)
                      ),
                    },
                    {
                      title: '支付退款轴',
                      dataIndex: 'payment_refund_status',
                      key: 'payment_refund_status',
                      width: 120,
                    },
                    {
                      title: '积分回收轴',
                      dataIndex: 'credit_reclaim_status',
                      key: 'credit_reclaim_status',
                      width: 120,
                    },
                    {
                      title: '申请原因 / 时间',
                      key: 'reason',
                      width: 220,
                      render: (_: unknown, record: OrderDetail['refunds'][number]) => (
                        <div className="cq-ops-stack-tight">
                          <span>{record.reason || '—'}</span>
                          <span className="cq-ops-inline-muted">{formatDateTime(record.created_at)}</span>
                        </div>
                      ),
                    },
                  ]}
                />
              )}
            </div>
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
                  children: `${paymentDrawer.transaction.channel} · ${paymentDrawer.transaction.channel_trade_no || '—'}`,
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
