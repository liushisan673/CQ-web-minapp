import { useCallback, useEffect, useState } from 'react'
import {
  Button,
  Card,
  Empty,
  Space,
  Table,
  Tag,
} from 'antd'
import { ReloadOutlined } from '@ant-design/icons'
import { errorMessage } from '../../api/client'
import { filesOpsApi, type StorageOverview } from '../../api/filesOps'
import ErrorState from '../../components/common/ErrorState'
import { formatDateTime, formatNumber } from '../../utils/format'

function formatBytes(value: number): string {
  const bytes = Number(value || 0)
  if (bytes <= 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`
}

export default function FileOverviewPage() {
  const [overview, setOverview] = useState<StorageOverview | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<unknown>(null)

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true)
    setError(null)
    try {
      const result = await filesOpsApi.storageOverview(signal)
      setOverview(result)
    } catch (err) {
      if (signal?.aborted) return
      setError(err)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    void load(controller.signal)
    return () => controller.abort()
  }, [load])

  return (
    <div className="cq-ops-page">
      <div className="cq-ops-page-header">
        <div className="cq-ops-page-header-left">
          <h2>文件概览</h2>
          <p className="cq-ops-page-desc">
            存储用量、文件类型/月度分布、导出任务成功率与水印命中聚合统计（脱敏聚合；不展示/不下载用户私人文件正文与路径）。
          </p>
        </div>
        <div className="cq-ops-page-actions">
          <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
            刷新
          </Button>
        </div>
      </div>

      {error ? (
        <ErrorState title="文件概览加载失败" message={errorMessage(error)} onRetry={() => void load()} />
      ) : overview ? (
        <div className="cq-ops-stack">
          {!overview.has_data && (
            <Card>
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description="暂无文件聚合数据（空数据不画假图、不填假 0）"
              />
            </Card>
          )}
          <Card title="存储与文件聚合" loading={loading}>
            <div className="cq-ops-model-overview">
              <div className="cq-ops-model-overview-card">
                <span>文件总数</span>
                <strong>{overview.has_data ? formatNumber(overview.totals.file_count) : '—'}</strong>
                <small>当前活跃消费端文件与知识文档版本</small>
              </div>
              <div className="cq-ops-model-overview-card">
                <span>存储用量</span>
                <strong>{overview.has_data ? formatBytes(overview.totals.total_bytes) : '—'}</strong>
                <small>聚合估算，不含正文</small>
              </div>
              <div className="cq-ops-model-overview-card">
                <span>水印命中次数</span>
                <strong>{formatNumber(overview.watermark_applied_total)}</strong>
                <small>后端导出链路真实应用计数</small>
              </div>
              <div className="cq-ops-model-overview-card">
                <span>导出任务成功率</span>
                <strong>
                  {overview.export_tasks.success_rate === null
                    ? '—'
                    : `${overview.export_tasks.success_rate}%`}
                </strong>
                <small>
                  总计 {overview.export_tasks.total} · 成功 {overview.export_tasks.succeeded} · 失败{' '}
                  {overview.export_tasks.failed + overview.export_tasks.dead_letter}
                </small>
              </div>
            </div>
            <Space wrap style={{ marginTop: 12 }}>
              <Tag>存储后端：{String(overview.storage?.backend || 'unknown')}</Tag>
              <Tag color={overview.storage?.available ? 'green' : 'orange'}>
                {overview.storage?.available ? '可用' : '不可用'}
              </Tag>
              <Tag>临时 URL：{overview.storage?.presign_supported ? '支持（短时最小权限）' : '本地代理读取'}</Tag>
              <Tag>向量后端：{String(overview.vector?.default_backend || 'chroma+local_onnx')}</Tag>
            </Space>
          </Card>

          <Card title="按文件类型分布（Top 20）">
            <Table
              rowKey="content_type"
              size="small"
              pagination={false}
              dataSource={overview.by_content_type}
              columns={[
                { title: '类型', dataIndex: 'content_type' },
                { title: '数量', dataIndex: 'count', width: 120 },
                { title: '大小', key: 'bytes', width: 140, render: (_: unknown, record: { bytes: number }) => formatBytes(record.bytes) },
              ]}
              locale={{ emptyText: '暂无数据' }}
            />
          </Card>

          <Card title="按月份分布（最近 12 个月）">
            <Table
              rowKey="month"
              size="small"
              pagination={false}
              dataSource={overview.by_month}
              columns={[
                { title: '月份', dataIndex: 'month' },
                { title: '数量', dataIndex: 'count', width: 120 },
                { title: '大小', key: 'bytes', width: 140, render: (_: unknown, record: { bytes: number }) => formatBytes(record.bytes) },
              ]}
              locale={{ emptyText: '暂无数据' }}
            />
          </Card>

          <Card title="说明">
            <span className="cq-ops-inline-muted">{overview.note}</span>
          </Card>
        </div>
      ) : (
        <Card loading={loading} />
      )}
    </div>
  )
}
