import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App, Button, Descriptions, Input, Modal, Select, Space, Table, Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ArrowLeftOutlined, ReloadOutlined } from '@ant-design/icons'
import {
  billingOpsApi,
  type OrderPayment,
  type Refund,
  type RefundDetailResponse,
  type RefundEvent,
  type RefundPreview,
  type RefundReviewResult,
} from '../../api/billingOps'
import { ApiError, errorMessage } from '../../api/client'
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
import { formatCentsToYuan, formatCredits, formatCreditsUnit, formatDateTime } from '../../utils/format'
import { opsLink, rememberListQuery, listBackLink } from '../../utils/links'
import {
  BILLING_AXIS_STATUS_MAP,
  BILLING_FREEZE_STATUS_MAP,
  BILLING_ORIGIN_MAP,
  BILLING_PAYMENT_STATUS_MAP,
  BILLING_REFUND_STATUS_MAP,
  BILLING_REVIEW_STATUS_MAP,
  statusLabel,
} from '../../utils/statusMaps'
import { channelLabel } from './billingMeta'

const REFUND_STATUS_COLOR: Record<string, string> = {
  pending_review: 'processing',
  approved: 'blue',
  processing: 'processing',
  pending_confirm: 'warning',
  reclaim_failed: 'warning',
  rejected: 'default',
  cancelled: 'default',
  expired: 'default',
  completed: 'success',
  failed: 'error',
}

const AXIS_COLOR: Record<string, string> = {
  pending: 'default',
  processing: 'processing',
  unknown: 'warning',
  succeeded: 'success',
  skipped: 'warning',
  failed: 'error',
}

const REFUND_STATUS_OPTIONS = Object.entries(BILLING_REFUND_STATUS_MAP).map(([value, label]) => ({
  value, label,
}))

const EVENT_LABEL: Record<string, string> = {
  REFUND_SUBMITTED: '用户提交退款申请',
  REFUND_INITIATED_BY_OPS: '运营发起退款',
  CREDIT_FROZEN: '冻结套餐剩余基础积分',
  REFUND_APPROVED: '审核通过',
  REFUND_REJECTED: '审核拒绝',
  REFUND_CANCELLED: '取消申请',
  REFUND_EXPIRED: '超期自动关闭',
  REFUND_EXECUTION_STARTED: '开始执行退款',
  PAYMENT_REFUND_SUCCEEDED: '支付渠道退款成功',
  PAYMENT_REFUND_FAILED: '支付渠道退款失败',
  PAYMENT_REFUND_PROCESSING: '支付渠道退款处理中',
  PAYMENT_RESULT_UNKNOWN: '支付渠道结果待确认',
  CREDIT_RECLAIM_SUCCEEDED: '积分回收成功',
  CREDIT_RECLAIM_SKIPPED: '无剩余积分可回收',
  CREDIT_RECLAIM_FAILED: '积分回收失败',
  CREDIT_FREEZE_RELEASED: '解除积分冻结',
  RECOVERY_EXHAUSTED: '自动恢复次数耗尽（进入死信）',
  MANUAL_RECOVERY_RETRY: '人工重试死信',
  EXECUTION_PREVIEW_CHANGED: '执行前数据变化，停止执行',
  PREVIEW_RECONFIRMED: '按最新数据二次确认',
  REFUND_COMPLETED: '退款完成',
}

const REFUND_LIST_SCOPE = 'billing-refunds'
const REFUND_STATUS_KEYS = [
  'pending_review', 'approved', 'processing', 'pending_confirm', 'reclaim_failed', 'failed', 'completed',
] as const

function permissionErrorCode(error: unknown): string | undefined {
  return error instanceof ApiError ? error.code : undefined
}

function errorPreview(error: unknown): RefundPreview | null {
  if (!(error instanceof ApiError)) return null
  const raw = error.raw as { preview?: RefundPreview } | undefined
  return raw?.preview ?? null
}

// ------------------------------------------------------------------ 发起退款弹窗
function DirectRefundModal({
  open, onClose, onDone,
}: {
  open: boolean
  onClose: () => void
  onDone: (result: RefundReviewResult) => void
}) {
  const { message } = App.useApp()
  const [orderId, setOrderId] = useState('')
  const [preview, setPreview] = useState<RefundPreview | null>(null)
  const [reason, setReason] = useState('')
  const [loading, setLoading] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!open) {
      setOrderId('')
      setPreview(null)
      setReason('')
      setError(null)
      setLoading(false)
      setSubmitting(false)
    }
  }, [open])

  async function loadPreview() {
    const value = orderId.trim()
    if (!value) {
      setError('请输入订单 ID')
      return
    }
    setLoading(true)
    setError(null)
    setPreview(null)
    try {
      const res = await billingOpsApi.previewRefund(value)
      setPreview(res)
      if (res.status !== 'ok') setError(res.detail || '当前订单不满足退款条件')
    } catch (err) {
      setError(errorMessage(err, '可退款预览加载失败'))
    } finally {
      setLoading(false)
    }
  }

  async function submit() {
    if (!preview || preview.status !== 'ok') return
    const text = reason.trim()
    if (!text) {
      setError('请填写退款原因（用于二次确认与审计）')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      const result = await billingOpsApi.initiateRefund(
        { order_id: preview.order_id, reason: text, preview_digest: preview.digest },
        text,
      )
      if (result.status === 'preview_changed' && result.preview) {
        setPreview(result.preview)
        setError('预览数据与执行时最新数据不一致，已停止执行，请核对最新数据后重新确认')
        return
      }
      message.success(result.status === 'completed' ? '退款已完成' : `退款已发起：${result.status}`)
      onDone(result)
      onClose()
    } catch (err) {
      if (permissionErrorCode(err) === 'preview_changed') {
        const latest = errorPreview(err)
        if (latest) setPreview(latest)
        setError('预览数据与执行时最新数据不一致，已停止执行，请核对最新数据后重新确认')
      } else {
        setError(errorMessage(err, '发起退款失败'))
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open={open}
      title="运营直接发起退款"
      width={720}
      onCancel={onClose}
      destroyOnHidden
      footer={(
        <Space>
          <Button onClick={onClose}>关闭</Button>
          <Button loading={loading} onClick={() => void loadPreview()}>预览可退款信息</Button>
          <Button
            type="primary"
            danger
            loading={submitting}
            disabled={!preview || preview.status !== 'ok'}
            onClick={() => void submit()}
          >
            确认发起退款
          </Button>
        </Space>
      )}
    >
      <div className="cq-ops-stack">
        <Alert
          type="info"
          showIcon
          title="执行前必须预览并二次确认"
          description="退款金额与待回收基础积分由后端按未消费基础积分重新计算；若预览后数据发生变化，后端会停止执行并返回最新数据，需重新确认。运营直接发起仍需执行权限、原因、reauth 与幂等保护。"
        />
        <FilterBar>
          <FilterField label="订单 ID" grow>
            <Input.Search
              allowClear
              enterButton="预览"
              placeholder="输入订单 ID"
              value={orderId}
              loading={loading}
              onChange={(event) => setOrderId(event.target.value)}
              onSearch={() => void loadPreview()}
            />
          </FilterField>
        </FilterBar>
        {error && <Alert type="warning" showIcon title={error} />}
        {preview && (
          <>
            <Alert
              type={preview.status === 'ok' ? 'success' : 'warning'}
              showIcon
              title={preview.status === 'ok' ? '可退款预览（以执行时后端重新计算为准）' : `当前不可发起退款：${preview.detail || preview.status}`}
              description={`数据摘要：${preview.digest}`}
            />
            <Descriptions
              bordered
              size="small"
              column={2}
              items={[
                { key: 'order', label: '订单 ID', children: <span className="cq-ops-code">{preview.order_id}</span> },
                { key: 'order_status', label: '订单状态', children: preview.order_status },
                { key: 'paid', label: '订单实际支付金额', children: formatCentsToYuan(preview.paid_cents) },
                { key: 'refundable', label: '后端计算可退款金额', children: formatCentsToYuan(preview.refundable_cents) },
                { key: 'base_granted', label: '原基础积分', children: formatCreditsUnit(preview.base_granted_micro) },
                { key: 'base_remaining', label: '剩余基础积分（待回收）', children: formatCreditsUnit(preview.base_remaining_micro) },
                { key: 'gift_remaining', label: '剩余赠送积分（不退款）', children: formatCreditsUnit(preview.gift_remaining_micro) },
                {
                  key: 'order_snapshot',
                  label: '订单快照',
                  children: preview.order ? `${preview.order.out_trade_no || '—'} · ${preview.order.channel || '—'}` : '—',
                },
              ]}
            />
            <div>
              <div className="cq-ops-filter-label">退款原因（必填，写入审计与用户通知）</div>
              <Input.TextArea
                rows={2}
                maxLength={500}
                showCount
                value={reason}
                onChange={(event) => setReason(event.target.value)}
                placeholder="请填写退款原因"
              />
            </div>
            <Alert
              type="warning"
              showIcon
              title="点击「确认发起退款」后将立即冻结该套餐剩余基础积分并执行支付渠道退款（若渠道未开通则按失败分类处理）。"
            />
          </>
        )}
      </div>
    </Modal>
  )
}

// ------------------------------------------------------------------ 列表
export default function BillingRefundsPage() {
  const url = useUrlQuery()
  const { hasPerm } = useAuth()
  const canExecute = hasPerm('billing.refund.execute') || hasPerm('billing.refund.manage')
  const status = url.get('status', '')
  const orderIdParam = url.get('order_id', '')
  const userIdParam = url.get('user_id', '')
  const page = Math.max(1, url.getNumber('page', 1))

  const [orderIdInput, setOrderIdInput] = useState(orderIdParam)
  const [userIdInput, setUserIdInput] = useState(userIdParam)
  const [items, setItems] = useState<Refund[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [summary, setSummary] = useState<Record<string, number> | null>(null)
  const [summaryLoading, setSummaryLoading] = useState(false)
  const [directOpen, setDirectOpen] = useState(false)
  const pageSize = 20

  useEffect(() => { setOrderIdInput(orderIdParam) }, [orderIdParam])
  useEffect(() => { setUserIdInput(userIdParam) }, [userIdParam])
  useEffect(() => { rememberListQuery(REFUND_LIST_SCOPE, url.query) }, [url.query])

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listRefunds({
        status: status || undefined,
        order_id: orderIdParam || undefined,
        user_id: userIdParam || undefined,
        page,
        page_size: pageSize,
      })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setError(errorMessage(err, '退款列表加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [status, orderIdParam, userIdParam, page])

  useEffect(() => { void load() }, [load])

  const loadSummary = useCallback(async () => {
    setSummaryLoading(true)
    try {
      const results = await Promise.all(REFUND_STATUS_KEYS.map(async (key) => {
        const res = await billingOpsApi.listRefunds({ status: key, page: 1, page_size: 1 })
        return [key, res.total ?? 0] as const
      }))
      setSummary(Object.fromEntries(results))
    } catch {
      setSummary(null)
    } finally {
      setSummaryLoading(false)
    }
  }, [])

  useEffect(() => { void loadSummary() }, [loadSummary])

  function resetFilters() {
    url.setParams({ status: undefined, order_id: undefined, user_id: undefined, page: undefined })
  }

  const columns: ColumnsType<Refund> = [
    {
      title: '退款单 / 原订单',
      key: 'refund',
      width: 290,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-code">{record.refund_no}</span>
          <span className="cq-ops-inline-muted">
            订单 <span className="cq-ops-code">{record.order_id}</span>
          </span>
          <span className="cq-ops-inline-muted">
            {statusLabel(BILLING_ORIGIN_MAP, record.origin || 'user')}
            {(record.origin || 'user') === 'ops' && record.initiator ? ` · ${record.initiator}` : ''}
          </span>
        </div>
      ),
    },
    {
      title: '用户（脱敏）',
      dataIndex: 'masked_user_id',
      key: 'user',
      width: 130,
      render: (value: string) => value || '—',
    },
    {
      title: '退款金额',
      key: 'amount',
      width: 110,
      render: (_, record) => <span className="cq-ops-num">{formatCentsToYuan(record.amount_cents)}</span>,
    },
    {
      title: '整体状态 / 审核',
      key: 'status',
      width: 160,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Tag color={REFUND_STATUS_COLOR[record.status] ?? 'default'}>
            {statusLabel(BILLING_REFUND_STATUS_MAP, record.status)}
          </Tag>
          <span className="cq-ops-inline-muted">
            审核：{statusLabel(BILLING_REVIEW_STATUS_MAP, record.review_status || 'pending')}
          </span>
        </div>
      ),
    },
    {
      title: '支付退款轴',
      key: 'payment_axis',
      width: 130,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Tag color={AXIS_COLOR[record.payment_refund_status] ?? 'default'}>
            {statusLabel(BILLING_AXIS_STATUS_MAP, record.payment_refund_status)}
          </Tag>
          {record.channel_error_code && (
            <span className="cq-ops-inline-muted">{record.channel_error_code}</span>
          )}
        </div>
      ),
    },
    {
      title: '积分回收轴',
      key: 'credit_axis',
      width: 180,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Tag color={AXIS_COLOR[record.credit_reclaim_status] ?? 'default'}>
            {statusLabel(BILLING_AXIS_STATUS_MAP, record.credit_reclaim_status)}
          </Tag>
          <span className="cq-ops-inline-muted">
            实际 {formatCredits(record.credit_reclaim_actual_micro)} / 预期 {formatCredits(record.credit_reclaim_expected_micro)} 积分
          </span>
        </div>
      ),
    },
    {
      title: '申请时间 / 有效期',
      key: 'time',
      width: 190,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{formatDateTime(record.created_at)}</span>
          <span className="cq-ops-inline-muted">
            {record.expires_at ? `有效期至 ${formatDateTime(record.expires_at)}` : '—'}
          </span>
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 150,
      fixed: 'right',
      render: (_, record) => (
        <Space size={6}>
          <Button
            size="small"
            onClick={() => navigate(`/billing/refunds/${encodeURIComponent(record.refund_id)}`)}
          >
            查看详情
          </Button>
          {canExecute && record.status === 'approved' && (
            <Button
              size="small"
              type="primary"
              onClick={() => navigate(`/billing/refunds/${encodeURIComponent(record.refund_id)}`)}
            >
              去执行
            </Button>
          )}
        </Space>
      ),
    },
  ]

  const summaryItems = [
    { key: 'pending_review', label: '待审核', tone: 'warning' as const },
    { key: 'approved', label: '待执行', tone: 'warning' as const },
    { key: 'processing', label: '处理中', tone: 'primary' as const },
    { key: 'pending_confirm', label: '结果待确认', tone: 'warning' as const },
    { key: 'reclaim_failed', label: '积分回收失败', tone: 'warning' as const },
    { key: 'failed', label: '退款失败', tone: 'danger' as const },
    { key: 'completed', label: '退款完成', tone: 'success' as const },
  ]

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="退款管理"
        description="退款分轴跟踪：审核（review_status）、支付渠道退款（payment_refund_status）、积分回收（credit_reclaim_status）与整体状态；申请即冻结剩余基础积分，支付成功后才回收积分，两轴均完成才标记退款完成。"
        actions={(
          <Space>
            <Button onClick={() => navigate('/billing/dead-letters')}>死信任务</Button>
            {canExecute && (
              <Button type="primary" onClick={() => setDirectOpen(true)}>
                运营直接发起退款
              </Button>
            )}
            <Button
              icon={<ReloadOutlined />}
              loading={loading || summaryLoading}
              onClick={() => { void load(); void loadSummary() }}
            >
              刷新
            </Button>
          </Space>
        )}
      />

      <Alert
        type="info"
        showIcon
        title="退款规则（后端强制）"
        description="只退还未消费基础积分对应金额（赠送积分不退款，套餐内赠送积分优先消费，多套餐按购买时间 FIFO）；订单只允许一次性退还当前可退款金额；剩余基础积分为 0 不允许申请；申请即冻结基础积分；支付渠道未受理前可取消，7 天内未受理自动关闭并解冻；审核与执行权限分离；支付结果不明按原退款单号查询，不新建退款请求。"
      />

      <SummaryStrip
        loading={summaryLoading && !summary}
        items={summaryItems.map((item) => ({
          key: item.key,
          label: item.label,
          value: summary ? summary[item.key] ?? 0 : undefined,
          hint: `status = ${item.key}`,
          tone: summary && (summary[item.key] ?? 0) > 0 ? item.tone : 'default',
          active: status === item.key,
          definition: '退款列表接口按 status 精确筛选后的真实总数，点击筛选',
          onClick: () => url.setParams({ status: status === item.key ? undefined : item.key, page: undefined }),
        }))}
      />

      <FilterBar actions={<Button onClick={resetFilters}>重置筛选</Button>}>
        <FilterField label="整体状态">
          <Select
            allowClear
            style={{ width: 170 }}
            placeholder="全部状态"
            value={status || undefined}
            options={REFUND_STATUS_OPTIONS}
            onChange={(value) => url.setParams({ status: value, page: undefined })}
          />
        </FilterField>
        <FilterField label="订单 ID（精确）" grow>
          <Input.Search
            allowClear
            enterButton="查询"
            placeholder="输入订单 ID"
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

      {error && (
        <Alert
          type="error"
          showIcon
          title={error}
          action={<Button size="small" onClick={() => void load()}>重试</Button>}
        />
      )}

      <Table<Refund>
        rowKey="refund_id"
        loading={loading}
        columns={columns}
        dataSource={items}
        scroll={{ x: 1500 }}
        locale={{
          emptyText: (
            <div className="cq-ops-state-block">
              <strong>没有符合条件的退款单</strong>
              <span>调整筛选条件或重置筛选后重试。</span>
            </div>
          ),
        }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: false,
          showTotal: (count) => `共 ${count} 笔退款单`,
          onChange: (next) => url.setParams({ page: next > 1 ? next : undefined }),
        }}
      />

      <DirectRefundModal
        open={directOpen}
        onClose={() => setDirectOpen(false)}
        onDone={() => { void load(); void loadSummary() }}
      />
    </div>
  )
}

// ------------------------------------------------------------------ 详情
export function BillingRefundDetailPage({ refundId }: { refundId: string }) {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canReview = hasPerm('billing.refund.review') || hasPerm('billing.refund.manage')
  const canExecute = hasPerm('billing.refund.execute') || hasPerm('billing.refund.manage')
  const canCancel = canReview || canExecute

  const [refund, setRefund] = useState<Refund | null>(null)
  const [detail, setDetail] = useState<RefundDetailResponse | null>(null)
  const [payment, setPayment] = useState<OrderPayment | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [actionResult, setActionResult] = useState<{
    text: string
    kind: 'success' | 'warning' | 'info'
    at: string
  } | null>(null)
  const [changedPreview, setChangedPreview] = useState<RefundPreview | null>(null)

  const load = useCallback(async () => {
    if (!refundId) return
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.getRefund(refundId)
      setRefund(res.refund)
      setDetail(res)
      setPayment(res.tracking?.payment
        ? { ...res.tracking.payment, updated_at: res.tracking.payment.updated_at || '' }
        : null)
    } catch (err) {
      setError(errorMessage(err, '退款单详情加载失败'))
      setRefund(null)
      setDetail(null)
      setPayment(null)
    } finally {
      setLoading(false)
    }
  }, [refundId])

  useEffect(() => { void load() }, [load])

  function describeResult(result: RefundReviewResult): { text: string; kind: 'success' | 'warning' | 'info' } {
    if (result.status === 'completed') {
      return { text: '退款已完成（支付退款与积分回收均成功）', kind: 'success' }
    }
    if (result.status === 'approved') {
      return { text: '审核通过，等待有执行权限的运营人员执行支付退款', kind: 'success' }
    }
    if (result.status === 'rejected') return { text: '退款申请已驳回，积分冻结已解除', kind: 'success' }
    if (result.status === 'cancelled') return { text: '退款申请已取消，积分冻结已解除', kind: 'success' }
    if (result.status === 'processing') return { text: '退款处理中（系统将自动恢复/查询）', kind: 'info' }
    if (result.status === 'pending_confirm') {
      return { text: '支付渠道结果待确认，积分保持冻结，系统继续按原退款单号查询', kind: 'info' }
    }
    if (result.status === 'reclaim_failed') {
      return { text: '支付退款已成功，但积分回收失败；积分保持冻结并自动重试，尚未完成退款', kind: 'warning' }
    }
    if (result.status === 'failed') {
      const axisLabel = result.axis === 'payment_refund' ? '支付退款轴' : '执行'
      return { text: `退款失败（${axisLabel}${result.detail ? `：${result.detail}` : ''}）`, kind: 'warning' }
    }
    return { text: `处理结果：${result.status}${result.detail ? `（${result.detail}）` : ''}`, kind: 'info' }
  }

  async function runAction(
    action: 'approve' | 'reject' | 'execute' | 'retry' | 'cancel' | 'reconfirm',
    reason: string,
    digest = '',
  ) {
    if (!refund) return
    let result: RefundReviewResult
    try {
      if (action === 'approve') result = await billingOpsApi.approveRefund(refund.refund_id, reason)
      else if (action === 'reject') result = await billingOpsApi.rejectRefund(refund.refund_id, reason)
      else if (action === 'execute' || action === 'reconfirm') {
        result = await billingOpsApi.executeRefund(refund.refund_id, reason, digest || undefined)
      } else if (action === 'retry') result = await billingOpsApi.retryRefund(refund.refund_id, reason)
      else result = await billingOpsApi.cancelRefund(refund.refund_id, reason)
    } catch (err) {
      if (permissionErrorCode(err) === 'preview_changed') {
        const preview = errorPreview(err)
        if (preview) setChangedPreview(preview)
        const text = '退款预览数据与执行时最新数据不一致，后端已停止执行，请核对最新数据后二次确认'
        setActionResult({ text, kind: 'warning', at: new Date().toISOString() })
        message.warning(text)
        await load()
        return
      }
      message.error(errorMessage(err, '操作失败'))
      throw err
    }
    setChangedPreview(null)
    const { text, kind } = describeResult(result)
    setActionResult({ text, kind, at: new Date().toISOString() })
    if (kind === 'success') message.success(text)
    else if (kind === 'warning') message.warning(text)
    else message.info(text)
    await load()
  }

  function retryMeta(): { text: string; description: string } | null {
    if (!refund) return null
    if (!['failed', 'processing', 'pending_confirm', 'reclaim_failed'].includes(refund.status)) return null
    if (refund.status === 'failed' && refund.channel_error_recoverable === false) return null
    if (refund.payment_refund_status !== 'succeeded') {
      return {
        text: refund.payment_refund_status === 'unknown' ? '查询原退款结果' : '重试支付退款',
        description: `支付退款轴为「${statusLabel(BILLING_AXIS_STATUS_MAP, refund.payment_refund_status)}」。本次只处理未完成的支付轴，使用原商户退款单号 ${refund.out_refund_no}（渠道幂等，不新建退款请求）；未成功前不会执行积分回收。`,
      }
    }
    if (!['succeeded', 'skipped'].includes(refund.credit_reclaim_status)) {
      return {
        text: '重试积分回收',
        description: `支付退款轴已成功；积分回收轴为「${statusLabel(BILLING_AXIS_STATUS_MAP, refund.credit_reclaim_status)}」。本次仅重试积分回收，不会重复支付退款；回收成功前保持冻结。`,
      }
    }
    return null
  }

  const events: RefundEvent[] = detail?.tracking?.events ?? []
  const timelineItems: OperationHistoryItem[] = useMemo(() => {
    return events
      .slice()
      .sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)))
      .map((event, index) => ({
        key: `${event.event_id}-${index}`,
        time: event.created_at,
        title: EVENT_LABEL[event.event_type] ?? event.event_type,
        description: [
          event.from_status || event.to_status ? `状态：${event.from_status || '—'} → ${event.to_status || '—'}` : '',
          event.reason ? `原因/说明：${event.reason}` : '',
          event.actor ? `操作人：${event.actor}` : '',
        ].filter(Boolean).join('；') || undefined,
        tone: event.event_type.includes('FAILED') || event.event_type.includes('EXHAUSTED')
          ? 'danger' as const
          : event.event_type.includes('COMPLETED') || event.event_type.includes('SUCCEEDED')
            ? 'success' as const
            : 'default' as const,
      }))
  }, [events])

  if (error && !refund) {
    return (
      <div className="cq-ops-page">
        <PageHeader
          title="退款详情"
          actions={(
            <Button icon={<ArrowLeftOutlined />} onClick={() => navigate(listBackLink('/billing/refunds', REFUND_LIST_SCOPE))}>
              返回列表
            </Button>
          )}
        />
        <Alert
          type="error"
          showIcon
          title="退款单详情加载失败"
          description={(
            <div className="cq-ops-stack">
              <span>{error}</span>
              <div className="cq-ops-row">
                <Button icon={<ReloadOutlined />} onClick={() => void load()}>重试</Button>
                <Button onClick={() => navigate('/billing/refunds')}>返回退款列表</Button>
              </div>
            </div>
          )}
        />
      </div>
    )
  }

  const retry = retryMeta()
  const canReviewNow = Boolean(refund && refund.status === 'pending_review' && canReview)
  const canExecuteNow = Boolean(refund && refund.status === 'approved' && canExecute)
  const canCancelNow = Boolean(
    refund
    && canCancel
    && ['pending_review', 'approved', 'failed'].includes(refund.status)
    && !refund.channel_refund_no
    && ['pending', 'failed'].includes(refund.payment_refund_status),
  )
  const tracking = detail?.tracking
  const channelKey = payment?.channel || refund?.channel || ''

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="退款详情"
        description={refund ? (
          <>
            退款单号 <span className="cq-ops-code">{refund.refund_no}</span>
            {' '}· 原订单 <span className="cq-ops-code">{refund.order_id}</span>
            {' '}· 用户 {refund.masked_user_id || '—'}
            {' '}· 来源 {statusLabel(BILLING_ORIGIN_MAP, refund.origin || 'user')}
          </>
        ) : '正在加载退款单…'}
        actions={(
          <>
            <Button
              icon={<ArrowLeftOutlined />}
              onClick={() => navigate(listBackLink('/billing/refunds', REFUND_LIST_SCOPE))}
            >
              返回列表
            </Button>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
            {refund && canReviewNow && (
              <>
                <SensitiveAction
                  buttonText="审核通过"
                  type="primary"
                  title={`审核通过退款单：${refund.refund_no}`}
                  description={`将通过 ¥${(refund.amount_cents / 100).toFixed(2)} 退款申请；审核通过后进入待执行，不会自动执行支付退款。执行支付退款需「退款执行」权限。`}
                  confirmText="确认通过"
                  onConfirm={(reason) => runAction('approve', reason)}
                />
                <SensitiveAction
                  buttonText="驳回"
                  danger
                  title={`驳回退款单：${refund.refund_no}`}
                  description="驳回必须填写原因；驳回后解除该套餐剩余基础积分冻结，保留历史申请，用户可重新申请。"
                  confirmText="确认驳回"
                  onConfirm={(reason) => runAction('reject', reason)}
                />
              </>
            )}
            {refund && canExecuteNow && (
              <SensitiveAction
                buttonText="执行退款"
                type="primary"
                title={`执行退款：${refund.refund_no}`}
                description={`执行前将重新读取订单/支付/批次/退款状态并重算可退款金额（当前 ¥${(refund.amount_cents / 100).toFixed(2)}，待回收基础积分 ${formatCreditsUnit(refund.credit_reclaim_expected_micro)}）。若预览数据变化会停止执行并要求重新确认。`}
                confirmText="确认执行支付退款"
                onConfirm={(reason) => runAction('execute', reason)}
              />
            )}
            {refund && canExecute && retry && (
              <SensitiveAction
                buttonText={retry.text}
                type="primary"
                title={`${retry.text}：${refund.refund_no}`}
                description={retry.description}
                confirmText={`确认${retry.text}`}
                onConfirm={(reason) => runAction('retry', reason)}
              />
            )}
            {refund && canCancelNow && (
              <SensitiveAction
                buttonText="取消申请"
                danger
                title={`取消退款申请：${refund.refund_no}`}
                description="仅支付渠道尚未受理前允许取消；取消后解除积分冻结并关闭申请。"
                confirmText="确认取消"
                onConfirm={(reason) => runAction('cancel', reason)}
              />
            )}
          </>
        )}
      />

      {error && <Alert type="error" showIcon title={error} />}

      {refund && !canReview && !canExecute && (
        <div className="cq-ops-inline-notice">
          当前账号无退款审核（billing.refund.review）与退款执行（billing.refund.execute）权限，仅可只读查看退款单。
        </div>
      )}

      {actionResult && (
        <Alert
          type={actionResult.kind}
          showIcon
          closable
          onClose={() => setActionResult(null)}
          title="本次操作结果"
          description={(
            <div className="cq-ops-stack-tight">
              <span>{actionResult.text}</span>
              <span className="cq-ops-inline-muted">
                时间：{formatDateTime(actionResult.at)} · 已重新加载后端真实状态
              </span>
            </div>
          )}
        />
      )}

      {changedPreview && (
        <Alert
          type="warning"
          showIcon
          title="执行前数据已变化，已停止执行，请按最新数据重新确认"
          description={(
            <div className="cq-ops-stack">
              <Descriptions
                bordered
                size="small"
                column={2}
                items={[
                  { key: 'paid', label: '实际支付金额', children: formatCentsToYuan(changedPreview.paid_cents) },
                  { key: 'refundable', label: '最新可退款金额', children: formatCentsToYuan(changedPreview.refundable_cents) },
                  { key: 'base', label: '最新剩余基础积分', children: formatCreditsUnit(changedPreview.base_remaining_micro) },
                  { key: 'gift', label: '最新剩余赠送积分', children: formatCreditsUnit(changedPreview.gift_remaining_micro) },
                ]}
              />
              <Space>
                <SensitiveAction
                  buttonText="按最新数据确认执行"
                  type="primary"
                  title={`按最新数据确认执行退款：${refund?.refund_no || ''}`}
                  description={`将按最新数据执行：退款金额 ¥${(changedPreview.refundable_cents / 100).toFixed(2)}，回收基础积分 ${formatCreditsUnit(changedPreview.base_remaining_micro)}。`}
                  confirmText="确认执行"
                  onConfirm={(reason) => runAction('reconfirm', reason, changedPreview.digest)}
                />
                <Button onClick={() => setChangedPreview(null)}>暂不执行</Button>
              </Space>
            </div>
          )}
        />
      )}

      {refund && refund.recovery_exhausted && (
        <Alert
          type="error"
          showIcon
          title="自动恢复次数已耗尽，已进入死信队列"
          description={`错误：${refund.last_recovery_error || refund.channel_error_message || refund.credit_reclaim_error || '—'}。请前往「死信任务」查询后人工重试或标记已处理；积分继续保持冻结，标记已处理不会直接修改账务结果。`}
          action={<Button size="small" onClick={() => navigate('/billing/dead-letters')}>前往死信任务</Button>}
        />
      )}

      {refund?.status === 'pending_review' && refund.expires_at && (
        <Alert
          type="info"
          showIcon
          title={`申请有效期至 ${formatDateTime(refund.expires_at)}`}
          description="7 天有效期（审核/执行共用）：超过 7 天且支付渠道未受理的申请将由后台定时任务自动关闭并解除积分冻结；已被支付渠道受理的退款不受普通有效期影响，继续查询与恢复。"
        />
      )}

      {loading && !refund && <Alert type="info" showIcon title="正在加载退款单详情…" />}

      {refund && (
        <>
          <div className="cq-ops-axis-grid cq-ops-axis-grid--two">
            <DetailPanel
              title="支付退款轴（payment_refund_status）"
              description="支付渠道原路退款执行情况，与积分回收轴独立；结果不明时只按原退款单号查询。"
            >
              <div className="cq-ops-stack">
                <Space size={8} wrap>
                  <Tag color={AXIS_COLOR[refund.payment_refund_status] ?? 'default'}>
                    {statusLabel(BILLING_AXIS_STATUS_MAP, refund.payment_refund_status)}
                  </Tag>
                  <span className="cq-ops-muted">来自后端 payment_refund_status</span>
                </Space>
                <Descriptions
                  bordered
                  size="small"
                  column={1}
                  items={[
                    {
                      key: 'channel',
                      label: '支付渠道 / 原支付交易',
                      children: (
                        <div className="cq-ops-stack-tight">
                          <span>{channelLabel(channelKey || 'mock')}</span>
                          <span className="cq-ops-inline-muted">
                            交易 {refund.payment_transaction_id || '—'} · {payment ? statusLabel(BILLING_PAYMENT_STATUS_MAP, payment.status) : '未获取到支付交易'}
                          </span>
                        </div>
                      ),
                    },
                    {
                      key: 'out_refund_no',
                      label: '商户退款单号（渠道幂等标识）',
                      children: <span className="cq-ops-code">{refund.out_refund_no || '—'}</span>,
                    },
                    {
                      key: 'channel_refund',
                      label: '渠道退款单号 / 渠道状态',
                      children: (
                        <div className="cq-ops-stack-tight">
                          <span className="cq-ops-code">{refund.channel_refund_no || '—'}</span>
                          <span className="cq-ops-inline-muted">
                            {refund.channel_refund_status || '—'} · 查询次数 {refund.query_attempts ?? 0}
                          </span>
                        </div>
                      ),
                    },
                    {
                      key: 'error',
                      label: '失败错误码 / 原因 / 分类',
                      children: refund.channel_error_code || refund.channel_error_message ? (
                        <div className="cq-ops-stack-tight">
                          <span className="cq-ops-code">{refund.channel_error_code || '—'}</span>
                          <span>{refund.channel_error_message || '—'}</span>
                          <span className="cq-ops-inline-muted">
                            分类：{refund.channel_error_recoverable === false
                              ? '明确不可恢复失败（已解冻、不再自动提交）'
                              : '可恢复失败（保持冻结、自动重试原退款单号）'}
                          </span>
                        </div>
                      ) : '—',
                    },
                    {
                      key: 'exec',
                      label: '执行人 / 执行时间 / 执行原因',
                      children: `${refund.executed_by || '—'} · ${formatDateTime(refund.executed_at || '')} · ${refund.execute_reason || '—'}`,
                    },
                    {
                      key: 'review',
                      label: '审核人 / 审核时间 / 审核原因',
                      children: `${refund.reviewed_by || '—'} · ${formatDateTime(refund.reviewed_at || '')} · ${refund.review_reason || '—'}`,
                    },
                  ]}
                />
              </div>
            </DetailPanel>

            <DetailPanel
              title="积分回收轴（credit_reclaim_status）"
              description="申请/发起时冻结基础积分；支付退款成功后才正式回收被冻结积分，不产生负余额。"
            >
              <div className="cq-ops-stack">
                <Space size={8} wrap>
                  <Tag color={AXIS_COLOR[refund.credit_reclaim_status] ?? 'default'}>
                    {statusLabel(BILLING_AXIS_STATUS_MAP, refund.credit_reclaim_status)}
                  </Tag>
                  <span className="cq-ops-muted">来自后端 credit_reclaim_status</span>
                </Space>
                <Descriptions
                  bordered
                  size="small"
                  column={1}
                  items={[
                    { key: 'expected', label: '预期回收基础积分', children: formatCreditsUnit(refund.credit_reclaim_expected_micro) },
                    { key: 'actual', label: '实际回收基础积分', children: formatCreditsUnit(refund.credit_reclaim_actual_micro) },
                    { key: 'skipped', label: '未回收差额', children: formatCreditsUnit(refund.credit_reclaim_skipped_micro) },
                    {
                      key: 'freeze',
                      label: '积分冻结状态',
                      children: tracking?.freeze ? (
                        <div className="cq-ops-stack-tight">
                          <Tag color={tracking.freeze.status === 'frozen' ? 'processing' : tracking.freeze.status === 'reclaimed' ? 'success' : 'default'}>
                            {statusLabel(BILLING_FREEZE_STATUS_MAP, tracking.freeze.status)}
                          </Tag>
                          <span className="cq-ops-inline-muted">
                            批次 <span className="cq-ops-code">{tracking.freeze.lot_id}</span> · 冻结 {formatCreditsUnit(tracking.freeze.base_micro)} 积分
                            {tracking.freeze.reclaimed_at ? ` · 回收于 ${formatDateTime(tracking.freeze.reclaimed_at)}` : ''}
                            {tracking.freeze.released_at ? ` · 解冻于 ${formatDateTime(tracking.freeze.released_at)}` : ''}
                          </span>
                        </div>
                      ) : '无冻结记录（未发放积分或无需冻结）',
                    },
                    {
                      key: 'tx',
                      label: '回收流水号',
                      children: refund.credit_reclaim_tx_id ? <span className="cq-ops-code">{refund.credit_reclaim_tx_id}</span> : '—',
                    },
                    {
                      key: 'error',
                      label: '回收失败原因 / 自动恢复',
                      children: (
                        <div className="cq-ops-stack-tight">
                          <span>{refund.credit_reclaim_error || refund.last_recovery_error || '—'}</span>
                          <span className="cq-ops-inline-muted">
                            自动恢复次数 {refund.recovery_attempts ?? 0}
                            {refund.recovery_exhausted ? ' · 已耗尽进入死信' : ''}
                          </span>
                        </div>
                      ),
                    },
                    { key: 'completed_at', label: '完成时间', children: formatDateTime(refund.completed_at || '') },
                  ]}
                />
              </div>
            </DetailPanel>
          </div>

          <DetailPanel title="退款金额计算依据（后端 Decimal 计算，赠送积分不进入金额）">
            <Descriptions
              bordered
              size="small"
              column={2}
              items={[
                {
                  key: 'formula',
                  label: '计算公式',
                  span: 2,
                  children: '退款金额 = round(订单实际支付金额 × 剩余基础积分 ÷ 原基础积分, 2)，四舍五入到分；不超过实际支付金额',
                },
                { key: 'paid', label: '订单实际支付金额', children: formatCentsToYuan(refund.calc_paid_cents ?? tracking?.calc_basis.paid_cents ?? 0) },
                { key: 'refundable', label: '可退款金额', children: formatCentsToYuan(refund.calc_refundable_cents ?? refund.amount_cents) },
                { key: 'base_given', label: '原基础积分', children: formatCreditsUnit(refund.calc_base_granted_micro ?? 0) },
                { key: 'base_left', label: '剩余基础积分（待回收）', children: formatCreditsUnit(refund.calc_base_remaining_micro ?? 0) },
                { key: 'gift_left', label: '剩余赠送积分（不进入金额）', children: formatCreditsUnit(refund.calc_gift_remaining_micro ?? 0) },
                { key: 'digest', label: '计算快照摘要', children: <span className="cq-ops-code">{refund.calc_digest || '—'}</span> },
              ]}
            />
          </DetailPanel>

          <DetailPanel title="退款基本信息">
            <Descriptions
              bordered
              size="small"
              column={2}
              items={[
                {
                  key: 'refund_id',
                  label: '退款单 ID / 退款单号',
                  children: (
                    <Space size={6} wrap>
                      <span className="cq-ops-code">{refund.refund_id}</span>
                      <span className="cq-ops-code">{refund.refund_no}</span>
                    </Space>
                  ),
                },
                {
                  key: 'origin',
                  label: '来源 / 申请人',
                  children: `${statusLabel(BILLING_ORIGIN_MAP, refund.origin || 'user')}${refund.initiator ? ` · ${refund.initiator}` : ''}`,
                },
                { key: 'order_id', label: '原订单 ID', children: <span className="cq-ops-code">{refund.order_id}</span> },
                { key: 'user', label: '用户（脱敏）', children: refund.masked_user_id || '—' },
                {
                  key: 'amount',
                  label: '退款金额',
                  children: `${formatCentsToYuan(refund.amount_cents)}（${refund.amount_cents} 分）`,
                },
                {
                  key: 'status',
                  label: '整体状态',
                  children: (
                    <Tag color={REFUND_STATUS_COLOR[refund.status] ?? 'default'}>
                      {statusLabel(BILLING_REFUND_STATUS_MAP, refund.status)}
                    </Tag>
                  ),
                },
                {
                  key: 'review_status',
                  label: '审核状态',
                  children: statusLabel(BILLING_REVIEW_STATUS_MAP, refund.review_status || 'pending'),
                },
                { key: 'expires_at', label: '申请有效期', children: refund.expires_at ? formatDateTime(refund.expires_at) : '—' },
                { key: 'reason', label: '申请原因', span: 2, children: refund.reason || '—' },
                {
                  key: 'closed',
                  label: '关闭时间 / 原因',
                  span: 2,
                  children: refund.closed_at ? `${formatDateTime(refund.closed_at)} · ${refund.close_reason || '—'}` : '—',
                },
                { key: 'created_at', label: '申请时间', children: formatDateTime(refund.created_at) },
                { key: 'completed_at', label: '完成时间', children: formatDateTime(refund.completed_at || '') },
              ]}
            />
          </DetailPanel>

          <div className="cq-ops-split">
            <DetailPanel
              title="退款操作/状态事件历史"
              description="来自退款事件表（refund_event），与账务流水、运营审计分别记录。"
            >
              <OperationHistory items={timelineItems} emptyText="暂无操作事件记录" />
            </DetailPanel>

            <DetailPanel title="关联业务与批次追踪">
              <div className="cq-ops-stack">
                <RelatedLinks
                  items={[
                    {
                      key: 'order',
                      title: '原订单详情',
                      description: '查看原订单生命周期、支付交易与履约信息',
                      meta: refund.order_id,
                      onClick: () => navigate(`/billing/orders/${encodeURIComponent(refund.order_id)}`),
                    },
                    {
                      key: 'refund_list',
                      title: '该订单的全部退款单',
                      description: '退款列表接口支持按 order_id 精确筛选',
                      meta: `order_id=${refund.order_id}`,
                      onClick: () => navigate(opsLink('/billing/refunds', { order_id: refund.order_id })),
                    },
                    {
                      key: 'dead_letters',
                      title: '死信任务管理',
                      description: '查询计费/退款死信任务、人工重试与标记已处理',
                      meta: refund.recovery_exhausted ? '当前退款已进入死信' : '死信列表',
                      onClick: () => navigate('/billing/dead-letters'),
                    },
                  ]}
                />
                <Descriptions
                  bordered
                  size="small"
                  column={1}
                  items={[
                    {
                      key: 'lots',
                      label: '套餐积分批次（基础 / 赠送）',
                      children: (
                        <div className="cq-ops-stack-tight">
                          <span>基础批次：{String((tracking?.base_lot as { lot_id?: string } | null)?.lot_id || '—')}</span>
                          <span>赠送批次：{String((tracking?.gift_lot as { lot_id?: string } | null)?.lot_id || '—')}</span>
                        </div>
                      ),
                    },
                    {
                      key: 'consumption',
                      label: '消费批次分配明细',
                      children: tracking?.consumption_allocations?.length ? (
                        <Table
                          size="small"
                          rowKey="allocation_id"
                          pagination={false}
                          dataSource={tracking.consumption_allocations}
                          columns={[
                            { title: '批次', dataIndex: 'lot_id', key: 'lot_id', render: (v: string) => <span className="cq-ops-code">{v}</span> },
                            { title: '类型', dataIndex: 'credit_kind', key: 'kind', render: (v: string) => v || '—' },
                            { title: '消耗积分', dataIndex: 'amount_micro', key: 'amount', render: (v: number) => formatCredits(v) },
                            { title: '时间', dataIndex: 'created_at', key: 'time', render: (v: string) => formatDateTime(v) },
                          ]}
                        />
                      ) : '暂无消费分配明细（AI 预扣/结算明细见预授权批次表）',
                    },
                  ]}
                />
              </div>
            </DetailPanel>
          </div>
        </>
      )}
    </div>
  )
}
