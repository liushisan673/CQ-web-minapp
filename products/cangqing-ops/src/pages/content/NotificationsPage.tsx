import { useCallback, useEffect, useState } from 'react'
import {
  Alert, Button, Drawer, Empty, Form, Input, Modal, Select, Space, Table, Tag, message,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { contentOpsApi, type BatchInput, type DeliveryItem, type NotificationBatch } from '../../api/contentOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { formatDateTime } from '../../utils/format'
import { ANNOUNCEMENT_LEVEL_MAP, BATCH_STATUS_MAP, statusLabel } from '../../utils/statusMaps'

const TARGET_SCOPE_OPTIONS = [
  { value: 'all', label: '全部活跃用户' },
  { value: 'user_ids', label: '指定 user_id（逗号分隔，≤1000）' },
  { value: 'client_type', label: '按客户端类型（后端枚举）' },
  { value: 'grade', label: '按年级（后端枚举）' },
  { value: 'account_status', label: '按账号状态（后端枚举）' },
]

const TYPE_OPTIONS = [
  'system', 'billing', 'credit', 'security', 'recharge_succeeded', 'refund_completed',
].map((value) => ({ value, label: value }))

const STATUS_COLOR: Record<string, string> = {
  draft: 'default',
  pending: 'processing',
  processing: 'processing',
  succeeded: 'success',
  partial_failed: 'warning',
  failed: 'error',
  cancelled: 'default',
}

type DraftForm = {
  title: string
  body: string
  content_format?: 'markdown' | 'plain'
  level?: BatchInput['level']
  type?: string
  target_scope?: string
  target_value?: string
  dedupe_key?: string
}

export default function NotificationsPage() {
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.notification.manage')
  const [items, setItems] = useState<NotificationBatch[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [statusFilter, setStatusFilter] = useState<string | undefined>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [form] = Form.useForm()
  const [draftReason, setDraftReason] = useState('')
  const [draftError, setDraftError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [deliveryBatch, setDeliveryBatch] = useState<NotificationBatch | null>(null)
  const [deliveries, setDeliveries] = useState<DeliveryItem[]>([])
  const [deliverySummary, setDeliverySummary] = useState<Record<string, number>>({})
  const [deliveryLoading, setDeliveryLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await contentOpsApi.listBatches({ status: statusFilter, page, page_size: pageSize })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setError(errorMessage(err, '通知批次加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [statusFilter, page, pageSize])

  useEffect(() => { void load() }, [load])

  async function openDeliveries(batch: NotificationBatch) {
    setDeliveryBatch(batch)
    setDeliveryLoading(true)
    try {
      const res = await contentOpsApi.listDeliveries(batch.batch_id, 1, 50)
      setDeliveries(res.items ?? [])
      setDeliverySummary(res.summary ?? {})
    } catch (err) {
      message.error(errorMessage(err, '投递统计加载失败'))
      setDeliveries([])
      setDeliverySummary({})
    } finally {
      setDeliveryLoading(false)
    }
  }

  function buildTargetFilter(values: DraftForm): Record<string, unknown> {
    const scope = values.target_scope ?? 'all'
    const raw = String(values.target_value ?? '').trim()
    if (scope === 'user_ids') {
      return { user_ids: raw.split(/[,\s]+/).filter(Boolean).slice(0, 1000) }
    }
    if (scope === 'client_type') return { client_type: raw }
    if (scope === 'grade') return { grades: raw.split(/[,\s]+/).filter(Boolean) }
    if (scope === 'account_status') return { account_status: raw }
    return {}
  }

  async function handleCreate() {
    const reason = draftReason.trim()
    if (!reason) {
      setDraftError('请填写操作原因（将记入审计）')
      return
    }
    let values: DraftForm
    try {
      values = await form.validateFields()
    } catch {
      return
    }
    setSaving(true)
    setDraftError(null)
    try {
      await contentOpsApi.createBatch({
        title: String(values.title ?? '').trim(),
        body: String(values.body ?? ''),
        content_format: values.content_format ?? 'plain',
        level: values.level ?? 'info',
        type: values.type ?? 'system',
        target_scope: values.target_scope ?? 'all',
        target_filter: buildTargetFilter(values),
        dedupe_key: String(values.dedupe_key ?? '').trim(),
      }, reason)
      message.success('通知草稿已创建')
      setCreateOpen(false)
      await load()
    } catch (err) {
      setDraftError(errorMessage(err, '创建失败'))
    } finally {
      setSaving(false)
    }
  }

  const columns: ColumnsType<NotificationBatch> = [
    {
      title: '标题 / 类型',
      key: 'title',
      width: 260,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <strong>{record.title}</strong>
          <div className="cq-ops-inline-muted">
            {record.type} · {statusLabel(ANNOUNCEMENT_LEVEL_MAP, record.level)}
          </div>
          <div className="cq-ops-inline-muted">{record.body.slice(0, 80) || '（无正文）'}</div>
        </div>
      ),
    },
    {
      title: '目标范围',
      key: 'target',
      width: 150,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Tag>{record.target_scope}</Tag>
          {record.target_resolved_at && (
            <div className="cq-ops-inline-muted">固化于 {formatDateTime(record.target_resolved_at)}</div>
          )}
        </div>
      ),
    },
    {
      title: '投递统计（脱敏）',
      key: 'stats',
      width: 150,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <div className="cq-ops-inline-muted">目标 {record.target_count} / 已解析 {record.resolved_count}</div>
          <div className="cq-ops-inline-muted">送达 {record.delivered_count} / 失败 {record.failed_count}</div>
        </div>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 100,
      render: (value: string) => <Tag color={STATUS_COLOR[value]}>{statusLabel(BATCH_STATUS_MAP, value)}</Tag>,
    },
    {
      title: '创建人 / 时间',
      key: 'meta',
      width: 170,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <div className="cq-ops-inline-muted">{record.created_by || '—'}</div>
          <div className="cq-ops-inline-muted">{formatDateTime(record.created_at)}</div>
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 240,
      render: (_, record) => (
        <div className="cq-ops-table-actions">
          <Button size="small" onClick={() => void openDeliveries(record)}>投递统计</Button>
          {canManage && record.status === 'draft' && (
            <SensitiveAction
              buttonText="发送"
              title="发送通知批次"
              description="服务端将按枚举白名单解析并固化目标用户，之后用户变化不影响本批次。"
              impact="发送后正文不可修改；更正请新建通知；不导出完整 PII，不代用户修改已读状态。"
              onConfirm={async (reason) => {
                const res = await contentOpsApi.sendBatch(record.batch_id, reason)
                message.success(`已发起发送，目标 ${res.preview_target_count ?? res.target_count} 人`)
                await load()
              }}
            />
          )}
          {canManage && (record.status === 'partial_failed' || record.status === 'failed') && (
            <SensitiveAction
              buttonText="重试失败项"
              title="重试失败投递"
              description="仅重试 failed 投递，幂等不重复发送已成功通知。"
              onConfirm={async (reason) => {
                const res = await contentOpsApi.retryFailed(record.batch_id, reason)
                message.success(`已重试 ${res.retried} 条失败投递`)
                await load()
              }}
            />
          )}
        </div>
      ),
    },
  ]

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>通知管理</h2>
          <p className="cq-ops-page-desc">
            个人通知批次发送与投递统计；目标范围仅全体/指定 user_id/后端枚举筛选，服务端解析固化、防重、不导出完整 PII、不代改已读。
            默认 TTL 90 天、归档 180 天（归档≠物理删除）。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          {canManage && (
            <Button type="primary" onClick={() => {
              form.resetFields()
              form.setFieldsValue({
                title: '', body: '', content_format: 'plain', level: 'info',
                type: 'system', target_scope: 'all', dedupe_key: '',
              })
              setDraftReason('')
              setDraftError(null)
              setCreateOpen(true)
            }}>新建通知草稿</Button>
          )}
          <Button onClick={() => void load()} loading={loading}>刷新</Button>
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}

      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <span className="cq-ops-muted">批次状态</span>
          <Select
            allowClear
            placeholder="全部状态"
            value={statusFilter}
            onChange={(value) => { setStatusFilter(value); setPage(1) }}
            options={Object.entries(BATCH_STATUS_MAP).map(([value, label]) => ({ value, label }))}
          />
        </div>
      </div>

      <Table
        rowKey="batch_id"
        columns={columns}
        dataSource={items}
        loading={loading}
        locale={{ emptyText: <Empty description="暂无通知批次（来自真实接口）" /> }}
        pagination={{
          current: page, pageSize, total, showSizeChanger: true,
          onChange: (nextPage, nextSize) => { setPage(nextPage); setPageSize(nextSize) },
        }}
      />

      <Modal
        open={createOpen}
        title="新建通知草稿"
        okText="创建草稿"
        cancelText="取消"
        confirmLoading={saving}
        onCancel={() => setCreateOpen(false)}
        onOk={() => void handleCreate()}
        destroyOnHidden
        width={720}
      >
        <div className="cq-ops-stack">
          {draftError && <Alert type="error" showIcon title={draftError} />}
          <Form form={form} layout="vertical">
            <Form.Item name="title" label="通知标题" rules={[{ required: true, message: '请输入标题' }]}>
              <Input maxLength={200} />
            </Form.Item>
            <Form.Item name="body" label="通知正文">
              <Input.TextArea rows={5} maxLength={20000} />
            </Form.Item>
            <div className="cq-ops-form-grid">
              <Form.Item name="content_format" label="正文格式">
                <Select options={[{ value: 'plain', label: '纯文本' }, { value: 'markdown', label: 'Markdown' }]} />
              </Form.Item>
              <Form.Item name="level" label="级别">
                <Select options={Object.entries(ANNOUNCEMENT_LEVEL_MAP).map(([value, label]) => ({ value, label }))} />
              </Form.Item>
              <Form.Item name="type" label="通知类型（必达类偏好不可关闭）">
                <Select options={TYPE_OPTIONS} />
              </Form.Item>
              <Form.Item name="dedupe_key" label="dedupe_key（防重）">
                <Input placeholder="如 billing:recharge:2026-12" maxLength={200} />
              </Form.Item>
            </div>
            <Form.Item name="target_scope" label="目标范围（仅后端枚举白名单）">
              <Select options={TARGET_SCOPE_OPTIONS} />
            </Form.Item>
            <Form.Item
              noStyle
              shouldUpdate={(prev, next) => prev.target_scope !== next.target_scope}
            >
              {({ getFieldValue }) => {
                const scope = getFieldValue('target_scope')
                if (!scope || scope === 'all') return null
                const placeholder = scope === 'user_ids' ? '多个 user_id 用逗号分隔'
                  : scope === 'client_type' ? 'web 或 miniapp'
                    : scope === 'account_status' ? 'active 或 disabled'
                      : '年级枚举，如 senior_1,junior_2'
                return (
                  <Form.Item name="target_value" label="目标筛选值（服务端校验）">
                    <Input placeholder={placeholder} />
                  </Form.Item>
                )
              }}
            </Form.Item>
          </Form>
          <div>
            <div className="cq-ops-muted">操作原因（必填，将记入审计）</div>
            <Input.TextArea
              rows={2}
              value={draftReason}
              maxLength={500}
              placeholder="请填写原因"
              onChange={(event) => setDraftReason(event.target.value)}
            />
          </div>
        </div>
      </Modal>

      <Drawer
        open={Boolean(deliveryBatch)}
        title={`投递统计 · ${deliveryBatch?.title ?? ''}`}
        width={640}
        onClose={() => setDeliveryBatch(null)}
        destroyOnHidden
      >
        {deliveryBatch && (
          <div className="cq-ops-stack">
            <Alert
              type="info"
              showIcon
              title="仅展示脱敏投递状态与统计，不导出完整 PII 清单，不代用户修改已读状态"
            />
            <Space wrap>
              {Object.entries(deliverySummary).map(([status, count]) => (
                <Tag key={status}>{statusLabel(BATCH_STATUS_MAP, status, status)}：{count}</Tag>
              ))}
            </Space>
            <Table
              rowKey="delivery_id"
              size="small"
              loading={deliveryLoading}
              dataSource={deliveries}
              locale={{ emptyText: <Empty description="暂无投递明细" /> }}
              pagination={false}
              columns={[
                { title: '投递状态', dataIndex: 'status', width: 110, render: (v: string) => <Tag>{v}</Tag> },
                { title: '尝试次数', dataIndex: 'attempts', width: 90 },
                { title: '错误摘要', dataIndex: 'last_error', render: (v: string) => v || '—' },
                { title: '更新时间', dataIndex: 'updated_at', width: 170, render: (v: string) => formatDateTime(v) },
              ]}
            />
          </div>
        )}
      </Drawer>
    </div>
  )
}
