import { useCallback, useEffect, useState } from 'react'
import {
  Alert,
  App,
  Button,
  Card,
  Empty,
  Input,
  InputNumber,
  Select,
  Space,
  Table,
  Tag,
} from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import {
  filesOpsApi,
  type ExportTask,
  type FilePolicyResponse,
} from '../../api/filesOps'
import { useAuth } from '../../auth/AuthContext'
import ErrorState from '../../components/common/ErrorState'
import SensitiveAction from '../../components/sensitive/SensitiveAction'
import { formatDateTime } from '../../utils/format'

const TASK_STATUS_LABEL: Record<string, string> = {
  pending: '待处理',
  running: '运行中',
  succeeded: '成功',
  failed: '失败',
  dead_letter: '死信',
}

function taskStatusColor(status: string): string {
  if (status === 'succeeded') return 'green'
  if (status === 'failed' || status === 'dead_letter') return 'red'
  if (status === 'running') return 'blue'
  return 'default'
}

export default function FilePoliciesPage() {
  const { message } = App.useApp()
  const { hasPerm } = useAuth()
  const canManage = hasPerm('ops.file.manage')
  const [policyResponse, setPolicyResponse] = useState<FilePolicyResponse | null>(null)
  const [values, setValues] = useState<Record<string, unknown>>({})
  const [reason, setReason] = useState('')
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [tasks, setTasks] = useState<ExportTask[]>([])
  const [taskTotal, setTaskTotal] = useState(0)
  const [taskStatus, setTaskStatus] = useState<string | undefined>()
  const [tasksLoading, setTasksLoading] = useState(false)
  const [taskPage, setTaskPage] = useState(1)

  const loadPolicies = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const result = await filesOpsApi.getFilePolicies(signal)
      setPolicyResponse(result)
      setValues(result.values || {})
    } catch (err) {
      if (signal?.aborted) return
      setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  const loadTasks = useCallback(async (signal?: AbortSignal) => {
    setTasksLoading(true)
    try {
      const result = await filesOpsApi.listExportTasks(
        { status: taskStatus, page: taskPage, page_size: 20 },
        signal,
      )
      setTasks(result.items ?? [])
      setTaskTotal(result.total ?? 0)
    } catch (err) {
      if (signal?.aborted) return
      message.error(errorMessage(err, '加载导出任务失败'))
      setTasks([])
      setTaskTotal(0)
    } finally {
      if (!signal?.aborted) setTasksLoading(false)
    }
  }, [taskStatus, taskPage, message])

  useEffect(() => {
    const controller = new AbortController()
    void loadPolicies(controller.signal)
    return () => controller.abort()
  }, [loadPolicies])

  useEffect(() => {
    const controller = new AbortController()
    void loadTasks(controller.signal)
    return () => controller.abort()
  }, [loadTasks])

  async function savePolicies() {
    const trimmed = reason.trim()
    if (!trimmed) {
      message.warning('请填写操作原因')
      return
    }
    setSaving(true)
    try {
      const result = await filesOpsApi.updateFilePolicies(values, trimmed)
      setPolicyResponse(result)
      setValues(result.values || {})
      setReason('')
      message.success('文件策略已保存（配置化，不写死默认值）')
    } catch (err) {
      message.error(errorMessage(err, '保存文件策略失败'))
    } finally {
      setSaving(false)
    }
  }

  function renderField(spec: FilePolicyResponse['schema'][number]) {
    const value = values[spec.key]
    if (spec.type === 'number') {
      return (
        <InputNumber
          min={spec.min}
          max={spec.max}
          style={{ width: 200 }}
          disabled={!canManage}
          value={value === null || value === undefined ? null : Number(value)}
          onChange={(next) => setValues((prev) => ({ ...prev, [spec.key]: next }))}
        />
      )
    }
    if (spec.type === 'string_list') {
      const list = Array.isArray(value) ? (value as string[]) : []
      return (
        <Input
          style={{ width: 320 }}
          disabled={!canManage}
          placeholder="逗号分隔，例如：pdf,docx,txt"
          value={list.join(',')}
          onChange={(event) => {
            const next = event.target.value
              .split(/[,，]/)
              .map((item) => item.trim().toLowerCase())
              .filter(Boolean)
            setValues((prev) => ({ ...prev, [spec.key]: next }))
          }}
        />
      )
    }
    return (
      <Input
        style={{ width: 280 }}
        disabled={!canManage}
        value={typeof value === 'string' ? value : ''}
        onChange={(event) => setValues((prev) => ({ ...prev, [spec.key]: event.target.value }))}
      />
    )
  }

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>文件策略与导出任务</h2>
          <p className="cq-ops-page-desc">
            文件策略（上传大小/扩展名/保留周期/导出缓存）由后端 schema 下发、值由运营配置（未配置为 null，不写死）；导出任务仅展示元数据与失败摘要，不提供私人文件内容下载。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void loadPolicies()}>
            刷新策略
          </Button>
          <Button icon={<ReloadOutlined />} loading={tasksLoading} onClick={() => void loadTasks()}>
            刷新任务
          </Button>
        </div>
      </div>

      {error ? (
        <ErrorState title="文件策略加载失败" message={errorMessage(error)} onRetry={() => void loadPolicies()} />
      ) : (
        <Card title="文件策略配置（schema 由后端下发）" loading={loading}>
          {policyResponse && (
            <div className="cq-ops-stack">
              <Alert
                type="info"
                showIcon
                message="配置生效说明"
                description={policyResponse.note || '策略值未配置保持 null；保存后由后端消费链路读取。'}
              />
              {policyResponse.schema.map((spec) => (
                <div key={spec.key} className="cq-ops-row">
                  <div style={{ minWidth: 260 }}>
                    <div className="cq-ops-muted">{spec.label}</div>
                    <span className="cq-ops-inline-muted">{spec.key}</span>
                  </div>
                  {renderField(spec)}
                </div>
              ))}
              {canManage ? (
                <div className="cq-ops-row">
                  <Input
                    style={{ width: 280 }}
                    maxLength={200}
                    placeholder="操作原因（必填，记入审计）"
                    value={reason}
                    onChange={(event) => setReason(event.target.value)}
                  />
                  <Button type="primary" loading={saving} onClick={() => void savePolicies()}>
                    保存文件策略
                  </Button>
                </div>
              ) : (
                <Tag>只读角色：不能修改文件策略</Tag>
              )}
            </div>
          )}
        </Card>
      )}

      <Card
        title="导出任务记录（仅元数据，不提供私人文件内容/路径/下载链接）"
        extra={
          <Space>
            <Select
              allowClear
              placeholder="状态"
              style={{ width: 130 }}
              value={taskStatus}
              onChange={(value) => {
                setTaskStatus(value)
                setTaskPage(1)
              }}
              options={Object.entries(TASK_STATUS_LABEL).map(([value, label]) => ({ value, label }))}
            />
          </Space>
        }
      >
        <Table<ExportTask>
          rowKey="job_id"
          size="small"
          loading={tasksLoading}
          dataSource={tasks}
          scroll={{ x: 980 }}
          pagination={{
            current: taskPage,
            pageSize: 20,
            total: taskTotal,
            hideOnSinglePage: true,
            onChange: (page) => setTaskPage(page),
          }}
          columns={[
            { title: '任务 ID', dataIndex: 'job_id', width: 200, ellipsis: true },
            { title: '类型', dataIndex: 'job_type', width: 120 },
            {
              title: '状态',
              dataIndex: 'status',
              width: 100,
              render: (value: string) => (
                <Tag color={taskStatusColor(value)}>{TASK_STATUS_LABEL[value] || value}</Tag>
              ),
            },
            {
              title: '尝试次数',
              key: 'attempts',
              width: 100,
              render: (_: unknown, item: ExportTask) => `${item.attempts}/${item.max_attempts}`,
            },
            {
              title: '失败摘要（脱敏）',
              dataIndex: 'last_error',
              ellipsis: true,
              render: (value: string, item: ExportTask) => value || item.dead_letter_reason || '—',
            },
            {
              title: '更新时间',
              dataIndex: 'updated_at',
              width: 170,
              render: (value: string) => formatDateTime(value),
            },
            {
              title: '操作',
              key: 'actions',
              width: 110,
              render: (_: unknown, item: ExportTask) => {
                if (!canManage || !['failed', 'dead_letter'].includes(item.status)) return '—'
                return (
                  <SensitiveAction
                    buttonText="重试"
                    title={`重试导出任务 · ${item.job_id}`}
                    description="仅失败/死信任务可重试；重置为待处理并记录事件与审计，不提供内容下载。"
                    size="small"
                    onConfirm={async (why) => {
                      await filesOpsApi.retryExportTask(item.job_id, why)
                      message.success('已重置为待处理')
                      await loadTasks()
                    }}
                  />
                )
              },
            },
          ]}
          locale={{
            emptyText: (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="暂无导出任务记录（仅展示既有 background_job 导出任务元数据）"
              />
            ),
          }}
        />
      </Card>
    </div>
  )
}
