import { useEffect, useState } from 'react'
import { App, Button, Modal, Spin, Table, Tooltip } from 'antd'
import { ClockCircleOutlined, PlusOutlined, ReloadOutlined } from '@ant-design/icons'
import type { ColumnsType } from 'antd/es/table'
import { api } from '../api'
import type { ScheduleItem, ScheduleRun } from '../types'

function formatTime(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return date.toLocaleString('zh-CN', { hour12: false })
}

export default function SchedulesPage() {
  const { message } = App.useApp()
  const [items, setItems] = useState<ScheduleItem[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [runsOpen, setRunsOpen] = useState(false)
  const [runsTarget, setRunsTarget] = useState<ScheduleItem | null>(null)
  const [runs, setRuns] = useState<ScheduleRun[]>([])
  const [runsLoading, setRunsLoading] = useState(false)

  async function load(silent = false) {
    if (!silent) setLoading(true)
    setError('')
    try {
      const result = await api.schedules()
      setItems(result.items || [])
    } catch (caught) {
      const detail = (caught as Error).message || '定时任务加载失败'
      setError(detail)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    void load()
  }, [])

  async function openRuns(item: ScheduleItem) {
    setRunsTarget(item)
    setRunsOpen(true)
    setRuns([])
    setRunsLoading(true)
    try {
      const result = await api.scheduleRuns(item.id)
      setRuns(result.items || [])
    } catch (caught) {
      message.error((caught as Error).message || '运行记录加载失败')
    } finally {
      setRunsLoading(false)
    }
  }

  const columns: ColumnsType<ScheduleItem> = [
    {
      title: '任务名称',
      dataIndex: 'name',
      key: 'name',
      render: (_, item) => (
        <div>
          <div>{item.name}</div>
          <div className="cq-file-meta">{item.cron_text || item.cron}</div>
        </div>
      ),
    },
    {
      title: '所属项目',
      dataIndex: 'project_name',
      key: 'project_name',
      width: 150,
      render: (_, item) => item.project_name || item.project_id || '—',
    },
    {
      title: '下次执行',
      dataIndex: 'next_run_at',
      key: 'next_run_at',
      width: 170,
      render: (value) => formatTime(value),
    },
    {
      title: '状态',
      key: 'status',
      width: 130,
      render: (_, item) => (
        <span className={`cq-pill ${item.enabled ? 'is-success' : 'is-muted'}`}>
          {item.enabled ? (item.last_status === 'running' ? '运行中' : '已启用') : '已停用'}
        </span>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 110,
      render: (_, item) => (
        <Button type="link" size="small" onClick={() => void openRuns(item)}>
          运行记录
        </Button>
      ),
    },
  ]

  return (
    <div className="cq-page">
      <div className="cq-page-inner">
        <div className="cq-page-head">
          <div>
            <h1 className="cq-page-title">定时任务</h1>
            <p className="cq-page-desc">查看当前账号可见的定时任务与运行记录。</p>
          </div>
          <div className="cq-row">
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void load()}>
              刷新
            </Button>
            <Tooltip title="定时任务创建暂未开通">
              <span>
                <Button type="primary" icon={<PlusOutlined />} disabled>
                  新建任务
                </Button>
              </span>
            </Tooltip>
          </div>
        </div>

        <div className="cq-soon-banner">
          定时任务的创建、编辑与立即运行暂未开通（当前写操作仅管理员可用）；本页仅展示真实任务与运行记录。
        </div>

        {loading ? (
          <div className="cq-empty-box"><Spin /></div>
        ) : error ? (
          <div className="cq-empty-box">
            <div className="cq-empty-title">加载失败</div>
            <div className="cq-empty-desc">{error}</div>
            <Button onClick={() => void load()}>重试</Button>
          </div>
        ) : items.length === 0 ? (
          <div className="cq-empty-box">
            <ClockCircleOutlined className="cq-empty-icon" />
            <div className="cq-empty-title">暂无定时任务</div>
            <div className="cq-empty-desc">
              当前没有可见的定时任务；创建入口暂未开通。
            </div>
          </div>
        ) : (
          <div className="cq-card">
            <Table<ScheduleItem>
              rowKey="id"
              columns={columns}
              dataSource={items}
              pagination={false}
              size="middle"
              scroll={{ x: 720 }}
            />
          </div>
        )}
      </div>

      <Modal
        title={runsTarget ? `运行记录 · ${runsTarget.name}` : '运行记录'}
        open={runsOpen}
        onCancel={() => setRunsOpen(false)}
        footer={null}
        width={640}
        destroyOnHidden
      >
        {runsLoading ? (
          <div className="cq-empty-box"><Spin /></div>
        ) : runs.length === 0 ? (
          <div className="cq-empty-box">
            <div className="cq-empty-title">暂无运行记录</div>
          </div>
        ) : (
          <div className="cq-file-list">
            {runs.map((run) => (
              <div className="cq-file-row" key={run.id}>
                <div className="cq-file-main">
                  <div className="cq-file-name">
                    {run.status === 'running' ? '运行中' : run.status === 'ok' ? '执行成功' : `执行失败${run.error ? `：${run.error}` : ''}`}
                  </div>
                  <div className="cq-file-meta">
                    开始：{formatTime(run.started_at)} · 结束：{formatTime(run.finished_at)}
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </Modal>
    </div>
  )
}
