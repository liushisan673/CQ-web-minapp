import { useCallback, useEffect, useState } from 'react'
import {
  Alert, App, Button, Descriptions, Drawer, Select, Space, Table, Tag,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { ReloadOutlined } from '@ant-design/icons'
import {
  billingOpsApi,
  type DeadLetterTask,
} from '../../api/billingOps'
import { errorMessage } from '../../api/client'
import { useAuth } from '../../auth/AuthContext'
import DetailPanel from '../../components/common/DetailPanel'
import FilterBar, { FilterField } from '../../components/common/FilterBar'
import PageHeader from '../../components/common/PageHeader'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { navigate } from '../../router/hash'
import { formatDateTime } from '../../utils/format'
import { statusLabel } from '../../utils/statusMaps'

const TASK_LABEL: Record<string, string> = {
  billing_refund_recovery: '退款自动恢复任务',
  billing_refund_expire: '退款超期扫描任务',
  billing_outbox_relay: '计费 Outbox 恢复中继',
  'billing.settle_recovery': '计量结算恢复事件（RECOVERY_EVENT）',
  'billing.fulfill_order': '订单履约事件（FULFILL_EVENT）',
}

const SOURCE_LABEL: Record<string, string> = {
  background_job: '后台任务（background_job）',
  billing_outbox: '计费 Outbox（billing_outbox）',
}

const STATUS_LABEL: Record<string, string> = {
  dead_letter: '死信',
  pending: '待重试',
  failed: '失败',
  processing: '处理中',
}

const STATUS_COLOR: Record<string, string> = {
  dead_letter: 'error',
  pending: 'processing',
  failed: 'warning',
  processing: 'processing',
}

export default function BillingDeadLettersPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('billing.refund.deadletter') || hasPerm('billing.refund.manage')
  const [sourceType, setSourceType] = useState('')
  const [status, setStatus] = useState('dead_letter')
  const [items, setItems] = useState<DeadLetterTask[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [detail, setDetail] = useState<DeadLetterTask | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await billingOpsApi.listDeadLetters({
        source_type: sourceType || undefined,
        status,
        page: 1,
        page_size: 50,
      })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setError(errorMessage(err, '死信任务加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [sourceType, status])

  useEffect(() => { void load() }, [load])

  async function openDetail(task: DeadLetterTask) {
    setDetailLoading(true)
    try {
      const res = await billingOpsApi.getDeadLetter(task.source_type, task.source_id)
      setDetail(res.task)
    } catch (err) {
      message.error(errorMessage(err, '死信任务详情加载失败'))
    } finally {
      setDetailLoading(false)
    }
  }

  async function retryTask(task: DeadLetterTask, reason: string) {
    try {
      const res = await billingOpsApi.retryDeadLetter(task.source_type, task.source_id, reason)
      message.success(res.status === 'replayed' ? '死信任务已重新入队（只重放原任务）' : `处理结果：${res.status}`)
      await load()
      if (detail) await openDetail(task)
    } catch (err) {
      message.error(errorMessage(err, '人工重试失败'))
      throw err
    }
  }

  async function ackTask(task: DeadLetterTask, reason: string) {
    try {
      const res = await billingOpsApi.ackDeadLetter(task.source_type, task.source_id, { reason }, reason)
      message.success(res.status === 'already_acknowledged' ? '该任务已标记处理' : '已标记处理（不修改账务结果）')
      await load()
      if (detail) await openDetail(task)
    } catch (err) {
      message.error(errorMessage(err, '标记已处理失败'))
      throw err
    }
  }

  const columns: ColumnsType<DeadLetterTask> = [
    {
      title: '来源 / 任务类型',
      key: 'task',
      width: 260,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Tag>{statusLabel(SOURCE_LABEL, record.source_type)}</Tag>
          <span>{statusLabel(TASK_LABEL, record.task_type)}</span>
          <span className="cq-ops-code cq-ops-inline-muted">{record.source_id}</span>
        </div>
      ),
    },
    {
      title: '幂等键 / 业务键',
      dataIndex: 'biz_key',
      key: 'biz_key',
      width: 280,
      render: (value: string) => <span className="cq-ops-code">{value || '—'}</span>,
    },
    {
      title: '状态 / 重试次数',
      key: 'status',
      width: 140,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <Tag color={STATUS_COLOR[record.status] ?? 'default'}>
            {statusLabel(STATUS_LABEL, record.status)}
          </Tag>
          <span className="cq-ops-inline-muted">{record.attempts} / {record.max_attempts} 次</span>
        </div>
      ),
    },
    {
      title: '最近错误 / 死信原因',
      key: 'error',
      width: 300,
      render: (_, record) => (
        <span className="cq-ops-muted">
          {(record.dead_letter_reason || record.last_error || '—').slice(0, 120)}
        </span>
      ),
    },
    {
      title: '处置标记',
      key: 'ack',
      width: 170,
      render: (_, record) => record.acknowledged ? (
        <div className="cq-ops-stack-tight">
          <Tag color="success">已标记处理</Tag>
          <span className="cq-ops-inline-muted">
            {record.acknowledged.handled_by} · {formatDateTime(record.acknowledged.handled_at)}
          </span>
        </div>
      ) : <span className="cq-ops-muted">未处理</span>,
    },
    {
      title: '更新时间 / 操作',
      key: 'actions',
      width: 190,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <span>{formatDateTime(record.updated_at)}</span>
          <Button size="small" onClick={() => void openDetail(record)} loading={detailLoading}>
            查看详情
          </Button>
        </div>
      ),
    },
  ]

  return (
    <div className="cq-ops-page">
      <PageHeader
        title="死信任务管理"
        description="计费退款自动恢复任务与 Outbox 事件（RECOVERY_EVENT / FULFILL_EVENT）达到重试上限后的死信管理：只读查询、人工重试（幂等重放原任务）与标记已处理；标记已处理不直接修改退款/积分账务结果。"
        actions={(
          <Space>
            <Button onClick={() => navigate('/billing/refunds')}>返回退款管理</Button>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>刷新</Button>
          </Space>
        )}
      />

      <Alert
        type="info"
        showIcon
        title="死信处置边界"
        description="人工重试只重放原后台任务/Outbox 事件，继续走正常的积分回收、解冻与状态机校验，不会绕过账务逻辑；标记已处理仅登记处理原因与操作人，不修改退款状态、积分余额或流水。"
      />

      {!canManage && (
        <div className="cq-ops-inline-notice">
          当前账号缺少 billing.refund.deadletter 权限，仅可查询死信任务，不展示人工重试与标记已处理操作。
        </div>
      )}

      <FilterBar actions={<Button onClick={() => { setSourceType(''); setStatus('dead_letter') }}>重置筛选</Button>}>
        <FilterField label="任务来源">
          <Select
            allowClear
            style={{ width: 230 }}
            placeholder="全部来源"
            value={sourceType || undefined}
            options={Object.entries(SOURCE_LABEL).map(([value, label]) => ({ value, label }))}
            onChange={(value) => setSourceType(value ?? '')}
          />
        </FilterField>
        <FilterField label="任务状态">
          <Select
            style={{ width: 160 }}
            value={status}
            options={Object.entries(STATUS_LABEL).map(([value, label]) => ({ value, label }))}
            onChange={(value) => setStatus(value)}
          />
        </FilterField>
      </FilterBar>

      {error && <Alert type="error" showIcon title={error} />}

      <Table<DeadLetterTask>
        rowKey={(record) => `${record.source_type}:${record.source_id}`}
        loading={loading}
        columns={columns}
        dataSource={items}
        scroll={{ x: 1340 }}
        pagination={false}
        locale={{
          emptyText: (
            <div className="cq-ops-state-block">
              <strong>没有符合条件的任务</strong>
              <span>当前筛选状态下没有死信/重试任务。</span>
            </div>
          ),
        }}
      />
      <div className="cq-ops-inline-muted">共 {total} 条任务</div>

      <Drawer
        open={Boolean(detail)}
        width={720}
        title={detail ? `死信任务详情 · ${statusLabel(SOURCE_LABEL, detail.source_type)}` : '死信任务详情'}
        onClose={() => setDetail(null)}
      >
        {detail && (
          <div className="cq-ops-stack">
            <Descriptions
              bordered
              size="small"
              column={1}
              items={[
                { key: 'id', label: '任务 ID', children: <span className="cq-ops-code">{detail.source_id}</span> },
                { key: 'type', label: '任务类型', children: statusLabel(TASK_LABEL, detail.task_type) },
                { key: 'biz', label: '幂等/业务键', children: <span className="cq-ops-code">{detail.biz_key}</span> },
                { key: 'status', label: '状态', children: statusLabel(STATUS_LABEL, detail.status) },
                { key: 'attempts', label: '重试次数', children: `${detail.attempts} / ${detail.max_attempts}` },
                { key: 'error', label: '错误/死信原因', children: detail.dead_letter_reason || detail.last_error || '—' },
                { key: 'created', label: '创建时间', children: formatDateTime(detail.created_at) },
                { key: 'updated', label: '更新时间', children: formatDateTime(detail.updated_at) },
                ...(detail.acknowledged ? [{
                  key: 'ack',
                  label: '已处理标记',
                  children: `${detail.acknowledged.reason}（${detail.acknowledged.handled_by} · ${formatDateTime(detail.acknowledged.handled_at)}）`,
                }] : []),
              ]}
            />
            {detail.refund && (
              <DetailPanel title="关联退款单">
                <Descriptions
                  bordered
                  size="small"
                  column={1}
                  items={[
                    { key: 'refund', label: '退款单', children: <span className="cq-ops-code">{detail.refund.refund_no}（{detail.refund.refund_id}）</span> },
                    { key: 'order', label: '订单', children: <span className="cq-ops-code">{detail.refund.order_id}</span> },
                    { key: 'status', label: '整体状态 / 双轴', children: `${detail.refund.status} · 支付 ${detail.refund.payment_refund_status} · 回收 ${detail.refund.credit_reclaim_status}` },
                    { key: 'freeze', label: '冻结状态 / 错误', children: `${detail.refund.freeze_id || '—'} · ${detail.refund.channel_error_message || detail.refund.credit_reclaim_error || detail.refund.last_recovery_error || '—'}` },
                  ]}
                />
                <Button
                  style={{ marginTop: 8 }}
                  onClick={() => navigate(`/billing/refunds/${encodeURIComponent(detail.refund?.refund_id || '')}`)}
                >
                  查看退款详情
                </Button>
              </DetailPanel>
            )}
            <DetailPanel title="原始事件 / 任务上下文">
              <pre className="cq-ops-code" style={{ whiteSpace: 'pre-wrap', margin: 0 }}>
                {JSON.stringify(detail.payload ?? {}, null, 2)}
              </pre>
            </DetailPanel>
            {detail.events && detail.events.length > 0 && (
              <DetailPanel title="任务状态流转事件">
                <Table
                  size="small"
                  rowKey="event_id"
                  pagination={false}
                  dataSource={detail.events}
                  columns={[
                    { title: '时间', dataIndex: 'created_at', key: 'time', render: (v: string) => formatDateTime(v) },
                    { title: '状态', key: 'status', render: (_: unknown, row) => `${row.from_status || '—'} → ${row.to_status}` },
                    { title: '尝试', dataIndex: 'attempts', key: 'attempts' },
                    { title: '说明', dataIndex: 'detail', key: 'detail' },
                  ]}
                />
              </DetailPanel>
            )}
            {canManage && detail.status === 'dead_letter' && (
              <Space wrap>
                <SensitiveAction
                  buttonText="人工重试（重放原任务）"
                  type="primary"
                  title="人工重试死信任务"
                  description="仅重放原后台任务/Outbox 事件，继续走正常退款恢复、积分回收或解冻状态机；重复点击幂等。"
                  confirmText="确认重试"
                  onConfirm={(reason) => retryTask(detail, reason)}
                />
                <SensitiveAction
                  buttonText="标记已处理"
                  title="标记死信任务已处理"
                  description="必须填写处理原因；仅登记处置结论与操作人，不修改退款状态、积分余额或流水。"
                  confirmText="确认标记"
                  onConfirm={(reason) => ackTask(detail, reason)}
                />
              </Space>
            )}
          </div>
        )}
      </Drawer>
    </div>
  )
}
