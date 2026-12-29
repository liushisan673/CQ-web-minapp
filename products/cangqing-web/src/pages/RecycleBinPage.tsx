import { useCallback, useEffect, useState } from 'react'
import { App, Button, Segmented, Spin, Tooltip } from 'antd'
import { DeleteOutlined, FileOutlined, ReloadOutlined, RollbackOutlined } from '@ant-design/icons'
import { api } from '../api'
import { navigate } from '../router'
import { useWorkspace } from '../workspace'
import type { TrashEntry } from '../types'

type TrashFilter = 'all' | 'project' | 'session' | 'file'

const TYPE_LABELS: Record<string, string> = {
  project: '项目',
  session: '对话',
  file: '文件',
}

function formatDuration(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds <= 0) return '即将清理'
  const days = Math.floor(seconds / 86400)
  const hours = Math.floor((seconds % 86400) / 3600)
  if (days > 0) return `${days} 天 ${hours} 小时`
  const minutes = Math.floor((seconds % 3600) / 60)
  return `${hours} 小时 ${minutes} 分钟`
}

function formatTime(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return date.toLocaleString('zh-CN', { hour12: false })
}

/** 回收站（P2）：项目/会话/文件删除后进入回收站，保留期内可恢复到原位置；
 * 到期由后端自动清理消费端自身数据（Core 执行记录按现有机制保留，不承诺彻底删除）。
 * 保留天数以服务端返回为准，前端不写死。 */
export default function RecycleBinPage() {
  const { message, modal } = App.useApp()
  const { refreshTree } = useWorkspace()
  const [entries, setEntries] = useState<TrashEntry[]>([])
  const [retentionDays, setRetentionDays] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [filter, setFilter] = useState<TrashFilter>('all')
  const [restoring, setRestoring] = useState('')

  const refresh = useCallback(async () => {
    setLoading(true)
    setError('')
    try {
      const result = await api.trash()
      setEntries(result.items || [])
      setRetentionDays(Number(result.retention_days) || 0)
    } catch (caught) {
      setError((caught as Error).message || '回收站加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  function restore(entry: TrashEntry) {
    const label = TYPE_LABELS[entry.entry_type] || '条目'
    modal.confirm({
      title: `恢复${label}「${entry.title}」？`,
      content: '恢复后该内容将回到原位置；如原位置已有同名内容，将提示无法恢复。',
      okText: '恢复',
      cancelText: '取消',
      onOk: async () => {
        setRestoring(entry.id)
        try {
          await api.restoreTrashEntry(entry.id)
          message.success('已恢复到原位置')
          await refresh()
          await refreshTree()
        } catch (caught) {
          message.error((caught as Error).message || '恢复失败')
        } finally {
          setRestoring('')
        }
      },
    })
  }

  const visible = entries.filter((item) => filter === 'all' || item.entry_type === filter)

  return (
    <div className="cq-page">
      <div className="cq-page-inner">
        <div className="cq-page-head">
          <div>
            <h1 className="cq-page-title">回收站</h1>
            <p className="cq-page-desc">
              已删除的项目、对话与文件在此保留
              {retentionDays > 0 ? `（当前保留期 ${retentionDays} 天，由服务端配置）` : ''}
              ，可恢复到原位置；到期后由系统自动清理消费端自身数据，Core 执行记录按现有机制保留。
            </p>
          </div>
          <div className="cq-row">
            <Segmented
              value={filter}
              onChange={(value) => setFilter(value as TrashFilter)}
              options={[
                { label: '全部', value: 'all' },
                { label: '项目', value: 'project' },
                { label: '对话', value: 'session' },
                { label: '文件', value: 'file' },
              ]}
            />
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void refresh()}>
              刷新
            </Button>
          </div>
        </div>

        {loading ? (
          <div className="cq-empty-box"><Spin /></div>
        ) : error ? (
          <div className="cq-empty-box">
            <div className="cq-empty-title">回收站加载失败</div>
            <div className="cq-empty-desc">{error}</div>
            <Button onClick={() => void refresh()}>重试</Button>
          </div>
        ) : visible.length === 0 ? (
          <div className="cq-empty-box">
            <DeleteOutlined className="cq-empty-icon" />
            <div className="cq-empty-title">回收站是空的</div>
            <div className="cq-empty-desc">删除的项目、对话与文件会先进入这里，保留期内可恢复。</div>
            <Button type="primary" onClick={() => navigate('/')}>返回对话</Button>
          </div>
        ) : (
          <div className="cq-file-list">
            {visible.map((entry) => (
              <div className="cq-file-row" key={entry.id}>
                <FileOutlined className="cq-file-icon" />
                <div className="cq-file-main">
                  <div className="cq-file-name" title={entry.title}>
                    <span className="cq-pill">{TYPE_LABELS[entry.entry_type] || entry.entry_type}</span>
                    {' '}
                    {entry.title || '(未命名)'}
                  </div>
                  <div className="cq-file-meta">
                    删除于 {formatTime(entry.deleted_at)} · 剩余保留 {formatDuration(entry.remaining_seconds)}
                  </div>
                </div>
                <div className="cq-file-actions">
                  <Tooltip title="恢复到原位置">
                    <Button
                      type="text"
                      size="small"
                      icon={<RollbackOutlined />}
                      aria-label={`恢复 ${entry.title}`}
                      loading={restoring === entry.id}
                      onClick={() => restore(entry)}
                    />
                  </Tooltip>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
