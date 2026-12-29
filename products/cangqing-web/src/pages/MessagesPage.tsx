import { useCallback, useEffect, useState } from 'react'
import { App, Button, Modal, Segmented, Spin, Tag } from 'antd'
import {
  BellOutlined,
  CheckOutlined,
  FileTextOutlined,
  ReloadOutlined,
} from '@ant-design/icons'
import { api } from '../api'
import type { AnnouncementItem, NotificationItem, UnreadCountResponse } from '../types'

type MessageTab = 'announcements' | 'notifications'

const PAGE_SIZE = 20

function formatTime(value?: string | null): string {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return String(value)
  return date.toLocaleString('zh-CN', { hour12: false })
}

function levelTag(level: string): { label: string; tone: string } {
  if (level === 'warning') return { label: '重要', tone: 'is-warning' }
  if (level === 'notice') return { label: '通知', tone: '' }
  return { label: '公告', tone: 'is-muted' }
}

/** 消息中心（Web P6 / B4）：站内公告与个人通知分开展示，与小程序共用同一份数据与已读状态。
 * 只读本人消息；无创建/发送/编辑入口，不做站外推送，正文以纯文本渲染不使用 raw HTML。 */
export default function MessagesPage() {
  const { message, modal } = App.useApp()
  const [tab, setTab] = useState<MessageTab>('announcements')
  const [announcements, setAnnouncements] = useState<AnnouncementItem[]>([])
  const [notifications, setNotifications] = useState<NotificationItem[]>([])
  const [annTotal, setAnnTotal] = useState(0)
  const [notifTotal, setNotifTotal] = useState(0)
  const [annPage, setAnnPage] = useState(1)
  const [notifPage, setNotifPage] = useState(1)
  const [unread, setUnread] = useState<UnreadCountResponse>({
    announcements_unread: 0, notifications_unread: 0, total_unread: 0,
  })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [detail, setDetail] = useState<{
    type: MessageTab
    id: string
    title: string
    body: string
    meta: string
    level: string
    isRead: boolean
  } | null>(null)

  const notifyBadge = useCallback((counts: UnreadCountResponse) => {
    setUnread(counts)
    window.dispatchEvent(new CustomEvent('cq:messages-changed', { detail: counts }))
  }, [])

  const refreshUnread = useCallback(async () => {
    const counts = await api.unreadCount()
    notifyBadge(counts)
  }, [notifyBadge])

  const loadTab = useCallback(async (target: MessageTab, page: number, silent = false) => {
    if (!silent) setLoading(true)
    setError('')
    try {
      if (target === 'announcements') {
        const result = await api.announcements(page, PAGE_SIZE)
        setAnnouncements(result.items || [])
        setAnnTotal(Number(result.total || 0))
        setAnnPage(result.page || page)
      } else {
        const result = await api.notifications('all', page, PAGE_SIZE)
        setNotifications(result.items || [])
        setNotifTotal(Number(result.total || 0))
        setNotifPage(result.page || page)
      }
    } catch (caught) {
      setError((caught as Error).message || '消息加载失败')
    } finally {
      setLoading(false)
    }
  }, [])

  const refresh = useCallback(async (silent = false) => {
    try {
      await Promise.all([loadTab(tab, tab === 'announcements' ? annPage : notifPage, silent), refreshUnread()])
    } catch {
      // 未读数刷新失败不阻断列表
    }
  }, [tab, annPage, notifPage, loadTab, refreshUnread])

  useEffect(() => {
    void refresh()
  }, [refresh])

  function switchTab(next: MessageTab) {
    if (next === tab) return
    setTab(next)
    setError('')
  }

  async function markOneRead(target: MessageTab, id: string) {
    try {
      if (target === 'announcements') {
        await api.readAnnouncement(id)
        setAnnouncements((prev) => prev.map((item) => (
          item.announcement_id === id ? { ...item, is_read: true } : item
        )))
      } else {
        await api.readNotification(id)
        setNotifications((prev) => prev.map((item) => (
          item.notification_id === id ? { ...item, is_read: true } : item
        )))
      }
      setDetail((prev) => (prev && prev.id === id ? { ...prev, isRead: true } : prev))
      await refreshUnread()
    } catch (caught) {
      message.error((caught as Error).message || '已读状态同步失败')
    }
  }

  async function openDetail(target: MessageTab, id: string) {
    if (busy) return
    setBusy(true)
    try {
      let isRead = false
      if (target === 'announcements') {
        const item = await api.announcement(id)
        isRead = item.is_read
        setDetail({
          type: target, id, title: item.title, body: item.body,
          meta: item.published_at ? `发布时间：${formatTime(item.published_at)}` : '',
          level: levelTag(item.level).label, isRead: item.is_read,
        })
      } else {
        const item = await api.notification(id)
        isRead = item.is_read
        setDetail({
          type: target, id, title: item.title, body: item.body,
          meta: `时间：${formatTime(item.created_at)}`,
          level: levelTag(item.level).label, isRead: item.is_read,
        })
      }
      if (!isRead) {
        await markOneRead(target, id)
      }
    } catch (caught) {
      message.error((caught as Error).message || '消息详情加载失败')
    } finally {
      setBusy(false)
    }
  }

  function markAllRead() {
    const target = tab
    const label = target === 'announcements' ? '公告' : '通知'
    modal.confirm({
      title: `将全部${label}标为已读？`,
      content: '已读状态与小程序同步；仅标记本人消息，不影响他人。',
      okText: '全部已读',
      cancelText: '取消',
      onOk: async () => {
        setBusy(true)
        try {
          if (target === 'announcements') await api.readAllAnnouncements()
          else await api.readAllNotifications()
          await refresh(true)
          message.success('已全部标为已读')
        } catch (caught) {
          message.error((caught as Error).message || '操作失败')
        } finally {
          setBusy(false)
        }
      },
    })
  }

  const total = tab === 'announcements' ? annTotal : notifTotal
  const page = tab === 'announcements' ? annPage : notifPage
  const tabUnread = tab === 'announcements' ? unread.announcements_unread : unread.notifications_unread

  return (
    <div className="cq-page">
      <div className="cq-page-inner">
        <div className="cq-page-head">
          <div>
            <h1 className="cq-page-title">消息中心</h1>
            <p className="cq-page-desc">
              站内公告与个人通知分开展示，与小程序共用同一份数据与已读状态；本页仅提供只读与标记已读。
            </p>
          </div>
          <div className="cq-row">
            <Segmented
              value={tab}
              onChange={(value) => switchTab(value as MessageTab)}
              options={[
                { label: `公告${unread.announcements_unread > 0 ? ` (${unread.announcements_unread})` : ''}`, value: 'announcements' },
                { label: `通知${unread.notifications_unread > 0 ? ` (${unread.notifications_unread})` : ''}`, value: 'notifications' },
              ]}
            />
            <Button
              icon={<CheckOutlined />}
              disabled={busy || tabUnread <= 0}
              onClick={markAllRead}
            >
              全部已读
            </Button>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void refresh()}>
              刷新
            </Button>
          </div>
        </div>

        {loading ? (
          <div className="cq-empty-box"><Spin /></div>
        ) : error ? (
          <div className="cq-empty-box">
            <div className="cq-empty-title">消息加载失败</div>
            <div className="cq-empty-desc">{error}</div>
            <Button onClick={() => void refresh()}>重试</Button>
          </div>
        ) : (tab === 'announcements' ? announcements : notifications).length === 0 ? (
          <div className="cq-empty-box">
            {tab === 'announcements' ? <FileTextOutlined className="cq-empty-icon" /> : <BellOutlined className="cq-empty-icon" />}
            <div className="cq-empty-title">{tab === 'announcements' ? '暂无公告' : '暂无通知'}</div>
            <div className="cq-empty-desc">运营端发布后这里会展示真实消息，不展示占位内容。</div>
          </div>
        ) : (
          <div className="cq-file-list">
            {tab === 'announcements'
              ? announcements.map((item) => {
                const tag = levelTag(item.level)
                return (
                  <div
                    key={item.announcement_id}
                    className={`cq-msg-row${item.is_read ? '' : ' is-unread'}`}
                    role="button"
                    tabIndex={0}
                    onClick={() => void openDetail('announcements', item.announcement_id)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault()
                        void openDetail('announcements', item.announcement_id)
                      }
                    }}
                  >
                    <div className="cq-msg-row__head">
                      <Tag className={`cq-pill ${tag.tone}`}>{tag.label}</Tag>
                      {item.pinned && <Tag className="cq-pill is-muted">置顶</Tag>}
                      {!item.is_read && <span className="cq-msg-dot" aria-label="未读" />}
                      <span className="cq-msg-row__time">{formatTime(item.published_at || item.start_at)}</span>
                    </div>
                    <div className="cq-msg-row__title">{item.title}</div>
                    <div className="cq-msg-row__body">{item.body}</div>
                  </div>
                )
              })
              : notifications.map((item) => {
                const tag = levelTag(item.level)
                return (
                  <div
                    key={item.notification_id}
                    className={`cq-msg-row${item.is_read ? '' : ' is-unread'}`}
                    role="button"
                    tabIndex={0}
                    onClick={() => void openDetail('notifications', item.notification_id)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter' || event.key === ' ') {
                        event.preventDefault()
                        void openDetail('notifications', item.notification_id)
                      }
                    }}
                  >
                    <div className="cq-msg-row__head">
                      <Tag className={`cq-pill ${tag.tone}`}>{tag.label}</Tag>
                      {item.mandatory && <Tag className="cq-pill is-muted">必达</Tag>}
                      {!item.is_read && <span className="cq-msg-dot" aria-label="未读" />}
                      <span className="cq-msg-row__time">{formatTime(item.created_at)}</span>
                    </div>
                    <div className="cq-msg-row__title">{item.title}</div>
                    <div className="cq-msg-row__body">{item.body}</div>
                  </div>
                )
              })}

            {total > PAGE_SIZE && (
              <div className="cq-msg-pager">
                <Button
                  size="small"
                  disabled={page <= 1 || loading}
                  onClick={() => {
                    if (tab === 'announcements') setAnnPage(page - 1)
                    else setNotifPage(page - 1)
                  }}
                >
                  上一页
                </Button>
                <span className="cq-file-meta">第 {page} / {Math.ceil(total / PAGE_SIZE)} 页 · 共 {total} 条</span>
                <Button
                  size="small"
                  disabled={page * PAGE_SIZE >= total || loading}
                  onClick={() => {
                    if (tab === 'announcements') setAnnPage(page + 1)
                    else setNotifPage(page + 1)
                  }}
                >
                  下一页
                </Button>
              </div>
            )}
          </div>
        )}
        <div className="cq-msg-footnote">公告与个人通知分开展示；已读状态与小程序同步，本页无创建或发送入口。</div>
      </div>

      <Modal
        open={Boolean(detail)}
        title={detail?.title || '消息详情'}
        onCancel={() => setDetail(null)}
        footer={[<Button key="close" onClick={() => setDetail(null)}>关闭</Button>]}
        width={680}
        destroyOnHidden
      >
        {detail && (
          <div className="cq-msg-detail">
            <div className="cq-msg-detail__meta">
              <Tag className="cq-pill is-muted">{detail.level}</Tag>
              {detail.meta && <span>{detail.meta}</span>}
            </div>
            <div className="cq-msg-detail__body">{detail.body}</div>
          </div>
        )}
      </Modal>
    </div>
  )
}
