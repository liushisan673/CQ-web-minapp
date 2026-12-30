import { useCallback, useEffect, useMemo, useState } from 'react'
import {
  Alert, App, Button, DatePicker, Descriptions, Drawer, Input, InputNumber, Select, Space, Table, Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import type { Dayjs } from 'dayjs'
import { ReloadOutlined } from '@ant-design/icons'
import { ApiError, errorMessage } from '../../api/client'
import {
  feedbackApi,
  type FeedbackDetail,
  type FeedbackItem,
  type FeedbackPatchPayload,
  type FeedbackStatus,
} from '../../api/feedback'
import { useAuth } from '../../auth/AuthContext'
import EmptyState from '../../components/common/EmptyState'
import { formatCredits, formatDateTime } from '../../utils/format'
import {
  FEEDBACK_CATEGORY_MAP,
  FEEDBACK_CLIENT_MAP,
  FEEDBACK_STATUS_MAP,
  statusLabel,
} from '../../utils/statusMaps'

type RangeValue = [Dayjs | null, Dayjs | null] | null

const STATUS_COLOR: Record<string, string> = {
  pending: 'gold',
  in_progress: 'blue',
  resolved: 'green',
  rejected: 'default',
}

const STATUS_OPTIONS: Array<{ value: FeedbackStatus; label: string }> = [
  { value: 'pending', label: '待处理' },
  { value: 'in_progress', label: '处理中' },
  { value: 'resolved', label: '已解决' },
  { value: 'rejected', label: '已驳回' },
]

const CATEGORY_OPTIONS = Object.entries(FEEDBACK_CATEGORY_MAP).map(([value, label]) => ({ value, label }))

const CLIENT_OPTIONS = Object.entries(FEEDBACK_CLIENT_MAP).map(([value, label]) => ({ value, label }))

function makeKey(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`
}

export default function FeedbackPage() {
  const { message } = App.useApp()
  const { hasPerm, systemStatus } = useAuth()
  const canManage = hasPerm('ops.feedback.manage')
  const canAdjust = hasPerm('billing.account.adjust')
  const billingOff = systemStatus?.billing_mode === 'off'

  const [items, setItems] = useState<FeedbackItem[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState<FeedbackStatus | undefined>()
  const [category, setCategory] = useState<string | undefined>()
  const [client, setClient] = useState<string | undefined>()
  const [range, setRange] = useState<RangeValue>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const [detailOpen, setDetailOpen] = useState(false)
  const [detail, setDetail] = useState<FeedbackDetail | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState<string | null>(null)
  const [targetStatus, setTargetStatus] = useState<FeedbackStatus | undefined>()
  const [handlingNote, setHandlingNote] = useState('')
  const [compensationCredits, setCompensationCredits] = useState<number | null>(null)
  const [compensationReason, setCompensationReason] = useState('')
  const [actionReason, setActionReason] = useState('')
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const [idemKey, setIdemKey] = useState(makeKey())

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await feedbackApi.list({
        q: query.trim() || undefined,
        status, category, client,
        created_from: range?.[0] ? range[0].startOf('day').toISOString() : undefined,
        created_to: range?.[1] ? range[1].endOf('day').toISOString() : undefined,
        page, page_size: pageSize,
      })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setError(errorMessage(err, '反馈列表加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [query, status, category, client, range, page, pageSize])

  useEffect(() => { void load() }, [load])

  const loadDetail = useCallback(async (feedbackId: string) => {
    setDetailLoading(true)
    setDetailError(null)
    try {
      const res = await feedbackApi.detail(feedbackId)
      setDetail(res)
      setTargetStatus(undefined)
      setHandlingNote(res.handling_note || '')
      setCompensationCredits(null)
      setCompensationReason('')
      setActionReason('')
      setSubmitError(null)
      setIdemKey(makeKey())
    } catch (err) {
      setDetailError(errorMessage(err, '反馈详情加载失败'))
      setDetail(null)
    } finally {
      setDetailLoading(false)
    }
  }, [])

  const openDetail = (record: FeedbackItem) => {
    setDetailOpen(true)
    void loadDetail(record.feedback_id)
  }

  const submit = async () => {
    if (!detail || !canManage) return
    const reason = actionReason.trim()
    if (!reason) {
      setSubmitError('请填写操作原因（将记入审计）')
      return
    }
    const payload: FeedbackPatchPayload = { version: detail.version, handling_note: handlingNote }
    const nextStatus = targetStatus ?? detail.status
    if (nextStatus !== detail.status) payload.status = nextStatus
    if (compensationCredits && compensationCredits > 0) {
      if (!canAdjust) {
        setSubmitError('缺少 billing.account.adjust 权限，不能发放补偿')
        return
      }
      if (billingOff) {
        setSubmitError('依赖计费/未开通（当前计费模式 off），补偿联动不可用')
        return
      }
      payload.compensation_micro = Math.round(compensationCredits * 1_000_000)
      if (compensationReason.trim()) payload.compensation_reason = compensationReason.trim()
    }
    if (!payload.status && (payload.handling_note ?? '') === (detail.handling_note ?? '')) {
      setSubmitError('未填写任何变更（状态/备注/补偿）')
      return
    }
    setSubmitting(true)
    setSubmitError(null)
    try {
      const res = await feedbackApi.patch(detail.feedback_id, payload, {
        reason, idempotencyKey: idemKey,
      })
      if (res.duplicate) {
        message.info('该请求已处理（幂等重放，不重复发放补偿）')
      } else {
        message.success('反馈已处理')
        if (res.compensation) {
          if (res.compensation.status === 'created') {
            message.success(`已发放补偿 ${formatCredits(res.compensation.amount_micro)} 积分`)
          } else if (res.compensation.status === 'duplicate') {
            message.info('补偿已发放过（幂等未重复入账）')
          } else {
            message.warning(res.compensation.detail || `补偿结果：${res.compensation.status}`)
          }
        }
      }
      await loadDetail(detail.feedback_id)
      await load()
    } catch (err) {
      if (err instanceof ApiError && err.code === 'feedback_version_conflict') {
        const raw = err.raw as { current_version?: number; current_status?: string } | undefined
        setSubmitError(
          `并发冲突：该反馈已被他人处理（当前版本 v${raw?.current_version ?? '?'}，状态 ${statusLabel(FEEDBACK_STATUS_MAP, raw?.current_status)}）。已刷新详情，请确认后重试。`,
        )
        await loadDetail(detail.feedback_id)
      } else {
        setSubmitError(errorMessage(err, '反馈处理失败'))
      }
    } finally {
      setSubmitting(false)
    }
  }

  const columns: ColumnsType<FeedbackItem> = useMemo(() => [
    {
      title: '反馈',
      key: 'id',
      width: 190,
      render: (_, record) => <span className="cq-ops-code">{record.feedback_id}</span>,
    },
    {
      title: '用户（user_id）',
      dataIndex: 'user_id',
      key: 'user',
      width: 170,
      render: (value: string) => <span className="cq-ops-code">{value || '—'}</span>,
    },
    {
      title: '分类 / 客户端',
      key: 'category',
      width: 150,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{statusLabel(FEEDBACK_CATEGORY_MAP, record.category)}</span>
          <span className="cq-ops-inline-muted">{statusLabel(FEEDBACK_CLIENT_MAP, record.client_type)}</span>
        </div>
      ),
    },
    {
      title: '状态',
      key: 'status',
      width: 110,
      render: (_, record) => (
        <Tag color={STATUS_COLOR[record.status] ?? 'default'}>
          {statusLabel(FEEDBACK_STATUS_MAP, record.status)}
        </Tag>
      ),
    },
    {
      title: '版本',
      dataIndex: 'version',
      key: 'version',
      width: 70,
      render: (value: number) => `v${value}`,
    },
    {
      title: '补偿关联',
      dataIndex: 'compensation_tx_id',
      key: 'comp',
      width: 150,
      render: (value: string) => value ? <span className="cq-ops-code">{value}</span> : '—',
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
        <Button size="small" onClick={() => openDetail(record)}>查看 / 处理</Button>
      ),
    },
  ], [])

  const transitions = detail?.allowed_transitions ?? []
  const canTransit = transitions.length > 0
  const isFinal = detail?.status === 'resolved' || detail?.status === 'rejected'

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>用户反馈</h2>
          <p className="cq-ops-page-desc">
            用户反馈列表/详情/状态流转/处理备注与积分补偿联动；
            <strong>乐观锁</strong>避免并发处理覆盖；补偿走 B5-1 账户发放/补偿（只生成批次与流水，不直改余额）并写审计；
            <strong>不把私人会话正文扩散到反馈页</strong>。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
        </div>
      </div>

      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item cq-ops-filter-item-grow">
          <Input.Search
            allowClear
            placeholder="按反馈 ID / user_id / 反馈内容搜索"
            enterButton="搜索"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onSearch={() => { setPage(1); void load() }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <Select
            allowClear
            placeholder="状态"
            value={status}
            style={{ width: 130 }}
            options={STATUS_OPTIONS}
            onChange={(value) => { setStatus(value); setPage(1) }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <Select
            allowClear
            placeholder="分类"
            value={category}
            style={{ width: 130 }}
            options={CATEGORY_OPTIONS}
            onChange={(value) => { setCategory(value); setPage(1) }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <Select
            allowClear
            placeholder="客户端"
            value={client}
            style={{ width: 120 }}
            options={CLIENT_OPTIONS}
            onChange={(value) => { setClient(value); setPage(1) }}
          />
        </div>
        <div className="cq-ops-filter-item">
          <DatePicker.RangePicker
            format="YYYY-MM-DD"
            value={range}
            onChange={(value) => { setRange(value as RangeValue); setPage(1) }}
          />
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}

      <Table<FeedbackItem>
        rowKey="feedback_id"
        loading={loading}
        columns={columns}
        dataSource={items}
        scroll={{ x: 1200 }}
        locale={{ emptyText: <EmptyState title="暂无反馈数据" description="用户端提交反馈后将在此展示" /> }}
        pagination={{
          current: page,
          pageSize,
          total,
          showSizeChanger: true,
          showTotal: (count) => `共 ${count} 条反馈`,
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
        open={detailOpen}
        width={620}
        title={detail ? `反馈 ${detail.feedback_id}` : '反馈详情'}
        onClose={() => setDetailOpen(false)}
        destroyOnHidden
      >
        {detailError && <Alert type="error" showIcon title={detailError} />}
        {detailLoading && <EmptyState title="正在加载反馈详情…" />}
        {!detailLoading && detail && (
          <div className="cq-ops-stack">
            <Descriptions bordered column={1} size="small">
              <Descriptions.Item label="用户 user_id">
                <span className="cq-ops-code">{detail.user_id}</span>
              </Descriptions.Item>
              <Descriptions.Item label="分类 / 客户端">
                {statusLabel(FEEDBACK_CATEGORY_MAP, detail.category)} · {statusLabel(FEEDBACK_CLIENT_MAP, detail.client_type)}
              </Descriptions.Item>
              <Descriptions.Item label="状态 / 版本">
                <Tag color={STATUS_COLOR[detail.status] ?? 'default'}>
                  {statusLabel(FEEDBACK_STATUS_MAP, detail.status)}
                </Tag>
                <span>v{detail.version}</span>
              </Descriptions.Item>
              <Descriptions.Item label="反馈内容">
                <div style={{ whiteSpace: 'pre-wrap' }}>{detail.content}</div>
              </Descriptions.Item>
              <Descriptions.Item label="联系方式（脱敏）">{detail.contact_masked || '—'}</Descriptions.Item>
              <Descriptions.Item label="处理备注">{detail.handling_note || '—'}</Descriptions.Item>
              <Descriptions.Item label="补偿关联">{detail.compensation_tx_id || '—'}</Descriptions.Item>
              <Descriptions.Item label="时间">
                创建 {formatDateTime(detail.created_at)} · 更新 {formatDateTime(detail.updated_at)}
                {detail.handled_at ? ` · 结单 ${formatDateTime(detail.handled_at)}` : ''}
              </Descriptions.Item>
            </Descriptions>

            {!canManage && (
              <Alert type="info" showIcon title="当前账号缺少 ops.feedback.manage 权限，仅可只读查看" />
            )}

            {canManage && (
              <div className="cq-ops-stack">
                <div className="cq-ops-section-title">处理该反馈</div>
                {isFinal && (
                  <Alert type="info" showIcon title="该反馈已结单（已解决/已驳回），仅可补充处理备注或追加补偿（不改状态）" />
                )}
                <div>
                  <div className="cq-ops-muted">目标状态</div>
                  <Select
                    style={{ width: '100%', marginTop: 4 }}
                    value={targetStatus}
                    disabled={!canTransit}
                    placeholder={canTransit ? '选择目标状态' : '当前状态无可流转目标'}
                    options={transitions.map((value) => ({
                      value, label: statusLabel(FEEDBACK_STATUS_MAP, value),
                    }))}
                    onChange={(value) => setTargetStatus(value)}
                  />
                </div>
                <div>
                  <div className="cq-ops-muted">处理备注</div>
                  <Input.TextArea
                    rows={3}
                    maxLength={1000}
                    showCount
                    value={handlingNote}
                    onChange={(event) => setHandlingNote(event.target.value)}
                    placeholder="填写处理说明（用户不可见，仅运营留痕）"
                  />
                </div>
                <div className="cq-ops-stack-tight">
                  <div className="cq-ops-muted">积分补偿联动</div>
                  {!canAdjust ? (
                    <Alert type="info" showIcon title="补偿联动需 billing.account.adjust 权限，已隐藏补偿入口" />
                  ) : billingOff ? (
                    <Alert
                      type="warning"
                      showIcon
                      title="依赖计费/未开通"
                      description="当前计费模式为 off，补偿联动不可用（后端将拒绝，不伪造补偿成功）。"
                    />
                  ) : (
                    <>
                      <Space wrap>
                        <InputNumber
                          min={0}
                          step={1}
                          style={{ width: 160 }}
                          value={compensationCredits}
                          onChange={(value) => setCompensationCredits(value)}
                          placeholder="补偿积分数"
                        />
                        <Input
                          style={{ width: 260 }}
                          value={compensationReason}
                          onChange={(event) => setCompensationReason(event.target.value)}
                          placeholder="补偿原因（写入计费审计）"
                        />
                      </Space>
                      <div className="cq-ops-form-hint">
                        走 B5-1 grant_credits（ADJUST_COMPENSATION），只生成积分批次与流水并回写 compensation_tx_id，不直接改余额。
                      </div>
                    </>
                  )}
                </div>
                <div>
                  <div className="cq-ops-muted">操作原因（必填，记入操作审计）</div>
                  <Input.TextArea
                    rows={2}
                    maxLength={500}
                    showCount
                    value={actionReason}
                    onChange={(event) => setActionReason(event.target.value)}
                    placeholder="请填写本次处理原因"
                  />
                </div>
                {submitError && <Alert type="error" showIcon title={submitError} />}
                <div>
                  <Button type="primary" loading={submitting} onClick={() => void submit()}>
                    提交处理
                  </Button>
                </div>
              </div>
            )}
          </div>
        )}
      </Drawer>
    </div>
  )
}
