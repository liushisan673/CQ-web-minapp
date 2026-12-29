import { useCallback, useEffect, useState } from 'react'
import {
  Alert, Button, Drawer, Empty, Select, Space, Table, Tag, message,
} from 'antd'
import type { ColumnsType } from 'antd/es/table'
import { contentOpsApi, type BackgroundJob } from '../../api/contentOps'
import { errorMessage } from '../../api/client'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { useAuth } from '../../auth/AuthContext'
import { formatDateTime } from '../../utils/format'
import { JOB_STATUS_MAP, statusLabel } from '../../utils/statusMaps'

const JOB_TYPES = [
  'notification_delivery', 'notification_cleanup', 'announcement_read_cleanup',
  'announcement_expire', 'notification_archive',
]

const STATUS_COLOR: Record<string, string> = {
  pending: 'processing',
  running: 'processing',
  succeeded: 'success',
  failed: 'warning',
  dead_letter: 'error',
}

export default function BackgroundJobsPage() {
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.job.manage')
  const [items, setItems] = useState<BackgroundJob[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(20)
  const [statusFilter, setStatusFilter] = useState<string | undefined>()
  const [typeFilter, setTypeFilter] = useState<string | undefined>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [detail, setDetail] = useState<BackgroundJob | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await contentOpsApi.listJobs({
        status: statusFilter, job_type: typeFilter, page, page_size: pageSize,
      })
      setItems(res.items ?? [])
      setTotal(res.total ?? 0)
    } catch (err) {
      setError(errorMessage(err, '后台任务列表加载失败'))
      setItems([])
      setTotal(0)
    } finally {
      setLoading(false)
    }
  }, [statusFilter, typeFilter, page, pageSize])

  useEffect(() => { void load() }, [load])

  async function openDetail(job: BackgroundJob) {
    setDetail(job)
    setDetailLoading(true)
    try {
      const full = await contentOpsApi.getJob(job.job_id)
      setDetail(full)
    } catch (err) {
      message.error(errorMessage(err, '任务详情加载失败'))
    } finally {
      setDetailLoading(false)
    }
  }

  const columns: ColumnsType<BackgroundJob> = [
    {
      title: '任务类型 / 业务键',
      key: 'type',
      width: 240,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <strong>{record.job_type}</strong>
          <div className="cq-ops-inline-muted">{record.biz_key}</div>
        </div>
      ),
    },
    {
      title: '状态',
      dataIndex: 'status',
      width: 100,
      render: (v: string) => <Tag color={STATUS_COLOR[v]}>{statusLabel(JOB_STATUS_MAP, v)}</Tag>,
    },
    {
      title: '重试',
      key: 'attempts',
      width: 90,
      render: (_, record) => `${record.attempts} / ${record.max_attempts}`,
    },
    {
      title: '租约 / 下次执行',
      key: 'lease',
      width: 200,
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          <div className="cq-ops-inline-muted">租约至：{formatDateTime(record.lease_expires_at)}</div>
          <div className="cq-ops-inline-muted">计划：{formatDateTime(record.run_at)}</div>
        </div>
      ),
    },
    {
      title: '最近错误 / 死信原因',
      key: 'error',
      render: (_, record) => (
        <div className="cq-ops-stack-tight">
          {record.last_error && <div className="cq-ops-inline-muted">{record.last_error.slice(0, 140)}</div>}
          {record.dead_letter_reason && (
            <div className="cq-ops-inline-muted">死信：{record.dead_letter_reason}</div>
          )}
          {!record.last_error && !record.dead_letter_reason && '—'}
        </div>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 200,
      render: (_, record) => (
        <div className="cq-ops-table-actions">
          <Button size="small" onClick={() => void openDetail(record)}>状态事件</Button>
          {canManage && record.status === 'dead_letter' && (
            <SensitiveAction
              buttonText="人工重放"
              title="死信任务人工重放"
              description="重置重试计数并立即入队，写操作留审计。"
              onConfirm={async (reason) => {
                await contentOpsApi.replayJob(record.job_id, reason)
                message.success('死信任务已重放')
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
          <h2>后台任务治理</h2>
          <p className="cq-ops-page-desc">
            B7-2 统一后台任务事实源（background_job）：租约领取、失败退避重试、死信、恢复扫描与状态事件审计；
            Agent Run 不纳入产品后台任务，Redis 不作为任务唯一状态。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          {canManage && (
            <SensitiveAction
              buttonText="恢复扫描过期租约"
              title="恢复扫描"
              description="将 running 且租约过期的任务恢复为待执行或置入死信，同时回收 cleanup_job 遗留租约。"
              onConfirm={async (reason) => {
                const res = await contentOpsApi.recoverJobs(reason)
                message.success(`已恢复 ${res.recovered ?? 0} 个，死信 ${res.dead_letter ?? 0} 个`)
                await load()
              }}
            />
          )}
          <Button onClick={() => void load()} loading={loading}>刷新</Button>
        </div>
      </div>

      {error && <Alert type="error" showIcon title={error} />}

      <div className="cq-ops-filter-bar">
        <div className="cq-ops-filter-item">
          <span className="cq-ops-muted">状态</span>
          <Select allowClear placeholder="全部状态" value={statusFilter}
            onChange={(v) => { setStatusFilter(v); setPage(1) }}
            options={Object.entries(JOB_STATUS_MAP).map(([value, label]) => ({ value, label }))} />
        </div>
        <div className="cq-ops-filter-item">
          <span className="cq-ops-muted">任务类型</span>
          <Select allowClear placeholder="全部类型" value={typeFilter}
            onChange={(v) => { setTypeFilter(v); setPage(1) }}
            options={JOB_TYPES.map((value) => ({ value, label: value }))} />
        </div>
      </div>

      <Table
        rowKey="job_id"
        columns={columns}
        dataSource={items}
        loading={loading}
        locale={{ emptyText: <Empty description="暂无后台任务记录（来自真实接口）" /> }}
        pagination={{
          current: page, pageSize, total, showSizeChanger: true,
          onChange: (nextPage, nextSize) => { setPage(nextPage); setPageSize(nextSize) },
        }}
      />

      <Drawer
        open={detail !== null}
        title="任务状态事件（append-only）"
        width={620}
        loading={detailLoading}
        onClose={() => setDetail(null)}
        destroyOnHidden
      >
        {detail && (
          <div className="cq-ops-stack">
            <Space wrap>
              <Tag color="blue">{detail.job_type}</Tag>
              <Tag color={STATUS_COLOR[detail.status]}>{statusLabel(JOB_STATUS_MAP, detail.status)}</Tag>
              <Tag>尝试 {detail.attempts}/{detail.max_attempts}</Tag>
            </Space>
            <Table
              rowKey="event_id"
              size="small"
              dataSource={detail.events ?? []}
              pagination={false}
              locale={{ emptyText: <Empty description="暂无状态事件" /> }}
              columns={[
                { title: '时间', dataIndex: 'created_at', width: 170, render: (v: string) => formatDateTime(v) },
                {
                  title: '状态流转',
                  key: 'flow',
                  render: (_, r) => `${r.from_status || '—'} → ${r.to_status}`,
                },
                { title: '尝试', dataIndex: 'attempts', width: 70 },
                { title: '执行者', dataIndex: 'worker', width: 130 },
                { title: '说明', dataIndex: 'detail', render: (v: string) => v || '—' },
              ]}
            />
          </div>
        )}
      </Drawer>
    </div>
  )
}
