import { useCallback, useEffect, useState } from 'react'
import {
  App, Button, Input, Modal, Select, Spin, Table, Tabs, Tag, Tooltip,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import {
  AccountBookOutlined,
  CrownOutlined,
  PlusCircleOutlined,
} from '@ant-design/icons'
import { api, ApiError } from '../api'
import type {
  BillingAccount,
  BillingCheckinRecord,
  BillingCheckinStatus,
  BillingLot,
  BillingMember,
  BillingOrder,
  BillingPackage,
  BillingPayResult,
  BillingRefund,
  BillingRunBill,
  BillingTransaction,
  BillingUsageEvent,
} from '../types'
import {
  AXIS_STATUS_MAP,
  LOT_SOURCE_MAP,
  ORDER_STATUS_MAP,
  REFUND_STATUS_MAP,
  RUN_STATUS_MAP,
  TX_TYPE_MAP,
  USAGE_EVENT_MAP,
  formatCents,
  formatCredits,
  mapLabel,
} from '../billingFormat'

const CHANNEL_OPTIONS = [
  { value: 'wechat_web', label: '微信支付' },
  { value: 'alipay_web', label: '支付宝' },
  { value: 'mock', label: '测试替身（仅测试环境）' },
]

function fmtTime(value?: string | null): string {
  if (!value) return '—'
  const d = new Date(value)
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString('zh-CN', { hour12: false })
}

function orderStatusColor(status: string): string {
  if (status === 'fulfilled') return 'success'
  if (status === 'paid') return 'processing'
  if (status === 'closed') return 'default'
  if (status === 'refunded' || status === 'partially_refunded') return 'warning'
  return 'default'
}

type PayDialogState = {
  stage: 'loading' | 'pending' | 'paid_wait' | 'fulfilled' | 'error'
  pkgName: string
  order?: BillingOrder
  pay?: BillingPayResult
  message?: string
}

export default function BillingPage() {
  const { message } = App.useApp()
  const [account, setAccount] = useState<BillingAccount | null>(null)
  const [accountLoading, setAccountLoading] = useState(true)
  const [accountError, setAccountError] = useState('')
  const [lots, setLots] = useState<BillingLot[]>([])
  const [tab, setTab] = useState('bills')
  const [channel, setChannel] = useState('wechat_web')

  // 账单：消费明细 + 积分流水
  const [usage, setUsage] = useState<BillingUsageEvent[]>([])
  const [usageTotal, setUsageTotal] = useState(0)
  const [usagePage, setUsagePage] = useState(1)
  const [usageLoading, setUsageLoading] = useState(false)
  const [txs, setTxs] = useState<BillingTransaction[]>([])
  const [txTotal, setTxTotal] = useState(0)
  const [txPage, setTxPage] = useState(1)
  const [txLoading, setTxLoading] = useState(false)
  const [runBill, setRunBill] = useState<BillingRunBill | null>(null)
  const [runBillLoading, setRunBillLoading] = useState(false)

  // 充值：订单 + 退款
  const [orders, setOrders] = useState<BillingOrder[]>([])
  const [ordersTotal, setOrdersTotal] = useState(0)
  const [ordersPage, setOrdersPage] = useState(1)
  const [ordersLoading, setOrdersLoading] = useState(false)
  const [refunds, setRefunds] = useState<BillingRefund[]>([])
  const [refundsTotal, setRefundsTotal] = useState(0)
  const [refundsPage, setRefundsPage] = useState(1)
  const [refundsLoading, setRefundsLoading] = useState(false)
  const [refundOrder, setRefundOrder] = useState<BillingOrder | null>(null)
  const [refundReason, setRefundReason] = useState('')
  const [refundSubmitting, setRefundSubmitting] = useState(false)
  const [refundError, setRefundError] = useState('')
  const [refundTip, setRefundTip] = useState('')

  // 充值入口：套餐
  const [packages, setPackages] = useState<BillingPackage[]>([])
  const [packagesLoading, setPackagesLoading] = useState(false)
  const [packagesError, setPackagesError] = useState('')
  const [packagesEnabled, setPackagesEnabled] = useState(false)
  const [payDialog, setPayDialog] = useState<PayDialogState | null>(null)

  // 会员与签到
  const [member, setMember] = useState<BillingMember | null>(null)
  const [memberLoading, setMemberLoading] = useState(false)
  const [memberError, setMemberError] = useState('')
  const [checkin, setCheckin] = useState<BillingCheckinStatus | null>(null)
  const [checkinRecords, setCheckinRecords] = useState<BillingCheckinRecord[]>([])
  const [checkinLoading, setCheckinLoading] = useState(false)
  const [checkinSubmitting, setCheckinSubmitting] = useState(false)
  const [checkinError, setCheckinError] = useState('')

  const billingOff = account !== null && account.enabled === false

  const loadAccount = useCallback(async () => {
    setAccountLoading(true)
    setAccountError('')
    try {
      const result = await api.billingAccount()
      setAccount(result)
      if (result.enabled) {
        const lotRes = await api.billingLots(1, 20)
        setLots(lotRes.items || [])
      } else {
        setLots([])
      }
    } catch (caught) {
      setAccountError((caught as Error).message || '积分账户加载失败')
      setAccount(null)
    } finally {
      setAccountLoading(false)
    }
  }, [])

  useEffect(() => { void loadAccount() }, [loadAccount])

  const loadUsage = useCallback(async () => {
    if (billingOff) return
    setUsageLoading(true)
    try {
      const res = await api.billingUsage(usagePage, 10)
      setUsage(res.enabled ? (res.items || []) : [])
      setUsageTotal(res.enabled ? (res.total || 0) : 0)
    } catch (caught) {
      message.error((caught as Error).message || '消费明细加载失败')
      setUsage([])
      setUsageTotal(0)
    } finally {
      setUsageLoading(false)
    }
  }, [billingOff, usagePage, message])

  const loadTxs = useCallback(async () => {
    if (billingOff) return
    setTxLoading(true)
    try {
      const res = await api.billingTransactions(txPage, 10)
      setTxs(res.enabled ? (res.items || []) : [])
      setTxTotal(res.enabled ? (res.total || 0) : 0)
    } catch (caught) {
      message.error((caught as Error).message || '积分流水加载失败')
      setTxs([])
      setTxTotal(0)
    } finally {
      setTxLoading(false)
    }
  }, [billingOff, txPage, message])

  const loadOrders = useCallback(async () => {
    if (billingOff) return
    setOrdersLoading(true)
    try {
      const res = await api.billingOrders(ordersPage, 10)
      setOrders(res.enabled ? (res.items || []) : [])
      setOrdersTotal(res.enabled ? (res.total || 0) : 0)
    } catch (caught) {
      message.error((caught as Error).message || '充值记录加载失败')
      setOrders([])
      setOrdersTotal(0)
    } finally {
      setOrdersLoading(false)
    }
  }, [billingOff, ordersPage, message])

  const loadRefunds = useCallback(async () => {
    if (billingOff) return
    setRefundsLoading(true)
    try {
      const res = await api.billingRefunds(refundsPage, 10)
      setRefunds(res.enabled ? (res.items || []) : [])
      setRefundsTotal(res.enabled ? (res.total || 0) : 0)
    } catch (caught) {
      message.error((caught as Error).message || '退款记录加载失败')
      setRefunds([])
      setRefundsTotal(0)
    } finally {
      setRefundsLoading(false)
    }
  }, [billingOff, refundsPage, message])

  const loadPackages = useCallback(async () => {
    setPackagesLoading(true)
    setPackagesError('')
    try {
      const res = await api.billingPackages('web')
      setPackagesEnabled(Boolean(res.enabled))
      setPackages(res.enabled ? (res.items || []) : [])
    } catch (caught) {
      setPackagesEnabled(false)
      setPackages([])
      setPackagesError((caught as Error).message || '套餐加载失败')
    } finally {
      setPackagesLoading(false)
    }
  }, [])

  const loadMemberAndCheckin = useCallback(async () => {
    setMemberLoading(true)
    setMemberError('')
    try {
      const res = await api.billingMember()
      setMember(res)
    } catch (caught) {
      setMember(null)
      setMemberError((caught as Error).message || '会员信息加载失败')
    } finally {
      setMemberLoading(false)
    }
    setCheckinLoading(true)
    setCheckinError('')
    try {
      const status = await api.billingCheckinStatus()
      setCheckin(status)
      if (status.enabled) {
        const recs = await api.billingCheckins(1, 20)
        setCheckinRecords(recs.enabled ? (recs.items || []) : [])
      } else {
        setCheckinRecords([])
      }
    } catch (caught) {
      setCheckinError((caught as Error).message || '签到状态加载失败')
      setCheckin(null)
      setCheckinRecords([])
    } finally {
      setCheckinLoading(false)
    }
  }, [])

  useEffect(() => {
    if (billingOff || !account?.enabled) return
    if (tab === 'bills') {
      void loadUsage()
      void loadTxs()
    } else if (tab === 'recharges') {
      void loadOrders()
      void loadRefunds()
    } else if (tab === 'recharge') {
      void loadPackages()
    } else if (tab === 'member') {
      void loadMemberAndCheckin()
    }
  }, [tab, billingOff, account?.enabled, loadUsage, loadTxs, loadOrders, loadRefunds, loadPackages, loadMemberAndCheckin])

  async function openRunBill(contextId: string) {
    setRunBillLoading(true)
    setRunBill(null)
    try {
      const res = await api.billingRunBill(contextId)
      setRunBill(res)
    } catch (caught) {
      message.error((caught as Error).message || '任务账单加载失败')
    } finally {
      setRunBillLoading(false)
    }
  }

  async function startPurchase(pkg: BillingPackage) {
    setPayDialog({ stage: 'loading', pkgName: pkg.name })
    let order: BillingOrder | undefined
    try {
      const created = await api.billingCreateOrder(pkg.package_id, { clientType: 'web', channel })
      order = created.order
      if (!order) throw new ApiError(created.detail || '创建订单失败', 400)
    } catch (caught) {
      const detail = caught instanceof ApiError
        ? (caught.code === 'purchase_limit_reached' ? '已达该套餐限购数量' : caught.message)
        : ((caught as Error).message || '创建订单失败')
      setPayDialog({ stage: 'error', pkgName: pkg.name, message: detail })
      return
    }
    try {
      const pay = await api.billingPayOrder(order.order_id, channel)
      setPayDialog({ stage: 'pending', pkgName: pkg.name, order, pay })
    } catch (caught) {
      const msg = caught instanceof ApiError && caught.code === 'channel_unavailable'
        ? '支付渠道暂未开通（真实支付资质未就绪）；可切换为「测试替身（仅测试环境）」验证流程'
        : (caught as Error).message || '发起支付失败'
      setPayDialog({ stage: 'error', pkgName: pkg.name, order, message: msg })
    }
  }

  async function refreshPayStatus(orderId: string) {
    setPayDialog((prev) => (prev ? { ...prev, stage: prev.stage === 'fulfilled' ? 'fulfilled' : 'paid_wait' } : prev))
    try {
      const detail = await api.billingOrder(orderId)
      const status = detail.order?.status || ''
      if (status === 'fulfilled') {
        setPayDialog((prev) => (prev ? { ...prev, stage: 'fulfilled', order: detail.order } : prev))
        message.success('积分已到账')
        void loadAccount()
      } else if (status === 'paid') {
        setPayDialog((prev) => (prev ? { ...prev, stage: 'paid_wait', order: detail.order } : prev))
      } else {
        setPayDialog((prev) => (prev ? { ...prev, stage: 'pending', order: detail.order } : prev))
      }
    } catch (caught) {
      message.error((caught as Error).message || '支付状态刷新失败')
    }
  }

  async function simulateMockPay() {
    const payload = payDialog?.pay?.pay_params?.mock_callback_payload as Record<string, unknown> | undefined
    if (!payload || !payDialog?.order) return
    try {
      const res = await api.billingMockCallback(payload)
      if (res.duplicate) {
        message.info('回调已处理（幂等）')
      } else {
        message.success('测试替身支付回调成功')
      }
      await refreshPayStatus(payDialog.order.order_id)
    } catch (caught) {
      message.error((caught as Error).message || '测试替身回调失败')
    }
  }

  async function cancelOrder(orderId: string) {
    try {
      await api.billingCancelOrder(orderId)
      message.success('订单已关闭')
      await loadOrders()
      const dlg = payDialog
      if (dlg?.order?.order_id === orderId) setPayDialog(null)
    } catch (caught) {
      message.error((caught as Error).message || '关闭订单失败')
    }
  }

  function openRefund(order: BillingOrder) {
    setRefundOrder(order)
    setRefundReason('')
    setRefundError('')
    setRefundTip('')
  }

  async function cancelRefund(refundId: string) {
    try {
      const res = await api.billingCancelRefund(refundId, '用户取消退款申请')
      if (res.status === 'cancelled') {
        message.success('退款申请已取消，积分冻结已解除')
      } else {
        message.info(res.detail || res.status)
      }
      await loadRefunds()
      await loadOrders()
    } catch (caught) {
      message.error((caught as Error).message || '取消退款申请失败')
    }
  }

  async function submitRefund() {
    if (!refundOrder) return
    const reason = refundReason.trim()
    if (!reason) {
      setRefundError('请填写退款原因')
      return
    }
    setRefundSubmitting(true)
    setRefundError('')
    setRefundTip('')
    try {
      const res = await api.billingCreateRefund(refundOrder.order_id, reason)
      if (res.status === 'created') {
        setRefundTip(
          `退款申请已提交，后端按未消费基础积分计算可退 ${formatCents(res.max_refundable_cents ?? refundOrder.amount_cents)}，`
          + '套餐剩余基础积分已冻结，待运营审核；'
          + (res.estimate_note || '通过后一般 5 个工作日内原路退回'),
        )
        await loadRefunds()
        await loadOrders()
      } else if (res.status === 'duplicate') {
        setRefundTip('该退款申请已提交（幂等重复），请勿重复提交')
      } else {
        setRefundTip(res.detail || res.status)
      }
    } catch (caught) {
      if (caught instanceof ApiError) {
        const raw = (caught as any).raw as { max_refundable_cents?: number } | undefined
        const extra = raw?.max_refundable_cents !== undefined
          ? `（预估可退 ${formatCents(raw.max_refundable_cents)}）`
          : ''
        setRefundError(`${caught.message}${extra}`)
      } else {
        setRefundError((caught as Error).message || '退款申请失败')
      }
    } finally {
      setRefundSubmitting(false)
    }
  }

  async function submitCheckin() {
    setCheckinSubmitting(true)
    try {
      const res = await api.billingCheckin()
      if (res.status === 'checked_in') {
        message.success(`签到成功，获得 ${formatCredits(res.reward_micro)} 积分`)
      } else if (res.status === 'already_checked_in') {
        message.info('今日已签到')
      } else {
        message.info(res.detail || '暂未开通')
      }
      await loadMemberAndCheckin()
      await loadAccount()
    } catch (caught) {
      const msg = caught instanceof ApiError && caught.code === 'checkin_unavailable'
        ? '签到奖励尚未配置，暂未开通'
        : (caught as Error).message || '签到失败'
      message.error(msg)
    } finally {
      setCheckinSubmitting(false)
    }
  }

  const usageColumns: ColumnsType<BillingUsageEvent> = [
    {
      title: '时间',
      dataIndex: 'created_at',
      key: 'time',
      width: 160,
      render: (v: string) => fmtTime(v),
    },
    {
      title: '类型 / 模型',
      key: 'type',
      render: (_, r) => (
        <div>
          <div>{mapLabel(USAGE_EVENT_MAP, r.event_type, r.event_type)}</div>
          <div className="cq-muted">{r.model || '—'}</div>
        </div>
      ),
    },
    {
      title: 'Token',
      key: 'tokens',
      width: 150,
      render: (_, r) => (
        <span className="cq-muted">
          入 {r.input_tokens} / 出 {r.output_tokens} / 合计 {r.total_tokens}
        </span>
      ),
    },
    {
      title: '计费积分',
      key: 'amount',
      width: 130,
      render: (_, r) => (
        <div>
          <div>{formatCredits(r.amount_micro)}</div>
          <Tag color={r.chargeable ? 'green' : 'default'}>{r.chargeable ? '可计费' : '不收费'}</Tag>
        </div>
      ),
    },
    {
      title: '任务账单',
      key: 'run',
      width: 100,
      render: (_, r) => (
        <Button size="small" disabled={!r.context_id} onClick={() => void openRunBill(r.context_id)}>
          详情
        </Button>
      ),
    },
  ]

  const txColumns: ColumnsType<BillingTransaction> = [
    { title: '时间', dataIndex: 'created_at', key: 'time', width: 160, render: (v: string) => fmtTime(v) },
    {
      title: '类型',
      key: 'type',
      width: 110,
      render: (_, r) => mapLabel(TX_TYPE_MAP, r.type, r.type),
    },
    {
      title: '积分变动',
      key: 'amount',
      width: 110,
      render: (_, r) => formatCredits(r.amount_micro),
    },
    {
      title: '变动后可用',
      key: 'after',
      width: 110,
      render: (_, r) => formatCredits(r.balance_after_micro),
    },
    {
      title: '说明',
      key: 'reason',
      render: (_, r) => r.reason || '—',
    },
  ]

  const orderColumns: ColumnsType<BillingOrder> = [
    {
      title: '订单',
      key: 'order',
      width: 220,
      render: (_, r) => (
        <div>
          <div>{r.package_snapshot?.name || r.package_id}</div>
          <div className="cq-muted">{r.out_trade_no}</div>
        </div>
      ),
    },
    {
      title: '金额',
      key: 'amount',
      width: 90,
      render: (_, r) => formatCents(r.amount_cents, r.currency),
    },
    {
      title: '支付 / 到账状态',
      key: 'status',
      width: 190,
      render: (_, r) => (
        <div>
          <Tag color={orderStatusColor(r.status)}>{mapLabel(ORDER_STATUS_MAP, r.status, r.status)}</Tag>
          {r.status === 'paid' && <div className="cq-muted">支付成功，积分到账中</div>}
        </div>
      ),
    },
    {
      title: '时间',
      dataIndex: 'created_at',
      key: 'created',
      width: 160,
      render: (v: string) => fmtTime(v),
    },
    {
      title: '操作',
      key: 'actions',
      width: 200,
      render: (_, r) => (
        <div className="cq-row" style={{ gap: 8, flexWrap: 'wrap' }}>
          {(r.status === 'created' || r.status === 'pending_payment') && (
            <>
              <Button size="small" onClick={() => void resumePay(r)}>继续支付</Button>
              <Button size="small" danger onClick={() => void cancelOrder(r.order_id)}>关闭订单</Button>
            </>
          )}
          {(r.status === 'paid' || r.status === 'fulfilled' || r.status === 'partially_refunded') && (
            <Button size="small" onClick={() => openRefund(r)}>申请退款</Button>
          )}
          {(r.status === 'paid' || r.status === 'closed') && (
            <Button size="small" onClick={() => void refreshPayStatus(r.order_id)}>刷新状态</Button>
          )}
        </div>
      ),
    },
  ]

  const refundColumns: ColumnsType<BillingRefund> = [
    {
      title: '退款单',
      key: 'no',
      width: 220,
      render: (_, r) => (
        <div>
          <div>{r.refund_no}</div>
          <div className="cq-muted">订单 {r.order_id}</div>
        </div>
      ),
    },
    { title: '金额', key: 'amount', width: 90, render: (_, r) => formatCents(r.amount_cents) },
    {
      title: '申请状态',
      key: 'status',
      width: 110,
      render: (_, r) => mapLabel(REFUND_STATUS_MAP, r.status, r.status),
    },
    {
      title: '人民币退款',
      key: 'pay_axis',
      width: 110,
      render: (_, r) => mapLabel(AXIS_STATUS_MAP, r.payment_refund_status, r.payment_refund_status),
    },
    {
      title: '积分回收',
      key: 'credit_axis',
      width: 130,
      render: (_, r) => (
        <div>
          <div>{mapLabel(AXIS_STATUS_MAP, r.credit_reclaim_status, r.credit_reclaim_status)}</div>
          <div className="cq-muted">
            回收 {formatCredits(r.credit_reclaim_actual_micro)} / 预期 {formatCredits(r.credit_reclaim_expected_micro)}
          </div>
        </div>
      ),
    },
    {
      title: '原因 / 进度说明',
      key: 'reason',
      render: (_, r) => (
        <div>
          <div>{r.reason || '—'}</div>
          {r.review_reason && <div className="cq-muted">审核原因：{r.review_reason}</div>}
          {r.close_reason && <div className="cq-muted">关闭原因：{r.close_reason}</div>}
          {r.channel_error_message && r.status !== 'completed' && (
            <div className="cq-muted">支付退款：{r.channel_error_message}</div>
          )}
          {r.credit_reclaim_error && r.credit_reclaim_status !== 'succeeded' && (
            <div className="cq-muted">积分回收：{r.credit_reclaim_error}</div>
          )}
          {r.expires_at && ['pending_review', 'approved'].includes(r.status) && (
            <div className="cq-muted">有效期至：{fmtTime(r.expires_at)}</div>
          )}
        </div>
      ),
    },
    { title: '时间', dataIndex: 'created_at', key: 'time', width: 160, render: (v: string) => fmtTime(v) },
    {
      title: '操作',
      key: 'actions',
      width: 100,
      render: (_, r) => (
        r.can_cancel
        ? <Button size="small" danger onClick={() => void cancelRefund(r.refund_id)}>取消申请</Button>
        : '—'
      ),
    },
  ]

  async function resumePay(order: BillingOrder) {
    setPayDialog({ stage: 'loading', pkgName: order.package_snapshot?.name || order.package_id, order })
    try {
      const pay = await api.billingPayOrder(order.order_id, channel)
      setPayDialog({ stage: 'pending', pkgName: order.package_snapshot?.name || order.package_id, order, pay })
    } catch (caught) {
      const msg = caught instanceof ApiError && caught.code === 'channel_unavailable'
        ? '支付渠道暂未开通（真实支付资质未就绪）；可切换为「测试替身（仅测试环境）」验证流程'
        : (caught as Error).message || '发起支付失败'
      setPayDialog({ stage: 'error', pkgName: order.package_snapshot?.name || order.package_id, order, message: msg })
    }
  }

  const packageGrid = (list: BillingPackage[], emptyText: string) => {
    if (packagesLoading) {
      return <div className="cq-empty-box"><Spin description="正在加载套餐…" /></div>
    }
    if (packagesError) {
      return (
        <div className="cq-empty-box">
          <div className="cq-empty-title">套餐加载失败</div>
          <div className="cq-empty-desc">{packagesError}</div>
          <Button size="small" onClick={() => void loadPackages()}>重试</Button>
        </div>
      )
    }
    if (list.length === 0) {
      return (
        <div className="cq-empty-box">
          <PlusCircleOutlined className="cq-empty-icon" />
          <div className="cq-empty-title">{emptyText}</div>
          <div className="cq-empty-desc">套餐与价格由运营端统一配置，当前暂无可购买套餐或充值暂未开通。</div>
        </div>
      )
    }
    return (
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(240px, 1fr))', gap: 'var(--cq-space-sm)' }}>
        {list.map((pkg) => (
          <div key={pkg.package_id} className="cq-card">
            <div className="cq-card-title">{pkg.name}</div>
            <div className="cq-stat-value" style={{ fontSize: 20, margin: '8px 0' }}>
              {formatCents(pkg.price_cents, pkg.currency)}
            </div>
            <div className="cq-card-desc">
              {pkg.credits_micro > 0 ? `到账 ${formatCredits(pkg.credits_micro)} 积分` : '含会员权益'}
              {pkg.member_days > 0 ? ` · 会员 ${pkg.member_days} 天` : ''}
              {pkg.validity_days > 0 ? ` · 积分有效期 ${pkg.validity_days} 天` : ' · 积分长期有效'}
            </div>
            {pkg.description && <div className="cq-card-desc" style={{ marginTop: 6 }}>{pkg.description}</div>}
            {pkg.purchase_limit > 0 && (
              <div className="cq-card-desc" style={{ marginTop: 6 }}>
                限购：{pkg.purchase_limit_window_days} 天内最多 {pkg.purchase_limit} 次
              </div>
            )}
            <Button
              type="primary"
              style={{ marginTop: 12 }}
              onClick={() => void startPurchase(pkg)}
            >
              购买
            </Button>
          </div>
        ))}
      </div>
    )
  }

  const memberPackages = (member?.packages || []).filter((p) => p.type === 'member')

  const channelSelect = (
    <div className="cq-row" style={{ gap: 8, alignItems: 'center' }}>
      <span className="cq-muted">支付方式</span>
      <Select
        size="small"
        style={{ width: 220 }}
        value={channel}
        options={CHANNEL_OPTIONS}
        onChange={(v) => setChannel(v)}
      />
    </div>
  )

  return (
    <div className="cq-page">
      <div className="cq-page-inner">
        <div className="cq-page-head">
          <div>
            <h1 className="cq-page-title">消费记录</h1>
            <p className="cq-page-desc">
              查看积分余额、消费明细与充值记录，在线充值并跟踪支付与积分到账状态；会员套餐与每日签到。
            </p>
          </div>
          <Button onClick={() => void loadAccount()}>刷新余额</Button>
        </div>

        {accountLoading ? (
          <div className="cq-empty-box"><Spin description="正在加载积分账户…" /></div>
        ) : accountError ? (
          <div className="cq-empty-box">
            <div className="cq-empty-title">积分账户加载失败</div>
            <div className="cq-empty-desc">{accountError}</div>
            <Button size="small" onClick={() => void loadAccount()}>重试</Button>
          </div>
        ) : billingOff ? (
          <>
            <div className="cq-stat-grid">
              <div className="cq-stat-card">
                <div className="cq-stat-label">当前积分</div>
                <div className="cq-stat-value is-muted">暂未开通</div>
                <div className="cq-stat-hint">积分计费当前处于关闭状态（off）</div>
              </div>
              <div className="cq-stat-card">
                <div className="cq-stat-label">累计充值</div>
                <div className="cq-stat-value is-muted">暂未开通</div>
                <div className="cq-stat-hint">充值套餐与支付渠道由运营端统一配置</div>
              </div>
              <div className="cq-stat-card">
                <div className="cq-stat-label">会员状态</div>
                <div className="cq-stat-value is-muted">暂未开通</div>
                <div className="cq-stat-hint">会员套餐与每日签到由运营端配置</div>
              </div>
            </div>
            <div className="cq-soon-banner">
              积分计费当前未开启，本页不展示模拟余额、模拟套餐或伪造充值结果；开启后自动展示真实数据。
            </div>
          </>
        ) : (
          <>
            <div className="cq-stat-grid">
              <div className="cq-stat-card">
                <div className="cq-stat-label">当前积分（可用 + 冻结）</div>
                <div className="cq-stat-value">{formatCredits(account?.balance_micro)}</div>
                <div className="cq-stat-hint">
                  可用 {formatCredits(account?.available_micro)} · 冻结 {formatCredits(account?.frozen_micro)}
                </div>
              </div>
              <div className="cq-stat-card">
                <div className="cq-stat-label">累计充值</div>
                <div className="cq-stat-value">{formatCredits(account?.lifetime_topup_micro)}</div>
                <div className="cq-stat-hint">累计消费 {formatCredits(account?.lifetime_consumed_micro)}</div>
              </div>
              <div className="cq-stat-card">
                <div className="cq-stat-label">累计退款 / 补偿</div>
                <div className="cq-stat-value">{formatCredits(account?.lifetime_refund_micro)}</div>
                <div className="cq-stat-hint">补偿 {formatCredits(account?.lifetime_compensation_micro)}</div>
              </div>
            </div>
            {(account?.account_status !== 'active' || account?.wallet_status !== 'active') && (
              <div className="cq-soon-banner">
                当前账户/钱包状态非正常（账户 {account?.account_status || '—'} / 钱包 {account?.wallet_status || '—'}），
                禁止新的充值、消费或积分发放；如处于注销冷静期可撤销注销恢复账户。
              </div>
            )}

            {lots.length > 0 && (
              <div className="cq-card">
                <div className="cq-card-title">积分批次与有效期</div>
                <Table
                  rowKey="lot_id"
                  size="small"
                  pagination={false}
                  dataSource={lots}
                  columns={[
                    {
                      title: '来源',
                      key: 'source',
                      render: (_, r) => mapLabel(LOT_SOURCE_MAP, r.source, r.source),
                    },
                    { title: '发放', key: 'g', render: (_, r) => formatCredits(r.granted_micro) },
                    { title: '剩余', key: 'rem', render: (_, r) => formatCredits(r.remaining_micro) },
                    { title: '冻结', key: 'fr', render: (_, r) => formatCredits(r.frozen_micro) },
                    {
                      title: '有效期至',
                      key: 'exp',
                      render: (_, r) => (r.expires_at ? fmtTime(r.expires_at) : '长期有效'),
                    },
                    { title: '状态', key: 'status', render: (_, r) => r.status },
                  ]}
                />
              </div>
            )}

            <div className="cq-card">
              <Tabs
                activeKey={tab}
                onChange={setTab}
                destroyOnHidden
                items={[
                  {
                    key: 'bills',
                    label: '账单记录',
                    children: (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--cq-space-md)' }}>
                        <div>
                          <div className="cq-section-title">消费明细</div>
                          <Table
                            rowKey="usage_event_id"
                            size="small"
                            loading={usageLoading}
                            columns={usageColumns}
                            dataSource={usage}
                            pagination={{
                              current: usagePage,
                              pageSize: 10,
                              total: usageTotal,
                              onChange: (p) => setUsagePage(p),
                            }}
                            locale={{ emptyText: '暂无消费记录' }}
                          />
                        </div>
                        <div>
                          <div className="cq-section-title">积分流水（append-only 只读）</div>
                          <Table
                            rowKey="tx_id"
                            size="small"
                            loading={txLoading}
                            columns={txColumns}
                            dataSource={txs}
                            pagination={{
                              current: txPage,
                              pageSize: 10,
                              total: txTotal,
                              onChange: (p) => setTxPage(p),
                            }}
                            locale={{ emptyText: '暂无积分流水' }}
                          />
                        </div>
                      </div>
                    ),
                  },
                  {
                    key: 'recharges',
                    label: '充值记录',
                    children: (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--cq-space-md)' }}>
                        <div>
                          <div className="cq-section-title">充值订单</div>
                          <Table
                            rowKey="order_id"
                            size="small"
                            loading={ordersLoading}
                            columns={orderColumns}
                            dataSource={orders}
                            pagination={{
                              current: ordersPage,
                              pageSize: 10,
                              total: ordersTotal,
                              onChange: (p) => setOrdersPage(p),
                            }}
                            locale={{ emptyText: '暂无充值订单' }}
                          />
                        </div>
                        <div>
                          <div className="cq-section-title">退款记录（人民币退款与积分回收双轴独立展示）</div>
                          <Table
                            rowKey="refund_id"
                            size="small"
                            loading={refundsLoading}
                            columns={refundColumns}
                            dataSource={refunds}
                            pagination={{
                              current: refundsPage,
                              pageSize: 10,
                              total: refundsTotal,
                              onChange: (p) => setRefundsPage(p),
                            }}
                            locale={{ emptyText: '暂无退款记录' }}
                          />
                        </div>
                      </div>
                    ),
                  },
                  {
                    key: 'recharge',
                    label: '充值入口',
                    children: (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--cq-space-sm)' }}>
                        {channelSelect}
                        {packagesEnabled ? packageGrid(packages, '暂无可购买套餐') : (
                          <div className="cq-empty-box">
                            <PlusCircleOutlined className="cq-empty-icon" />
                            <div className="cq-empty-title">充值入口暂未开通</div>
                            <div className="cq-empty-desc">充值套餐、支付方式与兑换比例由运营端配置，当前暂未开放。</div>
                          </div>
                        )}
                        <div className="cq-muted">
                          支付成功 ≠ 积分到账：下单支付成功后仍需等待履约到账，页面按订单真实状态分别展示。
                        </div>
                      </div>
                    ),
                  },
                  {
                    key: 'member',
                    label: '会员与签到',
                    children: (
                      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--cq-space-md)' }}>
                        {memberLoading || checkinLoading ? (
                          <div className="cq-empty-box"><Spin description="正在加载会员与签到信息…" /></div>
                        ) : (
                          <>
                            <div className="cq-card">
                              <div className="cq-card-title">
                                <CrownOutlined style={{ marginRight: 6 }} />
                                会员状态
                              </div>
                              {member && member.enabled === false ? (
                                <div className="cq-card-desc">会员功能暂未开通。</div>
                              ) : memberError ? (
                                <div className="cq-card-desc">
                                  {memberError}{' '}
                                  <Button size="small" onClick={() => void loadMemberAndCheckin()}>重试</Button>
                                </div>
                              ) : member?.is_member ? (
                                <div className="cq-card-desc">
                                  <Tag color="gold">会员生效中</Tag>
                                  到期时间：{fmtTime(member.expires_at)}（手动续费，不自动续费）
                                </div>
                              ) : (
                                <div className="cq-card-desc">当前为普通用户（购买会员套餐后生效；手动续费，不自动续费）。</div>
                              )}
                              {memberPackages.length > 0 && (
                                <div style={{ marginTop: 'var(--cq-space-sm)' }}>
                                  <div className="cq-section-title">会员套餐</div>
                                  {memberPackages.length > 0 && channelSelect}
                                  <div style={{ marginTop: 8 }}>
                                    {packageGrid(memberPackages, '暂无可购买会员套餐')}
                                  </div>
                                </div>
                              )}
                            </div>
                            <div className="cq-card">
                              <div className="cq-card-title">每日签到</div>
                              {checkinError ? (
                                <div className="cq-card-desc">
                                  {checkinError}{' '}
                                  <Button size="small" onClick={() => void loadMemberAndCheckin()}>重试</Button>
                                </div>
                              ) : checkin?.enabled === false ? (
                                <div className="cq-card-desc">签到暂未开通（签到奖励尚未由运营配置）。</div>
                              ) : (
                                <>
                                  <div className="cq-card-desc">
                                    今日（{checkin?.checkin_date || '—'}）：
                                    {checkin?.checked_in ? '已签到' : '未签到'}
                                    {' · '}本次签到奖励 {formatCredits(checkin?.reward_micro)} 积分
                                    {checkin?.is_member ? '（会员奖励）' : '（普通用户奖励）'}
                                  </div>
                                  <Button
                                    type="primary"
                                    style={{ marginTop: 10 }}
                                    loading={checkinSubmitting}
                                    disabled={Boolean(checkin?.checked_in)}
                                    onClick={() => void submitCheckin()}
                                  >
                                    {checkin?.checked_in ? '今日已签到' : '立即签到'}
                                  </Button>
                                  {checkinRecords.length > 0 && (
                                    <Table
                                      style={{ marginTop: 12 }}
                                      rowKey="checkin_id"
                                      size="small"
                                      pagination={false}
                                      dataSource={checkinRecords}
                                      columns={[
                                        { title: '签到日期', dataIndex: 'checkin_date', key: 'date' },
                                        {
                                          title: '奖励积分',
                                          key: 'reward',
                                          render: (_, r) => formatCredits(r.reward_micro),
                                        },
                                        {
                                          title: '会员',
                                          key: 'member',
                                          render: (_, r) => (r.is_member ? '会员' : '普通'),
                                        },
                                      ]}
                                    />
                                  )}
                                </>
                              )}
                            </div>
                          </>
                        )}
                      </div>
                    ),
                  },
                ]}
              />
            </div>
          </>
        )}
      </div>

      {/* 支付弹窗 */}
      <Modal
        open={Boolean(payDialog)}
        title={payDialog ? `支付：${payDialog.pkgName}` : '支付'}
        footer={null}
        onCancel={() => {
          setPayDialog(null)
          void loadOrders()
          void loadAccount()
        }}
        destroyOnHidden
      >
        {payDialog && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
            {payDialog.order && (
              <div className="cq-muted">
                订单号 {payDialog.order.out_trade_no} · 金额 {formatCents(payDialog.order.amount_cents, payDialog.order.currency)}
              </div>
            )}
            {payDialog.stage === 'loading' && <Spin description="正在创建订单并发起支付…" />}
            {payDialog.stage === 'error' && (
              <>
                <div className="cq-soon-banner">{payDialog.message || '支付失败'}</div>
                {payDialog.order && (
                  <div className="cq-row" style={{ gap: 8 }}>
                    <Button size="small" onClick={() => void resumePay(payDialog.order!)}>重新发起支付</Button>
                    <Button size="small" danger onClick={() => void cancelOrder(payDialog.order!.order_id)}>关闭订单</Button>
                  </div>
                )}
              </>
            )}
            {payDialog.stage === 'pending' && payDialog.order && payDialog.pay && (
              <>
                <div className="cq-soon-banner">
                  支付渠道：{payDialog.pay.channel}。
                  {payDialog.pay.channel === 'mock'
                    ? '当前为测试替身支付：点击下方按钮发送测试回调，验证「支付成功 → 回调幂等 → 积分到账」完整链路。'
                    : '请在对应客户端完成支付后点击「刷新支付状态」。真实支付渠道资质未就绪时不可用。'}
                </div>
                <div className="cq-row" style={{ gap: 8, flexWrap: 'wrap' }}>
                  {payDialog.pay.channel === 'mock' && payDialog.pay.pay_params?.mock_callback_payload && (
                    <Button type="primary" onClick={() => void simulateMockPay()}>
                      模拟支付成功（测试替身回调）
                    </Button>
                  )}
                  <Button onClick={() => void refreshPayStatus(payDialog.order!.order_id)}>刷新支付状态</Button>
                  <Button danger onClick={() => void cancelOrder(payDialog.order!.order_id)}>关闭订单</Button>
                </div>
              </>
            )}
            {payDialog.stage === 'paid_wait' && payDialog.order && (
              <>
                <div className="cq-soon-banner">支付成功，积分到账中，请稍候刷新；积分到账以订单履约状态为准。</div>
                <div className="cq-row" style={{ gap: 8 }}>
                  <Button onClick={() => void refreshPayStatus(payDialog.order!.order_id)}>刷新支付状态</Button>
                </div>
              </>
            )}
            {payDialog.stage === 'fulfilled' && (
              <>
                <div className="cq-soon-banner">已到账：积分已发放到你的账户。</div>
                <Button onClick={() => setPayDialog(null)}>完成</Button>
              </>
            )}
          </div>
        )}
      </Modal>

      {/* 退款申请弹窗 */}
      <Modal
        open={Boolean(refundOrder)}
        title={refundOrder ? `申请退款：${refundOrder.out_trade_no}` : '申请退款'}
        okText="提交申请"
        cancelText="取消"
        confirmLoading={refundSubmitting}
        onCancel={() => setRefundOrder(null)}
        onOk={() => void submitRefund()}
        destroyOnHidden
      >
        {refundOrder && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <div className="cq-card-desc">
              订单金额 {formatCents(refundOrder.amount_cents, refundOrder.currency)}。退款规则：只退还未消费基础积分对应金额，
              赠送积分不退款；每个套餐订单一次性退还当前可退款金额（金额由后端计算，不支持指定部分退款）；剩余基础积分为 0 时不可申请；
              超过 12 个月的订单不支持退款；申请提交后立即冻结该套餐剩余基础积分，7 天内未完成审核与渠道受理将自动关闭并解冻；
              支付退款成功后才会回收被冻结的积分；审核拒绝后积分冻结解除，可重新申请。
            </div>
            <div>
              <div className="cq-muted">退款原因（必填）</div>
              <Input.TextArea
                rows={3}
                maxLength={500}
                value={refundReason}
                onChange={(e) => setRefundReason(e.target.value)}
                placeholder="请说明退款原因"
              />
            </div>
            {refundError && <div className="cq-soon-banner">{refundError}</div>}
            {refundTip && <div className="cq-soon-banner">{refundTip}</div>}
          </div>
        )}
      </Modal>

      {/* 任务账单弹窗 */}
      <Modal
        open={runBillLoading || Boolean(runBill)}
        title="任务账单"
        footer={<Button onClick={() => { setRunBill(null); setRunBillLoading(false) }}>关闭</Button>}
        onCancel={() => { setRunBill(null); setRunBillLoading(false) }}
        destroyOnHidden
      >
        {runBillLoading ? (
          <Spin description="正在加载任务账单…" />
        ) : runBill && (
          <div className="cq-kv-list">
            {[
              ['计费上下文', runBill.context_id || '—'],
              ['计费模式', runBill.billing_mode || '—'],
              ['状态', mapLabel(RUN_STATUS_MAP, runBill.status, runBill.status)],
              ['预扣积分', formatCredits(runBill.reserved_micro)],
              ['已用积分（应计）', formatCredits(runBill.accrued_micro)],
              ['已结算积分', formatCredits(runBill.settled_micro)],
              ['已消耗', formatCredits(runBill.consumed_micro)],
              ['应计未收（仅记录，不欠费）', formatCredits(runBill.unpaid_micro)],
              ['Shortfall', formatCredits(runBill.shortfall_micro)],
              ['可计费事件数', String(runBill.chargeable_events ?? 0)],
              ['创建时间', fmtTime(runBill.created_at)],
              ['结算时间', runBill.settled_at ? fmtTime(runBill.settled_at) : '—'],
            ].map(([label, value]) => (
              <div className="cq-kv-row" key={label}>
                <span className="cq-kv-label">{label}</span>
                <span className="cq-kv-value">{value}</span>
              </div>
            ))}
            <div className="cq-muted">
              结算状态如实展示：等待审批 / 额度不足 / 结算中 等状态不显示为成功；Shortfall 仅记录不欠费、不自动扣款。
            </div>
          </div>
        )}
      </Modal>
    </div>
  )
}
