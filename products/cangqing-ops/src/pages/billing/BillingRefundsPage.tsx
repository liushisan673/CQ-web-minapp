import { useCallback, useEffect, useState } from 'react'
import {
  Alert, App, Button, Descriptions, Drawer, Input, Select, Space, Table, Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import { billingOpsApi, type Refund } from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { formatCentsToYuan, formatCredits, formatDateTime } from '../../utils/format'
import {
  BILLING_AXIS_STATUS_MAP,
  BILLING_REFUND_STATUS_MAP,
  statusLabel,
} from '../../utils/statusMaps'

const REFUND_STATUS_COLOR: Record<string, string> = {
  pending_review: 'processing',
  approved: 'blue',
  rejected: 'default',
  processing: 'processing',
  completed: 'success',
  failed: 'error',
}

const AXIS_COLOR: Record<string, string> = {
  pending: 'default',
  succeeded: 'success',
  skipped: 'warning',
  failed: 'error',
}

const REFUND_STATUS_OPTIONS = Object.entries(BILLING_REFUND_STATUS_MAP).map(([value, label]) => ({
  value, label,
}))

export default function BillingRefundsPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.refund.manage')

  const [items, setItems] = useState<Refund[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [status, setStatus] = useState<string | undefined>()
  const [orderIdFilter, setOrderIdFilter] = useState('')
  const [userIdFilter, setUserIdFilter] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [selected, setSelected] = useState<Refund | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [actionResult, setActionResult] = useState<string | null>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listRefunds({
        status,
        order_id: orderIdFilter.trim() || undefined,
        user_id: userIdFilter.trim() || undefined,
        page, page_size: pageSize,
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
  }, [status, orderIdFilter, userIdFilter, page, pageSize])

  useEffect(() => { void load() }, [load])

  const refreshSelected = useCallback(async (refundId: string) => {
    setDetailLoading(true)
    try {
      const res = await billingOpsApi.getRefund(refundId)
      setSelected(res.refund)
      return res.refund
    } catch (err) {
      message.error(errorMessage(err, '退款详情加载失败'))
      return null
    } finally {
      setDetailLoading(false)
    }
  }, [message])

  async function openDetail(record: Refund) {
    setSelected(record)
    setActionResult(null)
    await refreshSelected(record.refund_id)
  }

  async function runReview(action: 'approve' | 'reject' | 'retry', reason: string) {
    if (!selected) return
    let result
    try {
      if (action === 'approve') result = await billingOpsApi.approveRefund(selected.refund_id, reason)
      else if (action === 'reject') result = await billingOpsApi.rejectRefund(selected.refund_id, reason)
      else result = await billingOpsApi.retryRefund(selected.refund_id, reason)
    } catch (err) {
      message.error(errorMessage(err, action === 'approve' ? '审核通过失败' : action === 'reject' ? '驳回失败' : '重试失败'))
      throw err
    }
    const labelMap: Record<string, string> = {
      completed: '退款已完成（支付退款与积分回收均成功）',
      rejected: '退款申请已驳回',
      processing: '退款处理中',
      failed: `退款失败（${result.axis === 'credit_reclaim' ? '积分回收轴' : result.axis === 'payment_refund' ? '支付退款轴' : '执行失败'}），可按条件重试`,
    }
    const text = labelMap[result.status] ?? `处理结果：${result.status}`
    setActionResult(text)
    if (result.status === 'completed' || result.status === 'rejected') message.success(text)
    else if (result.status === 'failed') message.warning(text)
    else message.info(text)
    await refreshSelected(selected.refund_id)
    await load()
  }

  const columns: ColumnsType<Refund> = [
    {
      title: '退款单',
      key: 'refund',
      width: 280,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span className="cq-ops-code">{record.refund_no}</span>
          <span className="cq-ops-inline-muted">订单 {record.order_id}</span>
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
      title: '退款金额',
      key: 'amount',
      width: 110,
      render: (_, record) => formatCentsToYuan(record.amount_cents),
    },
    {
      title: '申请状态',
      key: 'status',
      width: 110,
      render: (_, record) => (
        <Tag color={REFUND_STATUS_COLOR[record.status] ?? 'default'}>
          {statusLabel(BILLING_REFUND_STATUS_MAP, record.status)}
        </Tag>
      ),
    },
    {
      title: '支付退款轴',
      key: 'payment_axis',
      width: 120,
      render: (_, record) => (
        <Tag color={AXIS_COLOR[record.payment_refund_status] ?? 'default'}>
          {statusLabel(BILLING_AXIS_STATUS_MAP, record.payment_refund_status)}
        </Tag>
      ),
    },
    {
      title: '积分回收轴',
      key: 'credit_axis',
      width: 140,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Tag color={AXIS_COLOR[record.credit_reclaim_status] ?? 'default'}>
            {statusLabel(BILLING_AXIS_STATUS_MAP, record.credit_reclaim_status)}
          </Tag>
          <span className="cq-ops-inline-muted">
            回收 {formatCredits(record.credit_reclaim_actual_micro)} / 预期 {formatCredits(record.credit_reclaim_expected_micro)}
          </span>
        </div>
      ),
    },
    {
      title: '申请时间',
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
        <Button size="small" onClick={() => void openDetail(record)}>查看 / 审核</Button>
      ),
    },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>退款管理</h2>
          <p className="cq-ops-page-desc">
            退款审核与双轴执行跟踪：人民币退款（payment_refund_status）与积分回收（credit_reclaim_status）独立状态与重试；
            支付退款成功后才触发积分回收，仅回收原发放批次未消耗剩余，不产生负余额；
            {!canManage && ' 当前账号缺少 billing.refund.manage 权限，仅可只读查看。'}
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
        </div>
      </div>

      <Alert
        type="info"
        showIcon
        title="退款规则（后端强制）"
        description="已消耗比例对应的金额不支持自动退款（补偿请走账户管理的补偿发放）；超过 12 个月的订单不支持自动退款；同一账号同时仅允许一笔处理中退款申请；支付退款失败可重试，支付退款未成功前不回收积分。"
      />

      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <Select
            allowClear
            placeholder="退款状态"
            value={status}
            style={{ width: 150 }}
            options={REFUND_STATUS_OPTIONS}
            onChange={(value) => { setStatus(value); setPage(1) }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <Input
            allowClear
            placeholder="订单 ID（精确）"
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

      <Table<Refund>
        rowKey="refund_id"
        loading={loading}
        columns={columns}
        dataSource={items}
        scroll={{ x: 1300 }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          showTotal: (count) => `共 ${count} 笔退款单`,
          onChange: (nextPage, nextSize) => {
            setPage(nextPage)
            if (nextSize !== pageSize) {
              setPageSize(nextSize)
              setPage(1)
            }
          },
        }}
      />

      <Drawer
        open={Boolean(selected)}
        title={selected ? `退款单详情：${selected.refund_no}` : '退款单详情'}
        width={640}
        onClose={() => { setSelected(null); setActionResult(null) }}
        destroyOnHidden
      >
        {selected && (
          <div className="cq-ops-stack">
            {actionResult && <Alert type="info" showIcon title={actionResult} />}
            {selected.status === 'pending_review' && canManage && (
              <Space>
                <SensitiveAction
                  buttonText="审核通过"
                  type="primary"
                  title={`审核通过退款单：${selected.refund_no}`}
                  description={`将通过 ${formatCentsToYuan(selected.amount_cents)} 人民币退款申请；支付退款成功后自动回收原批次未消耗剩余积分（预期回收 ${formatCredits(selected.credit_reclaim_expected_micro)} 积分），不产生负余额。`}
                  confirmText="确认通过"
                  onConfirm={(reason) => runReview('approve', reason)}
                />
                <SensitiveAction
                  buttonText="驳回"
                  danger
                  title={`驳回退款单：${selected.refund_no}`}
                  description="驳回后该申请关闭，不执行退款与积分回收；用户可重新发起新的退款申请。"
                  confirmText="确认驳回"
                  onConfirm={(reason) => runReview('reject', reason)}
                />
              </Space>
            )}
            {(selected.status === 'failed' || selected.status === 'processing') && canManage && (
              <Space>
                <SensitiveAction
                  buttonText="重试退款执行"
                  type="primary"
                  title={`重试退款单：${selected.refund_no}`}
                  description="按当前双轴状态重试：支付退款轴未成功时重试支付退款；支付退款成功后重试积分回收；已完成轴不会重复执行。"
                  confirmText="确认重试"
                  onConfirm={(reason) => runReview('retry', reason)}
                />
              </Space>
            )}
            {selected.status === 'failed' && (
              <Alert
                type="warning"
                showIcon
                title="上一次执行失败"
                description="支付退款轴失败常见于渠道未开通资质或测试替身未启用；请确认渠道可用后重试。支付退款未成功前不会回收积分。"
              />
            )}
            <Descriptions
              bordered
              size="small"
              column={1}
              items={[
                {
                  key: 'refund_id',
                  label: '退款单 ID / 退款单号',
                  children: (
                    <span>
                      <span className="cq-ops-code">{selected.refund_id}</span>
                      {' · '}
                      <span className="cq-ops-code">{selected.refund_no}</span>
                    </span>
                  ),
                },
                { key: 'order_id', label: '订单 ID', children: <span className="cq-ops-code">{selected.order_id}</span> },
                {
                  key: 'user',
                  label: '用户（脱敏）',
                  children: selected.masked_user_id || '—',
                },
                {
                  key: 'amount',
                  label: '退款金额',
                  children: `${formatCentsToYuan(selected.amount_cents)}（${selected.amount_cents} 分）`,
                },
                {
                  key: 'status',
                  label: '申请状态',
                  children: (
                    <Tag color={REFUND_STATUS_COLOR[selected.status] ?? 'default'}>
                      {statusLabel(BILLING_REFUND_STATUS_MAP, selected.status)}
                    </Tag>
                  ),
                },
                {
                  key: 'payment_axis',
                  label: '支付退款轴',
                  children: statusLabel(BILLING_AXIS_STATUS_MAP, selected.payment_refund_status),
                },
                {
                  key: 'credit_axis',
                  label: '积分回收轴',
                  children: (
                    <span>
                      {statusLabel(BILLING_AXIS_STATUS_MAP, selected.credit_reclaim_status)}
                      {`（预期 ${formatCredits(selected.credit_reclaim_expected_micro)} / 实际 ${formatCredits(selected.credit_reclaim_actual_micro)} / 跳过 ${formatCredits(selected.credit_reclaim_skipped_micro)} 积分）`}
                    </span>
                  ),
                },
                {
                  key: 'reason',
                  label: '申请原因',
                  children: selected.reason || '—',
                },
                {
                  key: 'reviewed',
                  label: '审核人 / 审核时间',
                  children: `${selected.reviewed_by || '—'} · ${formatDateTime(selected.reviewed_at)}`,
                },
                {
                  key: 'created_at',
                  label: '申请时间',
                  children: formatDateTime(selected.created_at),
                },
                {
                  key: 'completed_at',
                  label: '完成时间',
                  children: formatDateTime(selected.completed_at),
                },
                {
                  key: 'tx',
                  label: '原支付交易 ID',
                  children: selected.payment_transaction_id
                    ? <span className="cq-ops-code">{selected.payment_transaction_id}</span>
                    : '—',
                },
              ]}
            />
            {detailLoading && <div className="cq-ops-muted">正在刷新退款单状态…</div>}
          </div>
        )}
      </Drawer>
    </div>
  )
}
